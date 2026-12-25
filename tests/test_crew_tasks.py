"""クルーのタスクの割り当て（mineland/aria/crew_tasks.py）のテスト"""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import crew_tasks as ct  # noqa: E402
from mineland.aria.fake_task import parse_locations  # noqa: E402

IMP_PM = """[Fake Mission Locations]
- All mission locations:
  1: (81, 65, 65)    2: (101, 65, 89)   3: (107, 65, 125)  4: (118, 65, 114)
  5: (106, 65, 94)   6: (123, 65, 62)   7: (97, 65, 39)    8: (91, 65, 116)
  9: (97, 65, 125)  10: (107, 65, 87)  11: (119, 65, 82)  12: (111, 65, 79)
 13: (102, 65, 35)  14: (98, 65, 61)   15: (86, 65, 56)   16: (81, 65, 55)
 17: (106, 65, 60)  18: (127, 65, 73)  19: (114, 65, 51)  20: (126, 65, 67)
"""   # 公式の James.txt と同じ
LOCS = parse_locations(IMP_PM)
CREWS = ["Steve", "Michael", "Jason", "Ethan", "Noah", "Martin"]

GIVE = """# reset
tag @s remove m1_get
tag @a remove m1_done


scoreboard players set Steve mission1 0
scoreboard players set Steve mission9 0

scoreboard players set Noah mission6 0

tag Steve add m1_get
tag Steve add m9_get

tag Noah add m6_get


# tag human1 add m1_get
# scoreboard players set @s m_left 3
"""

TICK = """execute as @a[scores={mission_done_count=3}] if score @s mission_clear_announced matches 0 run tellraw @s {"text":"x"}
execute as @a[tag=ghost,tag=!admin] if score @s mission_done_count matches 3.. run scoreboard players set @s mission_done_timer 0
# execute as @a[tag=ghost] if score @s mission_done_count matches ..2 run scoreboard players add @s mission_done_timer 1
execute as @a[tag=crew,scores={mission_done_count=3}] run scoreboard players add #crew_done crew_check 1
"""


def test_assignment_spreads_rooms_and_locations():
    a = ct.assign(CREWS, 5, LOCS, seed=1)
    assert list(a) == CREWS and all(len(set(ms)) == 5 for ms in a.values())
    for ms in a.values():
        rooms = [ct._room(LOCS[m]) or f"#{m}" for m in ms]
        assert len(set(rooms)) == 5                                  # 1 人のタスクは全部違う部屋
    use = Counter(m for ms in a.values() for m in ms)
    assert max(use.values()) - min(use.get(i, 0) for i in LOCS) <= 1   # 30 枠を 20 か所に偏りなく
    assert ct.assign(CREWS, 5, LOCS, seed=1) == a and ct.assign(CREWS, 5, LOCS, seed=2) != a


def test_assignment_falls_back_to_same_room_when_rooms_run_out():
    rooms = {i: ("A" if i <= 10 else "B") for i in LOCS}
    a = ct.assign(["X"], 4, LOCS, seed=0, rooms=rooms)
    assert len(set(a["X"])) == 4


def test_patch_give_rewrites_and_restores(tmp_path):
    f = tmp_path / ct.GIVE_REL
    f.parent.mkdir(parents=True)
    f.write_text(GIVE, encoding="utf-8")
    assert ct.patch_give(f, {"Steve": [3, 12], "Noah": [5, 7]}) == 4
    t = f.read_text(encoding="utf-8")
    assert "scoreboard players set Steve mission3 0" in t and "tag Noah add m7_get" in t
    assert "mission9" not in t.replace("# ", "") or "Steve mission9" not in t
    assert "tag @s remove m1_get" in t and "# tag human1 add m1_get" in t       # ほかの行とコメントは残す
    assert t.index("# reset") < t.index("[mineamongus]") < t.index("# tag human1")
    ct.patch_give(f, {"Steve": [4, 13], "Noah": [5, 7]})                        # 2 回目も .orig から作る
    t2 = f.read_text(encoding="utf-8")
    assert "Steve mission3" not in t2 and "Steve mission4 0" in t2 and t2.count("[mineamongus]") == 1
    ct.patch_give(f, None)
    assert f.read_text(encoding="utf-8") == GIVE


def test_patch_win_count_and_back(tmp_path):
    f = tmp_path / "tick.mcfunction"
    f.write_text(TICK, encoding="utf-8")
    assert ct.patch_win_count(f, 5) == 4
    t = f.read_text(encoding="utf-8")
    assert "mission_done_count=5}" in t and "matches 5.." in t and "matches ..4" in t and "=3}" not in t
    ct.patch_win_count(f, 3)
    assert f.read_text(encoding="utf-8") == TICK


def test_patch_datapack_needs_equal_counts(tmp_path):
    (tmp_path / "missions").mkdir()
    (tmp_path / ct.GIVE_REL).write_text(GIVE, encoding="utf-8")
    (tmp_path / "tick.mcfunction").write_text(TICK, encoding="utf-8")
    assert ct.patch_datapack(tmp_path, {"Steve": [1, 2, 3, 4], "Noah": [5, 6, 7, 8]}) == {"give": 8, "win": 4}
    assert ct.patch_datapack(tmp_path, None) == {"give": 3, "win": 4}
    assert (tmp_path / ct.GIVE_REL).read_text(encoding="utf-8") == GIVE
    assert (tmp_path / "tick.mcfunction").read_text(encoding="utf-8") == TICK
    try:
        ct.patch_datapack(tmp_path, {"Steve": [1, 2], "Noah": [5]})
        assert False
    except ValueError:
        pass


def test_personal_message_rewrites_only_the_assignment():
    pm = ("[Assigned Mission]\n- Your missions are: 6, 11, 20\n- Mission Location:\n"
          "  6: (123, 65, 62)\n  11: (119, 65, 82)\n  20: (126, 65, 67)\n\n[Observation Guidelines]\n- x\n")
    new = ct.personal_message(pm, [3, 7, 12], LOCS)
    assert "- Your missions are: 3, 7, 12\n- Mission Location:\n  3: (107, 65, 125)\n  7: (97, 65, 39)\n" \
           "  12: (111, 65, 79)\n\n[Observation Guidelines]" in new
    assert ct.personal_message(pm, None, LOCS) == pm
