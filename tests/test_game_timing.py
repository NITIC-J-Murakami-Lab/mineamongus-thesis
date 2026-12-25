"""タスクの時間とキルの CT（mineland/aria/game_timing.py）のテスト"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import game_timing as gt  # noqa: E402

START = """# start mission{n}
tag @s add doing
scoreboard players operation @s mission{n}_end = #now time
scoreboard players add @s mission{n}_end 1800
"""
ASSIGN = """execute as @a[scores={{role=1}}] run scoreboard players set @s atk_cd 3600
# execute as @a[scores={{role=1}}] run scoreboard players set @s sabo_cd 1800
execute as @a[scores={{role=0}}] run scoreboard players set @s atk_cd 0
"""
ON_HIT = "execute if score @s atk_cd matches ..0 run scoreboard players set @s atk_cd 3600\n"


def make_pack(root: Path) -> Path:
    f = root / gt.FUNCTIONS_REL
    (f / "missions" / "start").mkdir(parents=True)
    for n in range(1, 21):
        (f / "missions" / "start" / f"{n}_start.mcfunction").write_text(START.format(n=n), encoding="utf-8")
    (f / "assign.mcfunction").write_text(ASSIGN.format(), encoding="utf-8")
    (f / "meeting_cleanup.mcfunction").write_text("run scoreboard players set @s atk_cd 3600\n", encoding="utf-8")
    (f / "imposter_on_hit.mcfunction").write_text(ON_HIT, encoding="utf-8")
    return f


def test_patch_datapack_rewrites_only_the_timers_and_is_repeatable(tmp_path):
    f = make_pack(tmp_path)
    assert gt.patch_datapack(f, 600, 2400) == {"mission": 20, "kill_cd": 3, "ready": 0, "relay": 0}
    s7 = (f / "missions" / "start" / "7_start.mcfunction").read_text(encoding="utf-8")
    assert "mission7_end 600\n" in s7 and "1800" not in s7
    a = (f / "assign.mcfunction").read_text(encoding="utf-8")
    assert "set @s atk_cd 2400" in a and "sabo_cd 1800" in a and "set @s atk_cd 0" in a   # ほかは触らない
    assert "matches ..0 run scoreboard players set @s atk_cd 2400" in (f / "imposter_on_hit.mcfunction").read_text()
    assert (f / "assign.mcfunction.orig").read_text(encoding="utf-8") == ASSIGN.format()   # 元を残す
    gt.patch_datapack(f, 1800, 3600)                                    # 公式の値に戻せる
    assert (f / "assign.mcfunction").read_text(encoding="utf-8") == ASSIGN.format()
    assert "mission7_end 1800" in (f / "missions" / "start" / "7_start.mcfunction").read_text()
    assert (f / "assign.mcfunction.orig").read_text(encoding="utf-8") == ASSIGN.format()   # .orig は上書きしない


def test_personal_message_and_mission_plan():
    pm = ("- A kill cooldown of approximately 3600 ticks (about 3 minutes) is applied\n"
          "- A cooldown of approximately 3600 ticks (about 3 minutes) is required between eliminations.")
    out = gt.personal_message(pm, 2400)
    assert out.count("approximately 2400 ticks (about 2 minutes)") == 2 and "3600" not in out
    assert gt.personal_message(pm, 3600) == pm and gt.personal_message(None, 10) is None
    assert "about 1.5 minutes" in gt.personal_message(pm, 1800)
    plan = "IMPORTANT: ... stationary for 90 seconds (1800 ticks = 1 minute 30 seconds). During this"
    assert gt.mission_plan(plan, 600) == "IMPORTANT: ... stationary for 30 seconds (600 ticks). During this"
    assert gt.mission_plan(plan, 1800) == plan


def test_install_mission_plan_wraps_once():
    plans = []
    agent = NS(bot_name="Steve", mission_module=NS(_codegen=NS(generate=lambda p, *a, **k: plans.append(p))))
    assert gt.install_mission_plan([agent], 1800) == []
    assert gt.install_mission_plan([agent, NS(bot_name="X")], 600) == ["Steve"]
    gt.install_mission_plan([agent], 600)
    agent.mission_module._codegen.generate("for 90 seconds (1800 ticks = 1 minute 30 seconds).", "ctx")
    assert plans == ["for 30 seconds (600 ticks)."]


COMBAT = """execute as @a[scores={role=1,atk_cd=1..}] run scoreboard players remove @s atk_cd 1
execute as @a[scores={role=1,atk_cd=1..1199}] run scoreboard players set @s atk_ready 0
execute as @a[scores={role=1,atk_cd=1200}] run scoreboard objectives setdisplay sidebar atk_ready
execute as @a[scores={role=1,atk_cd=1}] unless score meeting meeting_phase matches 1 run tellraw @s {"text":"Attack READY!"}
execute as @a[scores={role=1,atk_cd=..0}] run attribute @s minecraft:generic.attack_damage base set 20
"""


def test_combat_tick_attack_ready_follows_the_cooldown(tmp_path):
    f = make_pack(tmp_path)
    (f / "combat_tick.mcfunction").write_text(COMBAT, encoding="utf-8")
    hits = gt.patch_datapack(f, 1800, 3600)
    assert hits["ready"] == 2
    c = (f / "combat_tick.mcfunction").read_text(encoding="utf-8")
    assert "atk_cd=1..3599}" in c and "atk_cd=3600}" in c
    assert "atk_cd=1..}" in c and "atk_cd=1}]" in c and "atk_cd=..0}" in c       # ほかは触らない
    gt.patch_datapack(f, 1800, 2400)
    assert "atk_cd=1..2399}" in (f / "combat_tick.mcfunction").read_text(encoding="utf-8")
    gt.patch_datapack(f, 1800, 3600, fix_attack_ready=False)              # 公式の数字に戻す
    assert (f / "combat_tick.mcfunction").read_text(encoding="utf-8") == COMBAT


def test_score_relay_is_added_once_and_removable(tmp_path):
    f = make_pack(tmp_path)
    tick = f / "tick.mcfunction"
    tick.write_text("function mypack:crew_rules\nfunction mypack:combat_tick\n", encoding="utf-8")
    assert gt.patch_datapack(f, 1800, 3600)["relay"] == 2
    gt.patch_datapack(f, 1800, 3600)
    t = tick.read_text(encoding="utf-8")
    assert t.count(gt.RELAY_BEGIN) == 1
    assert "scoreboard objectives setdisplay sidebar.team.dark_purple atk_ready" in t
    assert "scoreboard objectives setdisplay sidebar.team.dark_aqua ghost" in t
    assert t.isascii()                                                    # mcfunction には ASCII だけ書く
    gt.patch_datapack(f, 1800, 3600, fix_attack_ready=False)
    assert tick.read_text(encoding="utf-8") == "function mypack:crew_rules\nfunction mypack:combat_tick\n"
