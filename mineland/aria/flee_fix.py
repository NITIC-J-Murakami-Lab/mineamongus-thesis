"""キルの後に「逃げる」と決めたのに、すぐ通報に切り替わるのを直す（既定で入る。--official-flee で公式のまま。①）。

公式の aria_agent.run は、キルの直後に死体が近くにあると、確率 self_report_probability（10%）で通報するかを考え、
残りの 90% は逃げる。ところが逃げると決めた時点で _last_mode が EXPLORE に変わり、次に呼ばれたとき（2 ステップ後）は
まだ死体のそばなので、同じ死体について「通報するか」を LLM に聞く。通報と答えると、逃げる JS が通報の JS に替わる。
parity の試合では、キルした本人の通報 11 回のうち 8 回がこの流れだった（10% のはずの自己通報が半分以上になっていた）。

直し方：逃げると決めたときに近くにあった死体は、次のどちらかまで「近くに死体がある」に数えない。
  - 死体から left_radius 以上離れた（その後に戻ってくれば、今までどおり LLM が決める）
  - hold_ticks たった（逃げる先に行けず、近くに留まっているとき）
もう 1 つ：公式は「キルの行動の途中で死体が近くにあれば、自分がキルした」とみなす。12/25 の試合では、Noah が James をキルしたとき、
同じ James を狙っていた Michael が自分のキルと取り違えて逃げ、会議で「見つけたのに通報しなかった」と疑われて追放された。
近くの死体がどれも相方のキルのものと分かっているときは、公式の通報の判断（LLM に聞く）に回す（install の owner）。
変えないもの：最初の 10%、ほかの死体、クルー（キルを目撃したクルーが「通報しない」と決めたときは kill_witness.py が同じ待ち方を使う）、planner が自分で report を選んだとき。指示の文は足さない。
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Sequence, Tuple

FOUND_RADIUS = 10.0  # 公式の CORPSE_SEARCH_RADIUS
LEFT_RADIUS = 15.0   # 公式が死体を見つける距離は 10。境目で行き来して何度も聞かないよう、少し広くする
HOLD_TICKS = 600     # 30 秒
SAME_CORPSE = 1.5    # 観測ごとの位置のずれ


def _hdist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[2] - b[2])


def _near_bodies(state: Any) -> list:
    """公式が「近い」とみなす死体（10 ブロック）"""
    me = getattr(state, "own_position", None)
    cs = list(getattr(state, "visible_corpses", None) or [])
    return [c for c in cs if me is None or _hdist(c.position, me) <= FOUND_RADIUS]


@dataclass
class _Hold:
    name: str
    held: List[Tuple[Tuple[float, float, float], int]] = field(default_factory=list)   # (死体の位置, 逃げると決めた tick)
    state: Any = None        # この run で死体が近くにあると答えたときの観測

    def update(self, state: Any) -> None:
        """離れた死体と、時間のたった死体を外す"""
        tick, me = int(getattr(state, "tick", 0) or 0), getattr(state, "own_position", None)
        keep = []
        for pos, t0 in self.held:
            if tick - t0 >= HOLD_TICKS:
                print(f"[FleeFix] {self.name}: {HOLD_TICKS} tick たったので、近くの死体をまた通報の判断に入れる")
            elif me is not None and _hdist(me, pos) >= LEFT_RADIUS:
                print(f"[FleeFix] {self.name}: 死体から離れた（次に近くで見たら、通報するかを考える）")
            else:
                keep.append((pos, t0))
        self.held = keep

    def visible(self, state: Any) -> Any:
        """待っている死体を除いた観測（元の観測は変えない）"""
        cs = list(getattr(state, "visible_corpses", None) or [])
        left = [c for c in cs if not any(_hdist(c.position, p) <= SAME_CORPSE for p, _ in self.held)]
        if len(left) == len(cs):
            return state
        out = copy.copy(state)
        out.visible_corpses = left
        return out


def _wrap(agent: Any, name: str, owner: Optional[Callable[[str, Any], Optional[tuple]]] = None) -> bool:
    ad, run = getattr(agent, "env_adapter", None), getattr(agent, "run", None)
    near = getattr(ad, "has_nearby_corpse", None)
    if not callable(run) or not callable(near) or getattr(near, "_flee_fix", False):
        return False
    h = _Hold(name)

    def has_nearby_corpse(game_state):
        h.update(game_state)
        res = near(h.visible(game_state))
        if res:
            h.state = game_state
            # 公式は「_last_mode が KILL なら自分のキル」とみなす。自分のものでも不明なものでもなければ、KILL を外して通報の判断へ
            if owner is not None and getattr(agent, "_last_mode", None) == "KILL" \
                    and all((owner(name, c.position) or (None,))[0] is False for c in _near_bodies(h.visible(game_state))):
                agent._last_mode = "EXPLORE"
                print(f"[FleeFix] {name}: 近くの死体は自分のキルではないので、逃げずに通報するかを考える")
        return res

    def run_fixed(*a, **k):
        h.state = None
        before = getattr(agent, "_last_mode", None)
        action = run(*a, **k)
        # 公式は、死体が近くにあるとき、逃げる（EXPLORE）か通報の判断（REPORT）のどちらかで必ず return する
        if h.state is not None and before == "KILL" and getattr(agent, "_last_mode", None) == "EXPLORE":
            tick, st = int(getattr(h.state, "tick", 0) or 0), h.state
            for c in getattr(st, "visible_corpses", None) or []:
                if st.own_position is None or _hdist(c.position, st.own_position) < LEFT_RADIUS:
                    h.held.append((tuple(c.position), tick))
            print(f"[FleeFix] {name}: 逃げると決めたので、離れるまで（長くて {HOLD_TICKS} tick）この死体の通報は考えない")
        return action

    has_nearby_corpse._flee_fix = True  # type: ignore[attr-defined]
    run_fixed.__dict__.update(getattr(run, "__dict__", {}))
    ad.has_nearby_corpse = has_nearby_corpse
    agent.run = run_fixed
    return True


def install(agents: Sequence[Any], owner: Optional[Callable[[str, Any], Optional[tuple]]] = None) -> List[str]:
    """インポスターだけに取り付ける。owner は RecordingEnv.body_owner（渡さなければ、相方の死体の見分けはしない）"""
    return [getattr(a, "bot_name", "?") for a in agents
            if getattr(a, "role", None) == "imposter" and _wrap(a, getattr(a, "bot_name", "?"), owner)]
