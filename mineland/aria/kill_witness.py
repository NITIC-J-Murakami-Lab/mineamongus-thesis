"""キルを目の前で見たクルーに、すぐ通報するかを考えさせ、見たことを覚えさせる（② 人間と条件をそろえる。--no-kill-witness で外す）。

公式の Aria は、キルを見ても「死体が近くにある」としか扱わず、誰が殺したかを本人に知らせない。過去の試合では、犯人と被害者を
キルの瞬間まで見ていたクルーの記録に「死体を見つけた。近くに Jason がいた」や「Steve が見えなくなった」としか残らず、
会議で「近くにいただけで断定はできない」と言っていた。人間なら、誰が殺したかを見て分かる。

見たかどうかは記録係（recorder/env_wrapper.py の _kill_sight）が決める：キルの直前の観測で、犯人と被害者の両方が見えていた
（in_sight で 24 ブロック以内）生きているクルーだけ。近くにいても見えていなければ知らせない。犯人の決まらないキルも知らせない。

  1. history.log に「キルの目撃」の行が残る（記録係）
  2. 今の行動を止め、次の run で「今すぐ通報するか」を LLM に 1 回聞く（通報しろとは書かない。どちらを選んでもよい）
     - 考えている間に前の行動が続くと、死体から離れてしまう（g17 の James は通報まで 19 秒かかった）ので、先に止める
     - 通報しないと決めたら、その死体から離れる（15 ブロック）か 600 tick たつまで、公式の「死体が近い → 通報するか」は聞かない
       （すぐ聞き直されて決めたことが打ち消されるため。planner が自分で report を選ぶのは止めない）
  3. その後も試合の終わりまで、計画などの状況に [KILLS YOU SAW] として事実を見せる

インポスターの側（見られたかもしれない）は、記録係が本人の「キル」の行に書き、kill_memory.py が探索中にも見せる。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .flee_fix import _Hold, _hdist
from .kill_memory import PURPOSES, TICKS_PER_SEC, _place, _purpose, body_state, read_rows

EXPIRE_TICKS = 400       # 見てからこの時間たったら、もう聞かない（会議や、長い考え中で遅れたとき）
CORPSE_Y = 63.5          # データパックが死体を置く高さ
HEAD = "[KILLS YOU SAW] (you saw it with your own eyes)"

SYSTEM = """\
You are {name}, a CREWMATE in an Among Us-style Minecraft game.
You have just seen someone being killed, with your own eyes.

Decide whether to go and report the body right now. It is your own call:
- true: walk to the body and report it. A meeting starts, and you can tell everyone what you saw.
- false: do not report it now. You go on moving, and you can still report it or talk about it later.

OUTPUT (JSON):
{{
  "should_report": true/false,
  "reasoning": "<1-2 sentences>"
}}
"""


def _names(ns: Sequence[str]) -> str:
    return " and ".join(ns)


def kills_seen_text(rows: Sequence[dict], tick: int, me: str = "") -> Optional[str]:
    lines = []
    for r in rows:
        d = r.get("data") or {}
        if r.get("kind") != "kill_witness":
            continue
        t = int(r.get("tick", 0))
        lines.append(f"  You saw {_names(d.get('players') or [])} kill {d.get('victim')}, in {_place(d.get('place'))}, "
                     f"{max(0, tick - t) // TICKS_PER_SEC} s ago, about {max(1, d.get('dist') or 0):.0f} block(s) from you; "
                     f"{body_state(rows, t, d.get('victim'), me)}")
    return "\n".join([HEAD] + lines) if lines else None


def _raw(obs: Any, key: str) -> Any:
    v = getattr(obs, key, None)
    return obs.get(key) if v is None and isinstance(obs, dict) else v


class _Witness:
    def __init__(self, agent: Any, action_cls: Any):
        self.agent, self.name, self.action = agent, getattr(agent, "bot_name", "?"), action_cls
        self.event: Optional[dict] = None
        self.stopped = False
        self.lock = threading.Lock()
        self.hold = _Hold(self.name)

    def put(self, event: dict) -> None:
        with self.lock:
            self.event, self.stopped = event, False

    def take(self) -> None:
        with self.lock:
            self.event = None

    # ── 判断 ──────────────────────────────────────────────
    def decide(self, state: Any, ev: dict) -> bool:
        a = self.agent
        rm, sb = a.report_module, a.state_builder
        who = _names(ev["killers"])
        me = getattr(state, "own_position", None)
        near = f"The body is about {_hdist(me, ev['pos']):.0f} blocks from you. " if me is not None else ""
        seen = {p.name: p for p in getattr(state, "visible_players", None) or [] if getattr(p, "in_sight", True)}
        where = []
        for k in ev["killers"]:
            p = seen.get(k)
            where.append(f"{k} is still in sight, about {_hdist(me, p.position):.0f} blocks from you."
                         if p is not None and me is not None else f"{k} is not in your sight right now.")
        fact = (f"You just saw {who} kill {ev['victim']}, about {max(1, ev['dist']):.0f} block(s) from you. " + near + " ".join(where))
        chain = getattr(rm, "_chain", None)
        policy, reason = "witness", ""
        try:
            if chain is None:
                raise RuntimeError("LLM がない")
            from langchain_core.messages import HumanMessage, SystemMessage
            try:
                from mineland.aria.llm import set_current_agent
                set_current_agent(self.name)      # トークンの数え先（公式の run と同じ）
            except ImportError:
                pass
            ctx = f"{sb.summarize_for_context('report', recent_chat_k=5)}\n{a.memory.get_context('report')}"
            human: List[dict] = [{"type": "text", "text": f"Context:\n{ctx}\n\n{fact}\nDecide whether to report now."}]
            rgb = getattr(state, "rgb_base64", None)
            if rgb and getattr(getattr(a, "config", None), "use_vision", True):
                human.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{rgb}", "detail": "low"}})
            res = chain.invoke([SystemMessage(content=SYSTEM.format(name=self.name)), HumanMessage(content=human)])
            report, reason = bool(res.get("should_report", True)), str(res.get("reasoning", ""))
        except Exception as e:  # noqa: BLE001  聞けなければ、公式の通報の判断と同じく「通報する」にする
            report, policy, reason = True, "witness_rule", f"{type(e).__name__}: {str(e)[:120]}"
        print(f"[KillWitness] {self.name}: {who} が {ev['victim']} をキルするのを見た → "
              f"{'通報する' if report else '今は通報しない'} | {reason}")
        a.memory.add_module_entry("report", {
            "tick": int(getattr(state, "tick", 0) or 0), "action": "report" if report else "ignore", "reasoning": reason,
            "policy": policy, "witnessed": {"killers": list(ev["killers"]), "victim": ev["victim"], "tick": ev["tick"]},
            "summary": f"Saw {who} kill {ev['victim']} → {'REPORT' if report else 'do not report now'}: {reason}"})
        return report

    def report_js(self, ev: dict) -> str:
        """死体の位置（見たときの被害者の位置）を渡して、通報の JS を作る（report_fix の JS のときだけ使われる）"""
        from . import report_fix
        x, _, z = ev["pos"]
        report_fix._local.known = (x, CORPSE_Y, z)
        try:
            return type(self.agent.env_adapter).build_report_js()
        finally:
            report_fix._local.known = None

    def run(self, orig, obs, *a, **k):
        ev = self.event
        if ev is None:
            return orig(obs, *a, **k)
        ag = self.agent
        tick = int(_raw(obs, "tick") or 0)
        if (k.get("done") or (len(a) > 1 and a[1]) or _raw(obs, "phase") == 1 or _raw(obs, "ghost") == 1
                or tick - ev["tick"] > EXPIRE_TICKS):
            self.take()
            print(f"[KillWitness] {self.name}: 会議・死亡・時間切れのため、通報するかは聞かない")
            return orig(obs, *a, **k)
        if tick < ev["tick"]:        # 見る前の観測で考え始めていた
            return orig(obs, *a, **k)
        state = ag.env_adapter.parse_obs(obs)
        if getattr(state, "is_ghost", False) or getattr(state, "phase", 0) == 1:
            self.take()
            return orig(obs, *a, **k)
        ag.state_builder.update(state)
        if not self.stopped:         # まず今の行動を止める（考えている間に離れないように）
            self.stopped = True
            return self.action(type=self.action.NEW, code=type(ag.env_adapter).build_interrupt_js())
        self.take()
        report = self.decide(state, ev)
        ag._last_mode = "REPORT"     # 公式の死体の割り込みと同じ
        ag._needs_body_scan = False
        if not report:
            self.hold.held.append(((ev["pos"][0], CORPSE_Y, ev["pos"][2]), tick))
        save = getattr(ag, "_maybe_save", None)
        if callable(save):
            save()
        return self.action(type=self.action.NEW, code=self.report_js(ev) if report else "")


def _wrap_summary(name: str, sb: Any, path: Path) -> None:
    orig = sb.summarize_for_context
    warned: list = []

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        if _purpose(a, k) not in PURPOSES or not isinstance(text, str):
            return text
        try:
            line = kills_seen_text(read_rows(path), int(getattr(sb, "tick", 0) or 0), name)
        except Exception as e:  # noqa: BLE001  見せられなくても試合は止めない
            if not warned:
                warned.append(True)
                print(f"[KillWitness] {name}: 見たキルを状況に出せなかった（{type(e).__name__}: {e}）")
            return text
        return f"{text}\n{line}" if line else text

    summarize_for_context.__dict__.update(getattr(orig, "__dict__", {}))
    sb.summarize_for_context = summarize_for_context


class KillWitness:
    """script が作る窓口。記録係の知らせ（on_sight）を受け、AsyncStepper に「待たせずに呼ぶ人」（urgent）を教える"""

    def __init__(self) -> None:
        self.by_name: Dict[str, _Witness] = {}

    def on_sight(self, name: str, event: dict) -> None:
        w = self.by_name.get(name)
        if w is not None:
            w.put(event)

    def urgent(self, name: str) -> bool:
        w = self.by_name.get(name)
        return w is not None and w.event is not None


def install(agents: Sequence[Any], history_dir: Any, action_cls: Any = None) -> KillWitness:
    """クルーだけに取り付ける。action_cls は mineland.Action（省くと、エージェントの定義のあるモジュールから取る）"""
    kw = KillWitness()
    for ag in agents:
        run, sb, ad = getattr(ag, "run", None), getattr(ag, "state_builder", None), getattr(ag, "env_adapter", None)
        if getattr(ag, "role", None) != "crewmate" or not callable(run) or sb is None or ad is None \
                or getattr(ag, "report_module", None) is None or getattr(run, "_kill_witness", False):
            continue
        w = _Witness(ag, action_cls or getattr(sys.modules[type(ag).__module__], "Action"))

        def run_witness(obs, *a, _w=w, _run=run, **k):
            return _w.run(_run, obs, *a, **k)

        def has_nearby_corpse(state, _w=w, _near=ad.has_nearby_corpse):
            if _w.hold.held:
                _w.hold.update(state)
                state = _w.hold.visible(state)
            return _near(state)

        run_witness.__dict__.update(getattr(run, "__dict__", {}))
        run_witness._kill_witness = True  # type: ignore[attr-defined]
        ag.run, ad.has_nearby_corpse = run_witness, has_nearby_corpse
        _wrap_summary(w.name, sb, Path(history_dir) / "system" / w.name / "history.jsonl")
        kw.by_name[w.name] = w
    return kw
