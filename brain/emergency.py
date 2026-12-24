"""緊急会議（死体の通報ではなく、ボタンで開かれた会議）を見分け、エージェントに渡す文を作る。

試合のサーバーは「緊急会議が始まった」としか知らせず、誰がなぜ開いたかは会議に届かない。記録係が書いたもの
（system/<名前>/）から読む：
  - 緊急会議か   history.jsonl の meeting_start の trigger が "emergency"（はっきり分かるときだけ緊急会議とみなす）
  - 開いた人     modules.jsonl の emergency の action "call"（探索中に開くと決めた記録）
  - 開いた理由   その reasoning。本人にだけ渡す（ほかの人には、本人が会議で話したことしか伝わらない）
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

CALL_WINDOW_TICKS = 1200    # 開くと決めてから会議が始まるまでの上限（歩いてボタンを押すまで。手元のログでは 200〜270）
RETRY_TICKS = 200           # 会議サーバーが会議を知ってから、記録が書かれるのを待って探し直す長さ
SAME_START_TICKS = 100      # 同じ会議の始まりの記録の、人によるずれ（手元のログでは 22 まで）
BUTTON_POS = (87, 66, 76)   # 緊急会議のボタン（env_adapter.EMERGENCY_BUTTON_POS と同じ）


@dataclass
class Emergency:
    tick: int
    opener: str = ""        # 開いた人（分からなければ空）
    reason: str = ""        # 開くと決めたときの考え（英語のことが多い）


def _rows(path: Path, *needles: str) -> list[dict]:
    """needles をすべて含む行だけを読む（書いている途中の行は飛ばす）"""
    if not path.is_file():
        return []
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if all(n in line for n in needles):
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def _button_distance(sysdir: Path, name: str, tick: int) -> float:
    """会議が始まる直前（始まると全員が席に移される）の、ボタンからの距離の 2 乗"""
    rows = [r for r in _rows(sysdir / name / "track.jsonl", '"pos"')
            if r.get("pos") and tick - 200 <= int(r.get("tick") or 0) < tick]
    if not rows:
        return float("inf")
    pos = max(rows, key=lambda r: r["tick"])["pos"]
    return sum((float(a) - b) ** 2 for a, b in zip(pos, BUTTON_POS))


def calls(sysdir: Path, name: str) -> list[dict]:
    """name が緊急会議を開くと決めた記録"""
    return [r for r in _rows(sysdir / name / "modules.jsonl", '"emergency"', '"call"')
            if r.get("module") == "emergency" and r.get("action") == "call"]


def find(sysdir: Path, names: list[str], tick: int) -> Optional[Emergency]:
    """tick のときに開かれている会議が緊急会議なら Emergency。通報の会議か、記録から分からなければ None。

    会議の始まりの記録から会議サーバーへの最初の連絡までは、実際の試合で 129〜683 tick かかる（多くは約 300）。
    だから tick の近くではなく、まだ終わっていない、いちばん新しい会議の始まりを探す"""
    rows = [r for n in names for r in _rows(sysdir / n / "history.jsonl", '"meeting_')
            if r.get("kind") in ("meeting_start", "meeting_end") and int(r.get("tick") or 0) <= tick + SAME_START_TICKS]
    ended = max((int(r["tick"]) for r in rows if r["kind"] == "meeting_end"), default=-1)
    starts = [r for r in rows if r["kind"] == "meeting_start" and int(r["tick"]) > ended]
    if not starts:
        return None
    last = max(int(r["tick"]) for r in starts)
    starts = [r for r in starts if last - int(r["tick"]) <= SAME_START_TICKS]
    triggers = {(r.get("data") or {}).get("trigger") for r in starts}
    if "emergency" not in triggers or "report" in triggers:
        return None
    start = min(int(r["tick"]) for r in starts)
    cands = []
    for n in names:
        rows = [r for r in calls(sysdir, n) if start - CALL_WINDOW_TICKS <= int(r.get("tick") or 0) <= start]
        if rows:
            cands.append((n, max(rows, key=lambda r: r["tick"])))
    if not cands:
        return Emergency(start)
    told = next((d["opener"] for r in starts if (d := r.get("data") or {}).get("opener")), "")
    cands = [c for c in cands if c[0] == told] or cands      # 記録係が決めた人に合わせる（行動履歴と食い違わない）
    # 何人も開こうとしていたら、始まる直前にボタンにいちばん近かった人
    name, row = cands[0] if len(cands) == 1 else min(cands, key=lambda c: _button_distance(sysdir, c[0], start))
    return Emergency(start, name, str(row.get("reasoning") or "").strip())


def facts(em: Emergency, new_dead: Optional[list[str]], first: bool) -> str:
    """全員（インポスターも）に渡す事実。new_dead は前の会議のあとに死亡が分かった人（分からなければ None）"""
    text = (f"{em.opener} が開いた緊急会議" if em.opener else "緊急会議（誰が開いたかは分からない）")
    text = f"【この会議】これは {text}で、死体の通報で始まったのではない。"
    if new_dead is None:
        return text
    since = "ゲームが始まってから" if first else "前の会議のあと"
    if new_dead:
        return text + f"{since}、新しく死亡が分かった人：{', '.join(new_dead)}（死体は通報されていない）。"
    return text + f"{since}、新しく死亡が分かった人はいない。"


def crew_guide(em: Emergency, name: str, new_dead: Optional[list[str]]) -> str:
    """クルーにだけ渡す進め方"""
    if em.opener == name:
        text = "あなたが開いたので、まず開いた理由（いつ・どこで・何を見たか）を話し、聞かれたことに答える。"
    else:
        who = em.opener or "開いた人"
        text = (f"まず {who} に、なぜ開いたのか（いつ・どこで・何を見たか）を必ず聞く。"
                "もう話していれば、はっきりしないところを聞き、同じことは繰り返し聞かない。")
    if new_dead is not None and not new_dead:
        text += ("新しいキルがないので、全員の居場所を順に確かめても手がかりになりにくい。"
                 "開いた理由が前の会議のキルや疑いのことなら、その続きを話し合う。"
                 "理由にはっきりした根拠がなければ、追放せず skip に投票する。")
    return text


def opener_note(em: Emergency) -> str:
    """開いた本人の最初の発言のときに渡す文"""
    text = "この緊急会議はあなたが開いた。みんなが理由を知りたがっているので、なぜ開いたのかを最初に話して。"
    if em.reason:
        text += f"\n開くと決めたときのあなたの考え（ほかの人には見えない）：{em.reason}"
    return text
