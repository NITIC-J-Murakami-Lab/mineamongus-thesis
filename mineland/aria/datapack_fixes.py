"""データパックのタスクの不具合を直す（既定で入る。--official-task-bugs で公式のまま）。

game_timing と同じく、試合の前にコピー元の amongus_2im のデータパックを書き換える（初回は <名前>.orig を残す）。

1. 死体の処理（corpse/spawn.mcfunction）が、全員のタスクを止めていた
   `tag @a remove waiting_finishN` が死んだ本人（@s）ではなく全員（@a）に書かれていて、キルの瞬間にタスク中だった人は
   二度と完了しない（完了の判定は waiting_finishN を持つ人しか見ない）。しかも doing_mission は 1 のまま残るので、
   Aria は「まだタスク中」と思ってその場で待ち続ける（試合の記録で、会議まで 4000 tick 以上固まっていた）。
   → @s にし、死んだ本人の doing_mission も 0 にする（ゴーストは死んだときのタスクをやり直せる）
2. 3 番・4 番の開始の処理（missions/start/3_start・4_start）の 1 行目が、コメントの行に続けて書かれていて
   （改行が抜けている）、`tag @s[...] add mission3`（4）がコメントになっていた
   → 2 行に分ける（ほかの番号も同じ形なら同じく分ける）
3. 保険：tick.mcfunction の最後に、「どの waiting_finishN も持っていないのに doing_mission が 1」の人の
   doing_mission を 0 に戻し、移動速度を既定（0.1）に戻す行を足す。会議・サボタージュなど、どの経路でタスクが
   止まっても、次の判断でやり直せる。あわせて doing_mission を誰も見えないチームの表示欄に出して、変化が
   mineflayer に届くようにする（game_timing の score relay と同じ理由）
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict

MISSIONS = 20
WALK_SPEED = 0.1          # バニラのプレイヤーの移動速度
DOING_SLOT = "sidebar.team.dark_green"
FIX_BEGIN = "# [mineamongus] task fix begin"
FIX_END = "# [mineamongus] task fix end"
SPAWN_MARK = "# [mineamongus] the dead player's own task stops (was: every player's task)"

_SPAWN_ALL = re.compile(r"^tag @a remove (waiting_finish\d+)([ \t\r]*)$", re.M)
_SPAWN_SELF = re.compile(r"^tag @s remove (waiting_finish\d+)([ \t\r]*)$", re.M)
# コメントの行の後ろに、改行なしでコマンドが続いている（"# ... tag @s[tag=crew,distance=..3] add missionN"）
_MERGED = re.compile(r"^(#[^\n]*?[ \t]*)(tag @s\[tag=crew,distance=\.\.3\] add mission\d+)", re.M)
_BLOCK = re.compile(r"\n?" + re.escape(FIX_BEGIN) + r".*?" + re.escape(FIX_END) + r"\n?", re.S)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="surrogateescape")


def _write(path: Path, old: str, new: str) -> None:
    if new == old:
        return
    orig = path.with_name(path.name + ".orig")
    if not orig.exists():
        orig.write_text(old, encoding="utf-8", errors="surrogateescape")
    path.write_text(new, encoding="utf-8", errors="surrogateescape")


def _base(path: Path) -> str:
    """書き換える前の中身（.orig があればそれ）。毎回ここから作り直すので、何度呼んでも同じ結果になる"""
    orig = path.with_name(path.name + ".orig")
    return _read(orig) if orig.exists() else _read(path)


def fix_spawn(path: Path, enable: bool = True) -> int:
    """corpse/spawn.mcfunction。直した行の数を返す（公式に戻したら 0）"""
    path = Path(path)
    if not path.exists():
        return 0
    cur = _read(path)
    base = _base(path)
    if not enable:
        _write(path, cur, base)
        return 0
    new, n = _SPAWN_ALL.subn(lambda m: f"tag @s remove {m.group(1)}{m.group(2)}", base)
    if n:
        new = new.rstrip("\n") + f"\n\n{SPAWN_MARK}\nscoreboard players set @s doing_mission 0\n"
    _write(path, cur, new)
    return n


def fix_starts(start_dir: Path, enable: bool = True) -> int:
    """missions/start/N_start.mcfunction の、コメントにくっついたコマンドを分ける。直したファイルの数を返す"""
    count = 0
    for f in sorted(Path(start_dir).glob("*_start.mcfunction")):
        cur = _read(f)
        orig = f.with_name(f.name + ".orig")
        if not enable:
            # 公式に戻す：分けた行だけをくっつけ直す（タスクの時間は game_timing が別に書き換えているので、ファイルごとは戻さない）
            new = re.sub(r"^(#[^\n]*?)\n(tag @s\[tag=crew,distance=\.\.3\] add mission\d+)", r"\1\2", cur, flags=re.M) \
                if orig.exists() and _MERGED.search(_read(orig)) else cur
            _write(f, cur, new)
            continue
        new, n = _MERGED.subn(lambda m: f"{m.group(1)}\n{m.group(2)}", cur)
        if n:
            _write(f, cur, new)
            count += 1
        elif orig.exists() and _MERGED.search(_read(orig)):
            count += 1                           # 前の試合で直してある
    return count


def remaining_merged(start_dir: Path) -> int:
    """コメントにくっついたままのコマンドが残っているファイルの数（0 なら 3・4 番は直っている）"""
    return sum(1 for f in Path(start_dir).glob("*_start.mcfunction") if _MERGED.search(_read(f)))


def task_fix_block() -> str:
    not_waiting = ",".join(f"tag=!waiting_finish{i}" for i in range(1, MISSIONS + 1))
    sel = f"@a[scores={{doing_mission=1}},{not_waiting}]"
    return "\n".join([
        FIX_BEGIN,
        "# a task that stopped without finishing (kill, meeting, sabotage...) clears doing_mission and restores walking",
        f"execute as {sel} run attribute @s minecraft:generic.movement_speed base set {WALK_SPEED}",
        f"execute as {sel} run scoreboard players set @s doing_mission 0",
        f"scoreboard objectives setdisplay {DOING_SLOT} doing_mission",
        FIX_END,
    ]) + "\n"


def fix_tick(tick_file: Path, enable: bool = True) -> int:
    """tick.mcfunction の最後に保険の行を足す（enable=False なら取り除く）。足した行の数を返す"""
    tick_file = Path(tick_file)
    if not tick_file.exists():
        return 0
    cur = _read(tick_file)
    base = _BLOCK.sub("\n", cur).rstrip("\n") + "\n"
    new = base + "\n" + task_fix_block() if enable else base
    _write(tick_file, cur, new)
    return 3 if enable else 0


def patch(functions_dir: Path, enable: bool = True) -> Dict[str, int]:
    """{"spawn": 直した行, "start": 直したファイル, "tick": 足した行}"""
    d = Path(functions_dir)
    return {"spawn": fix_spawn(d / "corpse" / "spawn.mcfunction", enable),
            "start": fix_starts(d / "missions" / "start", enable),
            "tick": fix_tick(d / "tick.mcfunction", enable)}
