"""インポスターのタスクのふり（mineland/aria/fake_task.py）のテスト。

公式の MissionModule は Docker の外では読み込めないので、選び方・座標の差し込み・codegen への指示の
ところだけを公式と同じ形でまねた偽物を使う。"""

import re
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import fake_task as ft  # noqa: E402

IMPOSTER_PM = """[Fake Mission Locations]
- All mission locations:
  1: (81, 65, 65)    2: (101, 65, 89)   3: (107, 65, 125)  4: (118, 65, 114)
  5: (106, 65, 94)   6: (123, 65, 62)   7: (97, 65, 39)    8: (91, 65, 116)
"""
CREW_PM = """[Assigned Mission]
- Your missions are: 1, 9
- Mission Location:
  1: (81, 65, 65)
  9: (97, 65, 125)
"""


def official_lookup(personal_message, mission_id):
    """公式の _lookup_mission_coords と同じ（行の先頭の番号だけ読む）"""
    if not personal_message or mission_id is None:
        return None
    pattern = rf'^\s+{mission_id}:\s+\((-?\d+),\s*(-?\d+),\s*(-?\d+)\)'
    for line in personal_message.split('\n'):
        m = re.match(pattern, line)
        if m:
            return tuple(int(x) for x in m.groups())
    return None


def make_mod():
    mod = NS()
    mod._lookup_mission_coords = official_lookup

    class MissionModule:
        """公式の MissionModule.run の選び方・座標・codegen の指示だけをまねたもの"""

        def __init__(self, pm, choose):
            self.personal_message, self.choose, self.plans = pm, choose, []
            self._codegen = NS(generate=lambda plan, *a, **k: self.plans.append(plan) or "CODE")

        def run(self, raw_obs, game_state, state_builder, memory, verbose=False, logger=None):
            pending = state_builder.pending_missions()
            key = self.choose(pending)
            if key not in pending and key != "none":
                key = pending[0] if pending else "none"
            objective = "LLM objective"
            mid = int(key.replace("mission", "")) if key.startswith("mission") else None
            coords = mod._lookup_mission_coords(self.personal_message or "", mid)
            if coords:
                objective = f"Proceed to {key} at coordinates ({coords[0]}, {coords[1]}, {coords[2]})"
            plan = (f"Complete {key}. {objective}. Find the mission location and press the button. "
                    f"IMPORTANT: After pressing the button, you MUST remain completely stationary for "
                    f"90 seconds (1800 ticks = 1 minute 30 seconds). Only move if in danger.")
            self._codegen.generate(plan, "")
            return {"code": "CODE", "metadata": {"mission": key}}

    mod.MissionModule = MissionModule
    return mod


class SB:
    """インポスターの state_builder：観測にタスクがないので一覧はいつも空"""
    def pending_missions(self):
        return []

    def done_missions(self):
        return []


@pytest.fixture(autouse=True)
def _reset():
    ft._patched["lookup"] = False
    ft._cfg = ft.FakeTaskConfig()
    yield


def test_parse_locations_reads_every_number_on_a_line():
    locs = ft.parse_locations(IMPOSTER_PM)
    assert len(locs) == 8 and locs[2] == (101, 65, 89) and locs[7] == (97, 65, 39)
    assert ft.parse_locations(CREW_PM) == {1: (81, 65, 65), 9: (97, 65, 125)}
    assert ft.parse_locations("何もない") == {}
    assert official_lookup(IMPOSTER_PM, 2) is None             # 公式は行の途中の番号を読めない
    assert ft.lookup_coords(official_lookup, IMPOSTER_PM, 2) == (101, 65, 89)


def test_official_behaviour_is_broken_for_imposters():
    mod = make_mod()
    mm = mod.MissionModule(IMPOSTER_PM, lambda pending: "mission5")
    res = mm.run(None, None, SB(), None)
    assert res["metadata"]["mission"] == "none" and "90 seconds" in mm.plans[-1]


def test_imposter_picks_from_fake_locations_and_waits_briefly():
    mod = make_mod()
    seen = []
    imp = NS(bot_name="James", role="imposter",
             mission_module=mod.MissionModule(IMPOSTER_PM, lambda p: seen.append(list(p)) or "mission6"))
    crew = NS(bot_name="Steve", role="crewmate", mission_module=mod.MissionModule(CREW_PM, lambda p: "mission1"))
    assert ft.install([imp, crew], ft.FakeTaskConfig(stay_ticks=200), mission_mod=mod) == ["James"]
    sb = SB()
    res = imp.mission_module.run(None, None, sb, None)
    assert res["metadata"]["mission"] == "mission6" and len(seen[0]) == 8
    plan = imp.mission_module.plans[-1]
    assert "(123, 65, 62)" in plan                              # 行の途中の番号の座標も入る
    assert "1800" not in plan and "bot.waitForTicks(200)" in plan and "FAKE" in plan
    assert sb.pending_missions() == []                          # run の後は元に戻る
    assert "pending_missions" not in vars(sb)


def test_recently_used_locations_are_not_offered():
    mod = make_mod()
    picks = iter(["mission1", "mission2", "mission3", "mission4"])
    offered = []
    imp = NS(bot_name="Olivia", role="imposter",
             mission_module=mod.MissionModule(IMPOSTER_PM, lambda p: offered.append(list(p)) or next(picks)))
    ft.install([imp], ft.FakeTaskConfig(avoid_recent=2), mission_mod=mod)
    for _ in range(4):
        imp.mission_module.run(None, None, SB(), None)
    assert "mission1" in offered[0]
    assert "mission1" not in offered[1]
    assert "mission1" not in offered[2] and "mission2" not in offered[2]
    assert "mission1" in offered[3] and "mission2" not in offered[3] and "mission3" not in offered[3]


def test_crewmate_untouched_and_zero_keeps_official_wait():
    mod = make_mod()
    crew = NS(bot_name="Steve", role="crewmate", mission_module=mod.MissionModule(CREW_PM, lambda p: "mission1"))
    imp = NS(bot_name="James", role="imposter", mission_module=mod.MissionModule(IMPOSTER_PM, lambda p: "mission3"))
    crew_run = crew.mission_module.run
    ft.install([crew, imp], ft.FakeTaskConfig(stay_ticks=0), mission_mod=mod)
    assert crew.mission_module.run == crew_run
    imp.mission_module.run(None, None, SB(), None)
    assert "1800 ticks" in imp.mission_module.plans[-1] and "(107, 65, 125)" in imp.mission_module.plans[-1]
    ft.install([imp], mission_mod=mod)                          # 2回呼んでも二重に包まない
    imp.mission_module.run(None, None, SB(), None)
    assert imp.mission_module.plans[-1].count("Proceed to") == 1


def test_fake_plan_replaces_only_the_wait_sentence():
    plan = "Complete mission2. Go. IMPORTANT: After pressing the button, you MUST remain ... 1800 ticks."
    out = ft.fake_plan(plan, 100)
    assert out.startswith("Complete mission2. Go. This is a FAKE task") and "1800" not in out
    assert ft.fake_plan(plan, 0) == plan
    assert ft.fake_plan("no marker", 50).endswith(ft.stay_text(50))


# ── 配られた偽タスク（--official-fake-list でないとき） ──────────────────

FULL_PM = """[Fake Mission Locations]
- You cannot actually complete missions, but you CAN pretend to work on one.
- All mission locations:
  1: (81, 65, 65)    2: (101, 65, 89)   3: (107, 65, 125)  4: (118, 65, 114)
  5: (106, 65, 94)   6: (123, 65, 62)   7: (97, 65, 39)    8: (91, 65, 116)
  9: (97, 65, 125)  10: (107, 65, 87)  11: (119, 65, 82)  12: (111, 65, 79)
 13: (102, 65, 35)  14: (98, 65, 61)   15: (86, 65, 56)   16: (81, 65, 55)
 17: (106, 65, 60)  18: (127, 65, 73)  19: (114, 65, 51)  20: (126, 65, 67)

[Communication Constraints]
- Do NOT reveal or hint at your role.
"""


def test_fake_list_is_dealt_like_crew_tasks():
    from mineland.aria import crew_tasks as ct
    locs = ft.parse_locations(FULL_PM)
    fakes = ct.assign_fake(["James", "Olivia"], 5, locs, seed=3)
    assert ct.assign_fake(["James", "Olivia"], 5, locs, seed=3) == fakes          # 同じ seed なら同じ
    for ms in fakes.values():
        assert len(ms) == 5 and len({ct._room(locs[m]) for m in ms}) == 5      # 全部違う部屋
    pm = ct.fake_personal_message(FULL_PM, fakes["James"], locs)
    assert "All mission locations" not in pm and "[Communication Constraints]" in pm
    assert f"- Your fake missions are: {', '.join(map(str, fakes['James']))}" in pm
    assert ft.parse_locations(pm) == {m: locs[m] for m in fakes["James"]}       # ふりの仕組みはこの N か所だけ読む
    assert all(official_lookup(pm, m) == locs[m] for m in fakes["James"])       # 公式の読み取りでも読める
    assert ct.fake_personal_message(FULL_PM, None, locs) == FULL_PM


def test_cycle_removes_faked_spots_and_starts_over():
    from mineland.aria import crew_tasks as ct
    locs = ft.parse_locations(FULL_PM)
    pm = ct.fake_personal_message(FULL_PM, [2, 7, 13], locs)
    mod = make_mod()
    offered = []
    imp = NS(bot_name="James", role="imposter",
             mission_module=mod.MissionModule(pm, lambda p: offered.append(list(p)) or p[0]))
    ft.install([imp], ft.FakeTaskConfig(cycle=True), mission_mod=mod)
    for _ in range(5):
        imp.mission_module.run(None, None, SB(), None)
    assert offered[0] == ["mission2", "mission7", "mission13"]
    assert offered[1] == ["mission7", "mission13"]
    assert offered[2] == ["mission13"]
    assert offered[3] == ["mission2", "mission7"]             # 全部終えたら最初に戻る（直前の 13 は続けて選ばせない）
    assert offered[4] == ["mission7", "mission13"]
