"""試合を重ねながら会議の tips（心得）を書き直していく実験（run_batch.py --evolve-role）の部品。

  - digest(game_dirs)   数試合ぶんの記録を、コーチ（会議サーバーの /coach）に読ませる文章にする。
                        試合ごとに：結果・正解（役職とキル）・会議の発言と投票・投票の結果・クルーの票の当たり
  - current_version / read_tips   tips_dir の <役職>.json の今の版（ファイルがなければ版 0 ＝ brain/core.py の初期の6項目）
  - report(batch_dir)   版ごとの成績（インポスターの勝率と Wilson の 95% 区間・クルーの票の当たり）と、版の変わり方

    python -m mineland.aria.evolve batch/evo_crew        # 版ごとの成績と、各版の6項目・変えた理由を表示
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from mineland.aria import batch

ROLES = ("crewmate", "imposter")
WIN_JA = {"crew": "クルーの勝ち", "imposter": "インポスターの勝ち"}
BY_JA = {"task": "タスクを全部終えた", "vote": "インポスターを全員追放した", "kill": "クルーを減らした",
         "timeout": "時間切れ"}
MEETINGS_MAX_CHARS = 14000   # 1 試合の会議の記録の上限（長い試合でコーチのプロンプトが膨らみすぎないように）


def tips_file(tips_dir: Path, role: str) -> Path:
    return Path(tips_dir) / f"{role}.json"


def read_tips(tips_dir: Path, role: str) -> Optional[Dict[str, Any]]:
    """最新の版（{"version", "tips", "changes", ...}）。ファイルがなければ None（版 0 ＝ 初期の6項目）"""
    p = tips_file(tips_dir, role)
    if not p.exists():
        return None
    hist = json.loads(p.read_text(encoding="utf-8")).get("history") or []
    return hist[-1] if hist else None


def current_version(tips_dir: Path, role: str) -> int:
    e = read_tips(tips_dir, role)
    return int(e["version"]) if e else 0


def history(tips_dir: Path, role: str) -> List[Dict[str, Any]]:
    p = tips_file(tips_dir, role)
    return (json.loads(p.read_text(encoding="utf-8")).get("history") or []) if p.exists() else []


# ──────────────────────────────────────────────
# コーチに読ませる記録
# ──────────────────────────────────────────────
def _truth_head(truth_md: Path) -> str:
    """truth.md の始め（役職とキルの表）。全員の記録（とても長い）は入れない"""
    if not truth_md.exists():
        return ""
    text = truth_md.read_text(encoding="utf-8")
    text = text.split("## 全員の記録", 1)[0]
    lines = [("##" + ln if ln.startswith("## ") else ln) for ln in text.splitlines() if not ln.startswith("# 正解の時系列")]
    return "\n".join(lines).strip()


def _meetings(meetings_md: Path) -> str:
    """会議の発言と投票（history/system/meetings.md）。「誰が作ったか」の列は外す"""
    if not meetings_md.exists():
        return "（会議の記録がない）"
    out = []
    for ln in meetings_md.read_text(encoding="utf-8").splitlines():
        if ln.startswith("# 会議の発言と投票"):
            continue
        if ln.startswith("## "):   # 試合の見出し（##）・その中の節（###）より下にする
            ln = "##" + ln
        if ln.startswith("|"):
            cells = ln.strip().strip("|").split("|")
            if len(cells) >= 6:
                ln = "|" + "|".join(cells[:5]) + "|"
        out.append(ln)
    text = "\n".join(out).strip() or "（会議はなかった）"
    if len(text) > MEETINGS_MAX_CHARS:
        text = text[:MEETINGS_MAX_CHARS] + "\n…（長いので、ここから先は省いた）"
    return text


def _vote_results(system: Path) -> List[str]:
    seen, out = set(), []
    for d in batch._jsonl(system / "truth.jsonl"):
        if d.get("kind") != "vote_result":
            continue
        data = d.get("data") or {}
        no = data.get("meeting")
        if no in seen:
            continue
        seen.add(no)
        out.append(f"- {d.get('text') or ''}")
    return out


def game_digest(game_dir: Path, label: Optional[str] = None) -> str:
    game_dir = Path(game_dir)
    system = game_dir / "history" / "system"
    row = batch.game_row(game_dir)
    win = WIN_JA.get(row.get("winner") or "", row.get("result") or "結果なし")
    by = BY_JA.get(row.get("win_by") or "", "")
    lines = [f"## {label or game_dir.name}",
             f"結果：{win}" + (f"（{by}）" if by else "") + f"。キル {row.get('kills', 0)}・会議 {row.get('meetings', 0)} 回・"
             f"追放 {row.get('ejections', 0)}（うちインポスター {row.get('imposters_ejected', 0)}）",
             f"クルーの票：{row.get('crew_votes', 0)} 票のうち、インポスターに {row.get('crew_votes_on_imposter', 0)}・"
             f"スキップ {row.get('crew_votes_skip', 0)}"]
    head = _truth_head(system / "truth.md")
    if head:
        lines += ["", "### 正解（プレイヤーには見えていない）", head]
    lines += ["", "### 会議の発言と投票", _meetings(system / "meetings.md")]
    vr = _vote_results(system)
    if vr:
        lines += ["", "### 投票の結果"] + vr
    return "\n".join(lines)


def digest(game_dirs: Sequence[Path]) -> str:
    return "\n\n".join(game_digest(g) for g in game_dirs)


def player_names(game_dirs: Sequence[Path]) -> List[str]:
    """tips に入れてはいけない名前（記録に出てくるプレイヤー全員）"""
    names = set()
    for g in game_dirs:
        truth = batch._jsonl(Path(g) / "history" / "system" / "truth.jsonl")
        names.update(batch._roles(truth))
        res = batch._json(Path(g) / "history" / "system" / "result.json") or {}
        names.update(res.get("imposters") or [])
    return sorted(n for n in names if n)


# ──────────────────────────────────────────────
# 版ごとの成績
# ──────────────────────────────────────────────
def _rows(batch_dir: Path) -> List[Dict[str, Any]]:
    """results.jsonl の行（同じ試合は最後の行）。tips_version がない行は除く"""
    rows: Dict[str, Dict[str, Any]] = {}
    for d in batch._jsonl(Path(batch_dir) / "results.jsonl"):
        if d.get("tips_version") is not None:
            rows[d.get("game")] = d
    return list(rows.values())


def by_version(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for v in sorted({int(r["tips_version"]) for r in rows}):
        rs = [r for r in rows if int(r["tips_version"]) == v and r.get("status") in ("ok", "timeout")]
        imp = sum(1 for r in rs if r.get("winner") == "imposter")
        cv = sum(int(r.get("crew_votes") or 0) for r in rs)
        on = sum(int(r.get("crew_votes_on_imposter") or 0) for r in rs)
        ej = sum(int(r.get("ejections") or 0) for r in rs)
        ej_imp = sum(int(r.get("imposters_ejected") or 0) for r in rs)
        out.append(dict(version=v, games=len(rs), imposter_wins=imp, wilson=batch.wilson(imp, len(rs)),
                        crew_votes=cv, crew_votes_on_imposter=on, ejections=ej, imposters_ejected=ej_imp))
    return out


def report(batch_dir: Path, role: Optional[str] = None) -> str:
    batch_dir = Path(batch_dir)
    meta = batch._json(batch_dir / "evolve.json") or {}
    role = role or meta.get("role") or "crewmate"
    tips_dir = Path(meta.get("tips_dir") or batch_dir / "tips")
    lines = [f"# tips の書き直し（{batch_dir.name}・{role}）", "",
             "| 版 | 試合 | インポスターの勝ち（95% 区間） | クルーの票がインポスターに | 追放のうちインポスター |",
             "|---|---|---|---|---|"]
    for s in by_version(_rows(batch_dir)):
        lines.append(f"| {s['version']} | {s['games']} | {batch._pct(s['imposter_wins'], s['games'])} | "
                     f"{batch._pct(s['crew_votes_on_imposter'], s['crew_votes'])} | "
                     f"{s['imposters_ejected']}/{s['ejections']} |")
    for e in history(tips_dir, role):
        lines += ["", f"## 版 {e['version']}" + (f"（版 {e['based_on']} から）" if e.get("based_on") is not None else "")]
        lines += [f"{i}. {t}" for i, t in enumerate(e.get("tips") or [], 1)]
        if e.get("changes"):
            lines.append(f"変えた理由：{e['changes']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="tips を書き直していくバッチの、版ごとの成績と版の変わり方")
    ap.add_argument("batch_dir")
    ap.add_argument("--role", choices=ROLES, default=None)
    a = ap.parse_args(argv)
    print(report(Path(a.batch_dir), a.role))


if __name__ == "__main__":
    main()
