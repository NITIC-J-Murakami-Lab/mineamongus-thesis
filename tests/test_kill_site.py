"""キルの後（mineland/aria/kill_site.py）のテスト"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import fake_task as ft  # noqa: E402
from mineland.aria import kill_site as ks  # noqa: E402

PM = """[Fake Mission Locations]
- All mission locations:
  1: (81, 65, 65)    2: (101, 65, 89)   3: (107, 65, 125)  4: (118, 65, 114)
"""


@pytest.fixture(autouse=True)
def _reset():
    ks._tracks.clear()
    ks._cfg = ks.KillSiteConfig()
    yield
    ks._tracks.clear()


def gs(tick, ready, phase=0, pos=(80.0, 65.0, 66.0)):
    return NS(tick=tick, attack_ready=ready, phase=phase, own_position=pos)


def test_kill_is_ready_dropping_outside_meetings():
    assert ks.on_update("James", gs(100, False)) is None
    assert ks.on_update("James", gs(300, True)) is None
    s = ks.on_update("James", gs(320, False))
    assert s is not None and s.pos == (80.0, 65.0, 66.0) and s.tick == 320
    assert ks.active_site("James", 1000) is s and ks.active_site("James", 2200) is None   # 1800 tick で終わり
    assert "KILL SITE" in ks.site_line("James", 400) and "Cafeteria" in ks.site_line("James", 400)
    assert "self-report" in ks.site_line("James", 400)
    ks.on_update("James", gs(900, False, phase=1))                     # 会議が来たら終わり
    assert ks.active_site("James", 950) is None


def test_meeting_end_and_game_start_are_not_kills():
    ks.on_update("James", gs(150, True))
    assert ks.on_update("James", gs(180, False)) is None               # 試合の始め
    ks.on_update("James", gs(1000, True))
    ks.on_update("James", gs(1500, True, phase=2))                      # 会議
    assert ks.on_update("James", gs(1600, False)) is None              # 会議の後の CT
    ks.on_update("James", gs(3000, True))
    assert ks.on_update("James", gs(3010, False)) is not None


def test_same_kill_from_hunt_is_merged():
    s = ks.record_kill("James", (80, 65, 66), 320)
    s2 = ks.record_kill("James", (81, 65, 67), 318, victim="Steve", escaped=True, source="hunt")
    assert s2 is s and s.victim == "Steve" and s.escaped and s.pos == (81, 65, 67)
    s3 = ks.record_kill("James", (120, 65, 60), 3000)
    assert s3 is not s


def test_run_is_replaced_by_escape_once_unless_hunt_escaped():
    sb = NS(tick=330, phase=0, own_position=(82.0, 65.0, 66.0), update=lambda g: None,
            summarize_for_context=lambda *a, **k: "ctx")
    agent = NS(bot_name="James", role="imposter", state_builder=sb, mission_module=NS(personal_message=PM),
               run=lambda *a, **k: NS(type=1, code="NEXT"))
    outcome = {}
    assert ks.install([agent, NS(bot_name="Steve", role="crewmate")], hunt_outcome=lambda n: outcome.get(n)) == ["James"]
    sb.update(gs(300, True))
    sb.update(gs(320, False))
    assert "KILL SITE" in sb.summarize_for_context("move")
    a = agent.run()
    assert ks.ESCAPE_MARK in a.code and "GoalNear(101.0, 65.0, 89.0, 2)" in a.code   # 現場から 25 以上で一番近い
    assert agent.run().code == "NEXT"                                   # 1 回だけ
    # 狩りの JS が逃げ終わっていれば差し替えない
    sb.update(gs(5000, True))
    sb.tick = 5010
    sb.update(gs(5010, False, pos=(118.0, 65.0, 114.0)))
    outcome["James"] = {"result": "killed", "pos": [117, 65, 113], "target": "Noah", "escaped": True}
    assert agent.run().code == "NEXT"
    assert ks.track("James").site.victim == "Noah"


def test_resume_action_waits_for_next_new_code():
    sb = NS(tick=330, phase=0, own_position=(82.0, 65.0, 66.0), update=lambda g: None,
            summarize_for_context=lambda *a, **k: "")
    actions = iter([NS(type=0, code=""), NS(type=1, code="NEXT")])
    agent = NS(bot_name="James", role="imposter", state_builder=sb, mission_module=NS(personal_message=PM),
               run=lambda *a, **k: next(actions))
    ks.install([agent])
    sb.update(gs(300, True))
    sb.update(gs(320, False))
    assert agent.run().code == ""
    assert ks.ESCAPE_MARK in agent.run().code


def test_fake_task_skips_locations_near_the_kill_site():
    offered = []

    class MM:
        personal_message = PM
        _codegen = NS(generate=lambda *a, **k: None)

        def run(self, raw, g, sb, *a, **k):
            offered.append(sb.pending_missions())
            return {"metadata": {"mission": "mission3"}}
    imp = NS(bot_name="James", role="imposter", mission_module=MM())
    ft._patched["lookup"] = True
    ft.install([imp], ft.FakeTaskConfig(avoid_recent=0), mission_mod=NS())
    ks.record_kill("James", (81, 65, 66), 320)
    imp.mission_module.run(None, None, NS(tick=400))
    assert "mission1" not in offered[-1] and "mission2" in offered[-1]
    imp.mission_module.run(None, None, NS(tick=3000))                   # 期間が過ぎた
    assert "mission1" in offered[-1]


def test_self_report_is_not_overridden():
    sb = NS(tick=330, phase=0, own_position=(82.0, 65.0, 66.0), update=lambda g: None,
            summarize_for_context=lambda *a, **k: "")
    agent = NS(bot_name="James", role="imposter", state_builder=sb, mission_module=NS(personal_message=PM),
               _last_mode="REPORT", run=lambda *a, **k: NS(type=1, code="REPORT_JS"))
    ks.install([agent])
    sb.update(gs(300, True))
    sb.update(gs(320, False))
    assert agent.run().code == "REPORT_JS" and ks.track("James").site.escaped


def test_js_confirmed_kill_is_recorded_even_without_ready_drop():
    out = {"seq": -1, "result": "killed", "target": "Michael", "pos": [100.0, 65.0, 90.0],
           "kill_ms": 10_000, "ms": 10_500, "escaped": False, "source": "vlm"}
    s = ks.on_outcome("Olivia", gs(2000, True), out, now_ms=12_000)     # 2 秒前 = 40 tick 前
    assert s is not None and s.tick == 1960 and s.victim == "Michael" and s.source == "vlm"
    assert ks.on_outcome("Olivia", gs(2010, True), out, now_ms=12_500) is None   # 同じ結果は 1 回だけ
    assert ks.in_cooldown("Olivia", 1960 + 3599) and not ks.in_cooldown("Olivia", 1960 + 3600)
    assert ks.on_outcome("Olivia", gs(2000, True), {"result": "missed", "kill_ms": 20_000}) is None


def test_update_wrapper_reads_outcome_and_guards_attack_ready():
    outs = {}

    class SB:
        tick, phase, _attack_ready, own_position = 0, 0, False, (0.0, 65.0, 0.0)

        def update(self, g):
            self.tick, self._attack_ready = g.tick, g.attack_ready

        def summarize_for_context(self):
            return "s"

    sb = SB()
    agent = NS(role="imposter", bot_name="James", state_builder=sb,
               mission_module=NS(personal_message=PM), run=lambda *a, **k: NS(code="x"))
    ks.install([agent], ks.KillSiteConfig(kill_cooldown=600), hunt_outcome=lambda n: outs.get(n))
    sb.update(gs(1000, True))
    assert sb._attack_ready is True
    import time as _t
    outs["James"] = {"result": "killed", "target": "Martin", "pos": [107.0, 65.0, 125.0],
                     "kill_ms": _t.time() * 1000, "escaped": True, "source": "hunt"}
    g = gs(1010, True)                                                  # 1→0 が届かず 1 のまま
    sb.update(g)
    assert sb._attack_ready is False and g.attack_ready is False
    site = ks.active_site("James", 1010)
    assert site is not None and site.victim == "Martin" and site.escaped
    sb.update(gs(1400, True))
    assert sb._attack_ready is False
    sb.update(gs(1700, True))                                           # CT 600 が明けた
    assert sb._attack_ready is True


def test_ready_drop_with_nobody_near_is_not_a_kill():
    far = [NS(name="Steve", distance=12.0), NS(name="Olivia", distance=1.0)]     # Olivia は仲間
    near = [NS(name="Steve", distance=2.0)]
    st = lambda tick, ready, players: NS(tick=tick, attack_ready=ready, phase=0, own_position=(80.0, 65.0, 66.0),
                                         visible_players=players)
    ks.on_update("James", st(1000, True, far), mate="Olivia")
    assert ks.on_update("James", st(1010, False, far), mate="Olivia") is None         # 会議の後の CT など
    ks.on_update("James", st(2000, True, near), mate="Olivia")
    ks.on_update("James", st(2040, True, []), mate="Olivia")                          # 倒れて見えなくなった
    assert ks.on_update("James", st(2050, False, []), mate="Olivia") is not None
