"""インポスターに見せる「クルー全体のタスクの進み具合」を正しくする（既定で直す）。

公式（state/base.py の summarize_for_context）は、全体を「最初のクルーの数 × 3」と決め打ちし、試合のスクリプトが集めた
「残りの数」を引いて「終わった数」にする。--crew-tasks 5 だと残りが 30 から始まるので、終わった数は max(0, 18 - 30) = 0 のまま
（game5〜7 のインポスターはずっと `Team total mission progress: 0/18` を見ていた。クルーが 6 個終えた後も）。

ここでは、その行を「最初のクルーの数 × 1 人のタスクの数（--crew-tasks）」で計算し直した行に置き換える。
見せ方は 2 つ：
  exact=False（既定）  大まかな段階だけ（early / mid / late）。公式のコメントのとおり、本物の Among Us のタスクバーに近い
  exact=True           正確な数（公式の既定。公式はこれを「ゲームの情報のずる」と書いている）。--official-progress
文言は公式のまま。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, List, Optional, Sequence

_OFFICIAL = re.compile(
    r"^(Team total mission progress: .*|Warning: only \d+ missions left until crew wins\.|"
    r"Crew mission progress: \w+ stage|Warning: crew is close to winning\.)$")


def remaining_of(builders: Iterable[Any], per_crew: int) -> int:
    """クルー全員の残りのタスクの数。割り当てがまだ届いていない人は per_crew 個残っているとみなす（その人の分だけ）"""
    total = 0
    for sb in builders:
        if getattr(sb, "role", None) != "crewmate":
            continue
        status = getattr(sb, "mission_status", None) or {}
        total += len(sb.pending_missions()) if status else per_crew
    return total


def progress_lines(remaining: int, initial_crew: int, per_crew: int, exact: bool) -> List[str]:
    total = initial_crew * per_crew
    remaining = max(0, min(int(remaining), total))
    done = total - remaining
    if exact:
        out = [f"Team total mission progress: {done}/{total} (all {initial_crew} crewmates × {per_crew} each)"]
        if remaining <= 2:
            out.append(f"Warning: only {remaining} missions left until crew wins.")
        return out
    ratio = done / total if total > 0 else 0.0
    bucket = "early" if ratio < 1 / 3 else ("mid" if ratio < 2 / 3 else "late")
    out = [f"Crew mission progress: {bucket} stage"]
    if bucket == "late":
        out.append("Warning: crew is close to winning.")
    return out


def rewrite(text: str, sb: Any, per_crew: int, exact: bool) -> str:
    remaining = getattr(sb, "_global_mission_remaining", None)
    crew = getattr(sb, "_global_initial_crew", None)
    if not isinstance(text, str) or remaining is None or crew is None:
        return text
    lines = text.split("\n")
    idx = [i for i, l in enumerate(lines) if _OFFICIAL.match(l)]
    if not idx:
        return text
    new = progress_lines(remaining, crew, per_crew, exact)
    first = idx[0]
    keep = [l for i, l in enumerate(lines) if i not in set(idx)]
    keep[first:first] = new
    return "\n".join(keep)


_cfg = {"per_crew": 3, "exact": False}


def _wrap_summary(sb: Any) -> bool:
    orig = getattr(sb, "summarize_for_context", None)
    if not callable(orig) or getattr(orig, "_mission_progress", False):
        return False

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        try:
            return rewrite(text, sb, _cfg["per_crew"], _cfg["exact"])
        except Exception:
            return text

    summarize_for_context._mission_progress = True  # type: ignore[attr-defined]
    for mark in ("_human_view", "_kill_site", "_crew_watch"):
        if getattr(orig, mark, False):
            setattr(summarize_for_context, mark, True)
    sb.summarize_for_context = summarize_for_context
    return True


def install(agents: Sequence[Any], per_crew: Optional[int], exact: bool = False) -> List[str]:
    """インポスターの状況の説明に取り付ける。per_crew は --crew-tasks（None なら公式の 3）"""
    _cfg["per_crew"] = int(per_crew or 3)
    _cfg["exact"] = bool(exact)
    done = []
    for a in agents:
        sb = getattr(a, "state_builder", None)
        if getattr(a, "role", None) == "imposter" and sb is not None and _wrap_summary(sb):
            done.append(getattr(a, "bot_name", "?"))
    return done
