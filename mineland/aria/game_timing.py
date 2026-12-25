"""タスクの時間とキルの CT（--mission-ticks / --kill-cooldown）。

同じ値が4か所に書かれているので、ここで1つの値から合わせる。
  1. データパック（本当の値）：mineland/sim/server/amongus_2im/datapacks/my_pack/data/mypack/functions/
       missions/start/N_start.mcfunction   scoreboard players add @s missionN_end 1800   （20 ファイル）
       assign.mcfunction                   … set @s atk_cd 3600                          （試合の開始時）
       meeting_cleanup.mcfunction          … set @s atk_cd 3600                          （会議の後）
       imposter_on_hit.mcfunction          … set @s atk_cd 3600                          （キルの後）
     試合のたびに公式の select_to_construction_world が amongus_2im を server/world にまるごとコピーするので、
     コピー元の amongus_2im を書き換える（world を書き換えても次の試合で上書きされる）。毎回、指定の値で書き直す。
     初めて書き換えるファイルは <名前>.orig に元を残す。
     instance_id の違う試合も同じ amongus_2im を使う（シンボリックリンク）ので、同時に違う値で回さないこと。
  2. インポスターへの説明：personal message の「approximately 3600 ticks (about 3 minutes)」
  3. クルーのタスクの指示：MissionModule の codegen への「90 seconds (1800 ticks = 1 minute 30 seconds)」
  4. 記録係：キルの犯人を後から確定する処理の cooldown_ticks（RecorderConfig と finalize）
あわせて combat_tick.mcfunction の「アタック可能（atk_ready）」を 0 にする範囲（公式は 1..1199 と 1200 の直書き）を
CT に合わせる（公式の不具合。CT 3600 だとキルや会議の後 2400 tick の間、空振りしかできないのに atk_ready が 1）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

OFFICIAL_MISSION_TICKS = 1800
OFFICIAL_KILL_COOLDOWN = 3600

FUNCTIONS_REL = Path("mineland/sim/server/amongus_2im/datapacks/my_pack/data/mypack/functions")
_CD_FILES = ("assign.mcfunction", "meeting_cleanup.mcfunction", "imposter_on_hit.mcfunction")
_MISSION_END = re.compile(r"^(scoreboard players add @s mission\d+_end )\d+([ \t\r]*)$", re.M)
# 「atk_cd」を 0 以外にセットする行だけ（..0 の比較や、0 へのリセットは触らない）
_ATK_CD = re.compile(r"(scoreboard players set @s atk_cd )([1-9]\d*)([ \t\r]*)$", re.M)


def _minutes(ticks: int) -> str:
    sec = ticks / 20
    if sec < 60:
        return f"{sec:g} seconds"
    m = sec / 60
    return f"{m:g} minute" + ("" if m == 1 else "s")


def _rewrite(path: Path, pattern: re.Pattern, repl) -> int:
    text = path.read_text(encoding="utf-8")
    new, n = pattern.subn(repl, text)
    if n and new != text:
        orig = path.with_name(path.name + ".orig")
        if not orig.exists():
            orig.write_text(text, encoding="utf-8")
        path.write_text(new, encoding="utf-8")
    return n


# combat_tick.mcfunction の「アタック可能」の表示。公式は CT 1200 のころの数字のまま（1..1199 と 1200）で、
# CT 3600 だとキルや会議の後 2400 tick の間、叩いても何も起きないのに atk_ready が 1 のまま残る
_READY_RANGE = re.compile(r"(atk_cd=1\.\.)(\d+)(\})")
_READY_EXACT = re.compile(r"(?<![.\d])(atk_cd=)(\d{2,})(\})")
OFFICIAL_READY_CD = 1200   # 公式の combat_tick が前提にしている CT


def patch_datapack(functions_dir: Path, mission_ticks: int, kill_cooldown: int,
                   fix_attack_ready: bool = True) -> Dict[str, int]:
    """データパックの数字を書き換える。書き換えた（値が同じでも当たった）行の数を返す。
    fix_attack_ready が False なら、combat_tick の「アタック可能」の数字は公式（1199・1200）に戻す"""
    functions_dir = Path(functions_dir)
    out = {"mission": 0, "kill_cd": 0, "ready": 0}
    ready_cd = int(kill_cooldown) if fix_attack_ready else OFFICIAL_READY_CD
    ct = functions_dir / "combat_tick.mcfunction"
    if ct.exists():
        out["ready"] += _rewrite(ct, _READY_RANGE, lambda m: f"{m.group(1)}{ready_cd - 1}{m.group(3)}")
        out["ready"] += _rewrite(ct, _READY_EXACT, lambda m: f"{m.group(1)}{ready_cd}{m.group(3)}")
    out["relay"] = patch_score_relay(functions_dir / "tick.mcfunction", enable=fix_attack_ready)
    for f in sorted((functions_dir / "missions" / "start").glob("*_start.mcfunction")):
        out["mission"] += _rewrite(f, _MISSION_END, lambda m: f"{m.group(1)}{int(mission_ticks)}{m.group(2)}")
    for name in _CD_FILES:
        f = functions_dir / name
        if f.exists():
            out["kill_cd"] += _rewrite(f, _ATK_CD, lambda m: f"{m.group(1)}{int(kill_cooldown)}{m.group(3)}")
    return out


# サーバーは「どこかの表示欄に出ているスコア」の変化しかクライアントに送らない。右側の表示（sidebar）は 1 つしか
# 出せず、死体の処理（corpse/spawn）が ghost に切り替えると、atk_ready の変化が mineflayer に届かなくなる
# （キルの後も atk_ready が 1 のまま残る）。誰も入っていないチームの色の表示欄（sidebar.team.<色>）に
# atk_ready と ghost を毎 tick 出しておけば、変化はいつも送られ、画面には誰にも見えない。
RELAY_BEGIN = "# [mineamongus] score relay begin"
RELAY_END = "# [mineamongus] score relay end"
RELAY_SLOTS = {"atk_ready": "sidebar.team.dark_purple", "ghost": "sidebar.team.dark_aqua"}
_RELAY_BLOCK = re.compile(r"\n?" + re.escape(RELAY_BEGIN) + r".*?" + re.escape(RELAY_END) + r"\n?", re.S)


def relay_block() -> str:
    lines = [RELAY_BEGIN,
             "# keep atk_ready/ghost in hidden team sidebar slots so score updates always reach clients"]
    lines += [f"scoreboard objectives setdisplay {slot} {obj}" for obj, slot in RELAY_SLOTS.items()]
    return "\n".join(lines + [RELAY_END]) + "\n"


def patch_score_relay(tick_file: Path, enable: bool = True) -> int:
    """tick.mcfunction の最後に relay_block を足す（enable=False なら取り除く）。入っている行の数を返す"""
    tick_file = Path(tick_file)
    if not tick_file.exists():
        return 0
    text = tick_file.read_text(encoding="utf-8")
    base = _RELAY_BLOCK.sub("\n", text).rstrip("\n") + "\n"
    new = base + "\n" + relay_block() if enable else base
    if new != text:
        orig = tick_file.with_name(tick_file.name + ".orig")
        if not orig.exists():
            orig.write_text(text, encoding="utf-8")
        tick_file.write_text(new, encoding="utf-8")
    return len(RELAY_SLOTS) if enable else 0


_PM_CD = re.compile(r"approximately \d+ ticks \(about [^)]*\)")


def personal_message(text: Optional[str], kill_cooldown: int) -> Optional[str]:
    """インポスターの personal message のキルの CT の説明を合わせる"""
    if not text or kill_cooldown == OFFICIAL_KILL_COOLDOWN:
        return text
    return _PM_CD.sub(f"approximately {int(kill_cooldown)} ticks (about {_minutes(kill_cooldown)})", text)


_PLAN_WAIT = re.compile(r"90 seconds \(1800 ticks = 1 minute 30 seconds\)")


def mission_plan(plan_text: str, mission_ticks: int) -> str:
    """MissionModule の codegen への指示の「90 秒」を合わせる"""
    if not isinstance(plan_text, str) or mission_ticks == OFFICIAL_MISSION_TICKS:
        return plan_text
    return _PLAN_WAIT.sub(f"{_minutes(mission_ticks)} ({int(mission_ticks)} ticks)", plan_text)


def install_mission_plan(agents: Sequence[Any], mission_ticks: int) -> List[str]:
    """全員の mission_module の codegen を包む（インポスターは fake_task がこの文ごと差し替える）"""
    done = []
    if mission_ticks == OFFICIAL_MISSION_TICKS:
        return done
    for a in agents:
        cg = getattr(getattr(a, "mission_module", None), "_codegen", None)
        gen = getattr(cg, "generate", None)
        if not callable(gen) or getattr(gen, "_game_timing", False):
            continue

        def generate(short_term_plan, *args, _gen=gen, **kwargs):
            return _gen(mission_plan(short_term_plan, mission_ticks), *args, **kwargs)
        generate._game_timing = True  # type: ignore[attr-defined]
        cg.generate = generate
        done.append(getattr(a, "bot_name", "?"))
    return done


def describe(mission_ticks: int, kill_cooldown: int) -> str:
    return (f"タスク {mission_ticks} tick（{mission_ticks / 20:g} 秒）、"
            f"キルの CT {kill_cooldown} tick（{kill_cooldown / 20:g} 秒）")
