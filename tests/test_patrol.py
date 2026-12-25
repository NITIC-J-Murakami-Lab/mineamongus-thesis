"""インポスターの巡回（mineland/aria/patrol.py）のテスト。公式の MoveModule の流れを偽物でまねる"""

import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import kill_site as ks  # noqa: E402
from mineland.aria import patrol as pt  # noqa: E402

PM = """[Fake Mission Locations]
- All mission locations:
  1: (81, 65, 65)    2: (101, 65, 89)   3: (107, 65, 125)  4: (118, 65, 114)
  5: (106, 65, 94)   6: (123, 65, 62)   7: (97, 65, 39)    8: (91, 65, 116)
"""


class Action:
    RESUME, NEW = 0, 1

    def __init__(self, type, code):
        self.type, self.code = type, code


@pytest.fixture(autouse=True)
def _fake_action(monkeypatch):
    for mod in ("mineland.sim", "mineland.sim.data"):
        if mod not in sys.modules:
            monkeypatch.setitem(sys.modules, mod, types.ModuleType(mod))
    monkeypatch.setitem(sys.modules, "mineland.sim.data.action", types.SimpleNamespace(Action=Action))
    ks._tracks.clear()
    ks._cfg = ks.KillSiteConfig()
    yield
    pt._mem.clear()


class FakeMove:
    """公式の MoveModule.run と同じ順：summarize → _chain.invoke → codegen.generate"""

    def __init__(self, answer):
        self.personal_message = PM
        self.answer = answer
        self.seen_prompt = None
        outer = self

        class Chain:
            def invoke(self, messages):
                outer.seen_prompt = messages[-1].content
                return {"target_player": outer.answer, "reasoning": "r"}

        class Codegen:
            def generate(self, plan_text, obs, **k):
                return Action(Action.NEW, "LLM_CODE")

        self._chain, self._codegen = Chain(), Codegen()

    def run(self, raw_obs, game_state, state_builder=None, memory=None):
        msg = NS(content="Context:\n...\n\nDecide where to move.")
        r = self._chain.invoke([NS(content="sys"), msg])
        a = self._codegen.generate(f"Navigate toward '{r['target_player']}' safely. r", "obs", tick=game_state.tick)
        return {"code": a.code}


def make(answer, name="James"):
    sb = NS(teammate="Olivia", update=lambda gs: None)
    agent = NS(role="imposter", bot_name=name, move_module=FakeMove(answer), state_builder=sb)
    assert pt.install([agent, NS(role="crewmate", bot_name="Steve")]) == [name]
    return agent


def gs(tick, pos, players=()):
    return NS(tick=tick, phase=0, own_position=pos, visible_players=list(players))


def test_options_prefer_recent_crew_and_unchecked_spots_and_avoid_the_mate():
    a = make("wander")
    sb = a.state_builder
    sb.update(gs(100, (81, 65, 65), [NS(name="Steve", position=(97, 65, 41)),      # 7 の近くに Steve
                                     NS(name="Olivia", position=(118, 65, 112))]))  # 4 の近くに相棒
    opts = pt.choose("James", 200, (81, 65, 65))
    ids = [o["id"] for o in opts]
    assert ids[0] == 7 and 1 not in ids and 4 not in ids                 # 1 は今いる場所（見に行った）
    assert opts[0]["crew"] == "Steve" and opts[0]["checked_age"] is None
    o4 = pt.score("James", 200, (81, 65, 65), 4)
    assert o4["mate_near"] and o4["score"] < pt.score("James", 200, (81, 65, 65), 3)["score"]
    assert "you saw Steve near here" in pt.option_line(opts[0])


def test_wander_or_patrol_uses_fixed_js_and_names_go_to_the_llm():
    a = make("patrol2")
    out = a.move_module.run(None, gs(500, (81, 65, 65)))
    assert "[PATROL OPTIONS]" in a.move_module.seen_prompt and "patrol3:" in a.move_module.seen_prompt
    opt = pt.memory("James").options[1]
    assert "patrolTaskSpot" in out["code"] and f"task spot {opt['id']}" in out["code"]
    a.move_module.answer = "wander"
    assert "patrolTaskSpot" in a.move_module.run(None, gs(520, (81, 65, 65)))["code"]
    a.move_module.answer = "Steve"
    assert a.move_module.run(None, gs(540, (81, 65, 65)))["code"] == "LLM_CODE"


def test_kill_site_area_is_skipped():
    make("wander")
    ks.record_kill("James", (97, 65, 40), 100)
    ids = [o["id"] for o in pt.choose("James", 300, (81, 65, 65))]
    assert 7 not in ids


@pytest.mark.skipif(shutil.which("node") is None, reason="node がない")
def test_patrol_js_is_valid_javascript(tmp_path):
    make("wander")
    opt = pt.choose("James", 0, (81, 65, 65))[0]
    js = pt.build_patrol_js("James", "Olivia", opt)
    (tmp_path / "p.js").write_text("async function wrapper(bot) {\n" + js + "\n}\n", encoding="utf-8")
    r = subprocess.run(["node", "--check", str(tmp_path / "p.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
