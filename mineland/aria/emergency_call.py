"""緊急会議を開くかの判断を直す（② 条件をそろえる。--official-emergency で公式のまま）。

公式の EmergencyModule は、クルーが見張り（周りを見回す）を終えて、何か目に留まったときだけ動く。渡すのは画面と、
見えている人の位置・公式側の疑いの値・前の会議の結果だけなので、「今、死体も怪しい動きも見えない」で終わり、
前の会議で解決しなかったキルの続きを話すために開くことがなかった（14 試合・126 回の判断で、開いたのは 2 回。
どちらも、今見えたものが理由）。人間のプレイヤーなら、前の会議で誰が何を言ったかも、誰を疑っているかも覚えている。

  A. 材料：本人の信頼度と理由・前の会議の発言と投票の結果・最近の行動と目撃の記録を渡す（どれも本人のフォルダのもの）
  B. 理由の例：「前の会議で解決しなかったキルについて、新しいことに気づいた」を足す。前と同じ話だけなら開かない
  C. きっかけ：探索中に誰かへの信頼度が大きく下がったら、何も目に留まらなくても、次の見張りの終わりに考える
  上限：1 人 1 試合 1 回まで（開きに行ったのに会議が始まらなかったら、もう一度開ける）

インポスターは、公式の作りでは緊急会議の判断に来ないので触らない。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple

from . import trust_store

TRUST_DROP = 20            # 信頼度がこれ以上下がって（探索を始めてから、または前に考えてから）
TRUST_LOW = 40             # これ以下になったら、開くかを考える
RETRY_TICKS = 1200         # 開きに行ってからこの間に会議が始まらなければ、開けなかったとみなす
MAX_RECORD_LINES = 30
MAX_MEETING_LINES = 40
MAX_LINE_CHARS = 220

# 公式の _VLM_SYSTEM_CREWMATE の書き換え（どれかが見つからなければ触らない）
_EDITS = (
    ("- You suspect someone strongly based on what you've seen\n",
     "- You suspect someone strongly based on what you've seen\n"
     "- A kill from an earlier meeting is still unsolved, and you now have something NEW about it: a new sighting, or a\n"
     "  mismatch between what someone said in the last meeting and your own record that nobody has pointed out yet\n"
     "You do NOT need to see a body or suspicious behavior right now if one of these reasons applies.\n"
     "Each player can call only one emergency meeting per game.\n"),
    ("- A meeting was called recently (waste of time)\n",
     "- You would only repeat what was already said in the last meeting (waste of time)\n"),
)
_original: dict = {}


def patch_prompt(module: Any, enable: bool = True) -> bool:
    """クルーの判断のプロンプトに B を入れる（enable=False で公式の文に戻す）"""
    text = _original.get(id(module), getattr(module, "_VLM_SYSTEM_CREWMATE", None))
    if not isinstance(text, str) or any(text.count(a) != 1 for a, _ in _EDITS):
        return False
    _original[id(module)] = text
    if enable:
        for a, b in _EDITS:
            text = text.replace(a, b)
    module._VLM_SYSTEM_CREWMATE = text
    return True


def _lines(path: Path) -> List[str]:
    try:
        return [x[:MAX_LINE_CHARS] for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError:
        return []


def last_meeting(lines: List[str]) -> List[str]:
    """会議の記録から、最後の会議の見出し・発言・結果（長ければ見出しと後ろのほう）"""
    heads = [i for i, x in enumerate(lines) if re.match(r"(# )?会議\d+(（|$)", x)]
    if not heads:
        return []
    sec = lines[heads[-1]:]
    return sec if len(sec) <= MAX_MEETING_LINES else sec[:1] + ["…"] + sec[-(MAX_MEETING_LINES - 2):]


def build_context(agent_dir: Path) -> str:
    """A：本人の信頼度・前の会議・最近の記録"""
    agent_dir = Path(agent_dir)
    out: List[str] = []
    recs = trust_store.load_records(agent_dir / trust_store.TRUST_JSONL)
    if recs:
        why: dict = {}
        for r in recs:
            why.update(r.get("reasons") or {})
        out.append("[YOUR TRUST] 0 = sure they are an imposter, 50 = unknown, 100 = sure they are a crewmate")
        out += [f"  {p}: {v}" + (f" ({why[p]})" if why.get(p) else "")
                for p, v in sorted((recs[-1].get("trust") or {}).items(), key=lambda kv: kv[1])]
    meeting = last_meeting(_lines(agent_dir / trust_store.MEETINGS_FILE))
    if meeting:
        out += ["[LAST MEETING] what was said, and the result"] + ["  " + x for x in meeting]
    record = _lines(agent_dir / trust_store.HISTORY_FILE)[-MAX_RECORD_LINES:]
    if record:
        out += ["[YOUR RECORD] what you did and saw (tick, place)"] + ["  " + x for x in record]
    return "\n".join(out)


@dataclass
class _State:
    called_at: Optional[int] = None      # 開きに行くと決めた tick
    meetings: int = 0                    # そのときまでの会議の数
    considered: int = 0                  # trust.jsonl の何件目までを C で考え終えたか
    trigger: str = ""                    # C のきっかけの文（まだ考えていなければ）


def trust_drop(recs: List[dict], start: int) -> str:
    """C：探索を始めてから（または前に考えてから）大きく下がった相手。なければ空"""
    if not recs or recs[-1].get("when") != "explore" or len(recs) <= start:
        return ""
    base = max((i for i, r in enumerate(recs) if r.get("when") != "explore"), default=0)
    base = max(base, start - 1, 0)
    old, new = recs[base].get("trust") or {}, recs[-1].get("trust") or {}
    why: dict = {}
    for r in recs[base + 1:]:
        why.update(r.get("reasons") or {})
    drops: List[Tuple[int, str]] = [(old[p] - v, f"{p} {old[p]} -> {v}" + (f" ({why[p]})" if why.get(p) else ""))
                                    for p, v in new.items()
                                    if p in old and old[p] - v >= TRUST_DROP and v <= TRUST_LOW]
    return ", ".join(t for _, t in sorted(drops, reverse=True))


class _Memory:
    """公式の memory に、判断のときだけ A と C の文を足して見せる。記録（add_module_entry など）は元の memory がする"""

    def __init__(self, memory: Any, extra: str, trigger: str):
        self._memory, self._extra, self._trigger = memory, extra, trigger

    def __getattr__(self, item: str) -> Any:
        return getattr(self._memory, item)

    def get_context(self, *a: Any, **k: Any) -> str:
        return "\n\n".join(x for x in (self._memory.get_context(*a, **k), self._extra) if x)

    def add_module_entry(self, module: str, entry: dict, *a: Any, **k: Any) -> Any:
        return self._memory.add_module_entry(module, dict(entry, trigger="trust" if self._trigger else "scan"), *a, **k)


def _allowed(s: _State, tick: int, meetings: int) -> bool:
    if s.called_at is None:
        return True
    if meetings > s.meetings:            # 開きに行ったあとに会議が始まった
        return False
    if tick - s.called_at < RETRY_TICKS:
        return False
    s.called_at = None                   # 会議が始まらなかった
    return True


def _wrap(agent: Any, agent_dir: Path) -> bool:
    em, sv = getattr(agent, "emergency_module", None), getattr(agent, "surveillance_module", None)
    if em is None or sv is None or getattr(em, "_emergency_call", False):
        return False
    s = _State()
    run, observation = em.run, sv.get_last_observation

    def get_last_observation() -> Optional[str]:
        obs = observation()
        try:
            recs = trust_store.load_records(agent_dir / trust_store.TRUST_JSONL)
            s.trigger = trust_drop(recs, s.considered)
            if s.trigger:
                s.considered = len(recs)
        except Exception as e:  # noqa: BLE001  きっかけを調べられなくても、公式の動きはそのまま
            print(f"[Emergency] {agent.bot_name} の信頼度を読めなかった（{type(e).__name__}: {e}）")
            s.trigger = ""
        return obs or (f"Your trust dropped: {s.trigger}" if s.trigger else obs)

    def emergency_run(game_state: Any, state_builder: Any, memory: Any, verbose: bool = False) -> Optional[dict]:
        tick, n = int(getattr(game_state, "tick", 0) or 0), int(getattr(state_builder, "_meeting_count", 0) or 0)
        trigger, s.trigger = s.trigger, ""
        if not _allowed(s, tick, n):
            return None
        extra = build_context(agent_dir)
        if trigger:
            extra += f"\n[WHY YOU ARE THINKING ABOUT THIS NOW] While exploring, your trust dropped: {trigger}"
        extra += ("\nIf you call, name the concrete fact in \"reasoning\" (who, when, where, and what is new). "
                  "You will be asked to explain it first in the meeting.")
        result = run(game_state, state_builder, _Memory(memory, extra, trigger), verbose)
        if result and str(result.get("code", "")).strip():
            s.called_at, s.meetings = tick, n
            print(f"[Emergency] {agent.bot_name} が緊急会議を開きに行く"
                  f"（きっかけ：{'信頼度が下がった ' + trigger if trigger else '見回して目に留まった'}）")
        return result

    em.run, sv.get_last_observation = emergency_run, get_last_observation
    em._emergency_call = True
    return True


def install(agents: List[Any], history_dir: Any, module: Any = None) -> List[str]:
    """クルーに A〜C と上限を付ける。付けた人の名前を返す（公式のプロンプトが想定と違えば、何も付けない）"""
    if module is None:
        from mineland.aria.modules import emergency_module as module  # 公式実装（Docker の中）
    if not patch_prompt(module):
        return []
    return [a.bot_name for a in agents if getattr(a, "role", "") == "crewmate"
            and _wrap(a, Path(history_dir) / "agents" / a.bot_name)]
