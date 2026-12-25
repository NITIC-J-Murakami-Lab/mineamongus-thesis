"""データパックのタスクの不具合の修正（mineland/aria/datapack_fixes.py）のテスト"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import datapack_fixes as df  # noqa: E402
from mineland.aria import game_timing as gt  # noqa: E402

SPAWN = "# 1 ghost\ntag @s add ghost\n\ntag @a remove waiting_finish1\ntag @a remove waiting_finish2\n\ngamemode spectator @s\n"
START_BAD = ("# 1. 미션 태그 부여 tag @s[tag=crew,distance=..3] add mission3\n"
             "tag @s[tag=crew,distance=..3] add waiting_finish3\n"
             "scoreboard players add @s mission3_end 1800\n")
START_OK = ("# 1. 미션 태그\ntag @s[tag=crew,distance=..3] add mission1\n"
            "tag @s[tag=crew,distance=..3] add waiting_finish1\nscoreboard players add @s mission1_end 1800\n")
TICK = "function mypack:combat_tick\n"


def make(tmp_path):
    f = tmp_path / "functions"
    (f / "corpse").mkdir(parents=True)
    (f / "missions" / "start").mkdir(parents=True)
    (f / "corpse" / "spawn.mcfunction").write_text(SPAWN, encoding="utf-8")
    (f / "missions" / "start" / "3_start.mcfunction").write_text(START_BAD, encoding="utf-8")
    (f / "missions" / "start" / "1_start.mcfunction").write_text(START_OK, encoding="utf-8")
    (f / "tick.mcfunction").write_text(TICK, encoding="utf-8")
    return f


def test_patch_fixes_and_is_repeatable_and_reversible(tmp_path):
    f = make(tmp_path)
    assert df.patch(f) == {"spawn": 2, "start": 1, "tick": 3}
    spawn = (f / "corpse" / "spawn.mcfunction").read_text(encoding="utf-8")
    assert "tag @a remove waiting_finish" not in spawn and "tag @s remove waiting_finish2" in spawn
    assert spawn.rstrip().endswith("scoreboard players set @s doing_mission 0")
    s3 = (f / "missions" / "start" / "3_start.mcfunction").read_text(encoding="utf-8")
    assert [l.rstrip() for l in s3.splitlines()[:2]] == ["# 1. 미션 태그 부여", "tag @s[tag=crew,distance=..3] add mission3"]
    assert (f / "missions" / "start" / "1_start.mcfunction").read_text(encoding="utf-8") == START_OK
    tick = (f / "tick.mcfunction").read_text(encoding="utf-8")
    assert tick.startswith(TICK) and tick.count(df.FIX_BEGIN) == 1
    assert "tag=!waiting_finish20]" in tick and "movement_speed base set 0.1" in tick
    assert "setdisplay sidebar.team.dark_green doing_mission" in tick
    assert all(ln.isascii() for ln in df.task_fix_block().splitlines())
    # 2 回目も同じ（3 番は前に直してあるとして数える）
    assert df.patch(f) == {"spawn": 2, "start": 1, "tick": 3}
    assert (f / "tick.mcfunction").read_text(encoding="utf-8") == tick
    # 公式に戻す
    assert df.patch(f, enable=False) == {"spawn": 0, "start": 0, "tick": 0}
    assert (f / "corpse" / "spawn.mcfunction").read_text(encoding="utf-8") == SPAWN
    assert (f / "missions" / "start" / "3_start.mcfunction").read_text(encoding="utf-8") == START_BAD
    assert (f / "tick.mcfunction").read_text(encoding="utf-8") == TICK


def test_works_together_with_game_timing(tmp_path):
    f = make(tmp_path)
    df.patch(f)
    gt.patch_datapack(f, 600, 3600)                   # タスクの時間を書き換えても、分けた行は残る
    s3 = (f / "missions" / "start" / "3_start.mcfunction").read_text(encoding="utf-8")
    assert "mission3_end 600" in s3 and "\ntag @s[tag=crew,distance=..3] add mission3" in s3
    df.patch(f)
    gt.patch_datapack(f, 600, 3600)
    tick = (f / "tick.mcfunction").read_text(encoding="utf-8")
    assert tick.count(df.FIX_BEGIN) == 1 and tick.count(gt.RELAY_BEGIN) == 1


def test_remaining_merged_counts_unfixed_files(tmp_path):
    f = make(tmp_path)
    assert df.remaining_merged(f / "missions" / "start") == 1
    df.patch(f)
    assert df.remaining_merged(f / "missions" / "start") == 0
