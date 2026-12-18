"""信頼度の記録（各エージェントが、ほかの全員それぞれをどれくらい信頼しているか。0〜100 の整数）。

探索中（mineland/aria/trust.py、試合のスクリプト）と会議中（brain/meeting_server.py）の両方が、
同じ形でエージェント本人のフォルダに書く。このファイルは標準ライブラリだけを使う
（会議サーバーは deepagents の環境で動き、mineland のパッケージを読み込まずにこのファイルだけを読み込む）。

    <history_root>/agents/<名前>/trust.jsonl   1回の更新ごとに1行（本人は直接書き換えられない）
    <history_root>/agents/<名前>/trust.txt     今の信頼度と、変えたときの理由の一覧（本人が読む。1行1件）
    <history_root>/system/trust.jsonl          全員分を1本にしたもの（分析用。エージェントには見せない）

1行の中身:
    {"tick": 4800, "when": "explore" | "start" | "meeting_start" | "speak" | "vote",
     "meeting": 会議の番号か null, "observer": "Steve",
     "trust": {"James": 30, "Olivia": 55, ...},     ← 生きているほかの全員
     "reasons": {"James": "Admin の近くで死体が…"}}  ← 前の値から変えた相手だけ

0 はまったく信頼しない（インポスターだと確信）、50 は分からない、100 は完全に信頼する（クルーだと確信）。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

TRUST_JSONL = "trust.jsonl"
TRUST_TXT = "trust.txt"
# エージェントに見せるファイルの名前（会議のエージェントには "/" に見える）。記録係・会議サーバー・プロンプトで同じ名前を使う。
# 中身は Markdown ではなく、1行1件のテキスト
HISTORY_FILE = "history.log"     # 本人の行動と目撃の記録（mineland/aria/recorder/store.py が書く）
MEETINGS_FILE = "meetings.log"   # これまでの会議の発言と結果（brain/meeting_server.py が書く）
MAP_FILE = "map.txt"             # マップのつながり（brain/core.py の MAP_MD）
NEUTRAL = 50
WHEN_JA = {"start": "試合の始め", "explore": "探索中", "meeting_start": "会議の始め", "speak": "発言のとき",
           "vote": "投票のとき"}

_lock = threading.Lock()

TRUST_RULE = (
    "信頼度は 0〜100 の整数で、0 はまったく信頼しない（インポスターだと確信）、50 は分からない、"
    "100 は完全に信頼する（クルーだと確信）。生きているほかの全員について必ず出す。"
    "前の値から変えた相手にだけ、変えた理由を短く（30 文字くらいまで）書く。"
)


def load_records(path: Path) -> List[dict]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def latest(agent_dir: Path) -> Dict[str, int]:
    """今の信頼度（最後の記録）。まだなければ空"""
    recs = load_records(Path(agent_dir) / TRUST_JSONL)
    return dict(recs[-1].get("trust") or {}) if recs else {}


def initial(me: str, players: Iterable[str], role: str = "crewmate", mate: str = "") -> Dict[str, int]:
    """試合の始めの信頼度：全員 50。インポスターは相方を 100（相方を知っている）"""
    return {p: (100 if role == "imposter" and p == mate else NEUTRAL) for p in players if p != me}


def _as_int(v: Any) -> Optional[int]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return int(round(f))


def validate(trust: Any, reasons: Any, targets: Iterable[str], prev: Optional[Dict[str, int]] = None,
             strict: bool = True) -> Tuple[Dict[str, int], Dict[str, str], Optional[str]]:
    """LLM が出した信頼度を確かめる。戻り値は (信頼度, 理由, エラーの文 か None)。

    strict（会議のツール）：足りない人・範囲の外・知らない名前・理由のない変更はエラーにして、出し直させる。
    strict でない（探索中）：足りない人は前の値（なければ 50）で埋め、範囲の外は 0〜100 に収め、知らない名前は捨てる。"""
    targets = [t for t in targets]
    prev = dict(prev or {})
    trust = trust if isinstance(trust, dict) else {}
    reasons = reasons if isinstance(reasons, dict) else {}
    errors: List[str] = []
    out: Dict[str, int] = {}
    unknown = [k for k in trust if k not in targets]
    if unknown and strict:
        errors.append(f"信頼度を出せない名前: {', '.join(map(str, unknown))}（出すのは {', '.join(targets)}）")
    for t in targets:
        v = _as_int(trust.get(t))
        if v is None:
            if strict:
                errors.append(f"{t} の信頼度がない")
            out[t] = prev.get(t, NEUTRAL)
            continue
        if not 0 <= v <= 100:
            if strict:
                errors.append(f"{t} の信頼度 {v} が 0〜100 の外")
            v = max(0, min(100, v))
        out[t] = v
    why: Dict[str, str] = {}
    for t, v in out.items():
        r = str(reasons.get(t, "") or "").strip()
        changed = t in prev and prev[t] != v
        if changed and not r and strict:
            errors.append(f"{t} を {prev[t]} から {v} に変えた理由がない")
        if r and (changed or t not in prev):
            why[t] = r[:120]
    err = None
    if errors:
        err = "エラー：" + "。".join(errors) + "。" + TRUST_RULE
    return out, why, err


def record(root: Path, observer: str, tick: Any, when: str, trust: Dict[str, int],
           reasons: Optional[Dict[str, str]] = None, meeting: Optional[int] = None, **extra: Any) -> dict:
    """本人のフォルダの trust.jsonl・trust.txt と、system/trust.jsonl に書く。root は <history_root>"""
    root = Path(root)
    rec = {"tick": None if tick is None else int(tick), "when": when, "meeting": meeting, "observer": observer,
           "trust": {k: int(v) for k, v in trust.items()}, "reasons": dict(reasons or {})}
    rec.update(extra)
    line = json.dumps(rec, ensure_ascii=False)
    adir = root / "agents" / observer
    sdir = root / "system"
    with _lock:
        adir.mkdir(parents=True, exist_ok=True)
        sdir.mkdir(parents=True, exist_ok=True)
        with open(adir / TRUST_JSONL, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        with open(sdir / TRUST_JSONL, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        (adir / TRUST_TXT).write_text(render_text(load_records(adir / TRUST_JSONL)), encoding="utf-8")
    return rec


def _where(r: dict) -> str:
    w = WHEN_JA.get(r.get("when"), r.get("when") or "")
    if r.get("meeting"):
        w = f"会議{r['meeting']}・{w}" if r.get("when") != "meeting_start" else f"会議{r['meeting']}の始め"
    return w


def render_text(recs: List[dict], log_limit: int = 40) -> str:
    """trust.txt：今の信頼度と、信頼度を変えたときの理由（新しいものから）。1行1件"""
    out = ["各プレイヤーへの信頼度（0 はまったく信頼しない＝インポスターだと確信、50 は分からない、"
           "100 は完全に信頼する＝クルーだと確信）"]
    if not recs:
        return "\n".join(out + ["まだ記録がない"]) + "\n"
    cur = recs[-1].get("trust") or {}
    last_why: Dict[str, Tuple[str, str]] = {}
    for r in recs:
        for t, why in (r.get("reasons") or {}).items():
            last_why[t] = (why, f"tick {r.get('tick')}・{_where(r)}")
    out += ["", f"今の信頼度（tick {recs[-1].get('tick')}・{_where(recs[-1])}）"]
    for t, v in sorted(cur.items(), key=lambda kv: kv[1]):
        why = last_why.get(t)
        out.append((f"{t} {v}" + (f"（最後に変えた理由：{why[0]}。{why[1]}）" if why else "")).replace("\n", " "))
    out += ["", "変えたときの記録（新しい順）"]
    rows = []
    prev: Dict[str, int] = {}
    for r in recs:
        t_now = r.get("trust") or {}
        for t, v in t_now.items():
            if t in prev and prev[t] != v:
                why = str((r.get("reasons") or {}).get(t, "") or "理由なし").replace("\n", " ")
                rows.append(f"{r.get('tick')} {_where(r)} {t} {prev[t]}→{v}：{why}")
        prev = dict(t_now)
    out += list(reversed(rows))[:log_limit] or ["まだ変えていない"]
    return "\n".join(out) + "\n"


def parse_json_reply(text: str) -> Tuple[Any, Any]:
    """LLM の返事（JSON）から (trust, reasons) を取り出す。```json の囲みや前後の文があってもよい"""
    s = str(text or "").strip()
    if "```" in s:
        parts = s.split("```")
        s = next((p[4:] if p.startswith("json") else p for p in parts if "{" in p), s)
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None, None
    try:
        obj = json.loads(s[i:j + 1])
    except Exception:
        return None, None
    if not isinstance(obj, dict):
        return None, None
    return obj.get("trust"), obj.get("reasons")
