"""クルーのタスクの割り当て（--crew-tasks N / --task-seed S）。

公式は、1 人 3 個のタスクを名前の直書きで固定している（毎試合同じ。1 人のタスクが同じ区域に固まっている人が多い）。
本家の Among Us のように部屋をまたいで動き回るよう、試合ごとに次の割り当てを作り、3 か所を同じ割り当てで書き換える。
  - 1 人 N 個。1 人のタスクは全部違う部屋にし、互いに遠い場所を選ぶ（部屋が足りなければ同じ部屋も許す）
  - 20 か所をなるべく偏りなく使う（同じ場所を何人かで共有するのは公式と同じく許す）

書き換える 3 か所（game_timing と同じく、試合の前にコピー元の amongus_2im を書き換え、初回は <名前>.orig を残す）
  1. missions/give5.mcfunction：直書きの「scoreboard players set <名前> missionN 0」「tag <名前> add mN_get」を作り直す
     （start.mcfunction がクルー全員に呼ぶ。print_assigned が m{N}_get から missionN を 0 にし、Aria はそれを未完了として見る）
  2. tick.mcfunction：タスク勝ちの「3」（mission_done_count=3、matches 3..、matches ..2）を N に合わせる
  3. クルーの personal message の「Your missions are:」と「Mission Location:」
--crew-tasks を付けないときは、give5 を .orig に戻し、tick の数も 3 に戻す（公式どおり）。
"""

from __future__ import annotations

import math
import random
import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

OFFICIAL_TASKS_PER_CREW = 3
GIVE_REL = Path("missions") / "give5.mcfunction"     # functions ディレクトリからの場所

Pos = Tuple[int, int, int]

# 直書きの割り当ての行（コメントの行は触らない）
_GIVE_LINE = re.compile(r"^(?:scoreboard players set [A-Za-z0-9_]+ mission\d+ 0|tag [A-Za-z0-9_]+ add m\d+_get)[ \t\r]*$")
# タスク勝ちの数
_WIN_EQ = re.compile(r"(mission_done_count=)\d+(\})")
_WIN_GE = re.compile(r"(mission_done_count matches )\d+(\.\.)(?![\d])")
_WIN_LT = re.compile(r"(mission_done_count matches \.\.)\d+")


def _room(pos) -> Optional[str]:
    try:
        from mineland.aria.recorder.rooms import room_of
        return room_of(pos)
    except Exception:
        return None


def _hdist(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[2]) - float(b[2]))


# ── 割り当てを決める ────────────────────────────────────────────────

def assign(crews: Sequence[str], n: int, locations: Mapping[int, Pos], seed: Optional[int] = None,
           rooms: Optional[Mapping[int, Optional[str]]] = None) -> Dict[str, List[int]]:
    """クルーごとに n 個の場所の番号を選ぶ。

    1 か所ずつ選ぶ。候補は（1）その人がまだ使っていない部屋で、（2）その中で今までに使われた回数が一番少ない場所。
    その中から、その人のほかのタスクから一番遠いものを選ぶ（上位 3 つから乱数で選び、毎試合少し変える）。"""
    ids = sorted(int(i) for i in locations)
    if n < 1 or not ids:
        return {c: [] for c in crews}
    n = min(int(n), len(ids))
    rng = random.Random(seed)
    room_of = {i: (rooms.get(i) if rooms is not None else _room(locations[i])) or f"#{i}" for i in ids}
    used = {i: 0 for i in ids}
    order = list(crews)
    rng.shuffle(order)                                  # 先に選ぶ人が得をしないよう、順番も乱数で
    out: Dict[str, List[int]] = {}
    for c in order:
        mine: List[int] = []
        for _ in range(n):
            free = [i for i in ids if i not in mine]
            fresh = [i for i in free if room_of[i] not in {room_of[m] for m in mine}]
            cand = fresh or free
            low = min(used[i] for i in cand)
            cand = [i for i in cand if used[i] == low]
            if mine:
                cand.sort(key=lambda i: -min(_hdist(locations[i], locations[m]) for m in mine))
                pick = rng.choice(cand[:3])
            else:
                pick = rng.choice(cand)
            mine.append(pick)
            used[pick] += 1
        out[c] = sorted(mine)
    return {c: out[c] for c in crews}


def describe(assignment: Mapping[str, Sequence[int]], locations: Mapping[int, Pos]) -> List[str]:
    lines = []
    for c, ms in assignment.items():
        parts = [f"{m} ({_room(locations[m]) or '?'})" for m in ms]
        lines.append(f"{c}: " + ", ".join(parts))
    return lines


# ── データパック ─────────────────────────────────────────────────────

def give_block(assignment: Mapping[str, Sequence[int]]) -> List[str]:
    lines = ["# [mineamongus] crew task assignment (--crew-tasks)"]
    for c, ms in assignment.items():
        lines += [f"scoreboard players set {c} mission{m} 0" for m in ms]
    lines.append("")
    for c, ms in assignment.items():
        lines += [f"tag {c} add m{m}_get" for m in ms]
    return lines


def patch_give(give_file: Path, assignment: Optional[Mapping[str, Sequence[int]]]) -> int:
    """give5.mcfunction の直書きの割り当てを作り直す（assignment が None なら公式に戻す）。書いた割り当ての数を返す"""
    give_file = Path(give_file)
    if not give_file.exists():
        return 0
    orig = give_file.with_name(give_file.name + ".orig")
    text = give_file.read_text(encoding="utf-8")
    base = orig.read_text(encoding="utf-8") if orig.exists() else text
    if assignment is None:
        if orig.exists() and text != base:
            give_file.write_text(base, encoding="utf-8")
        return sum(1 for ln in base.splitlines() if _GIVE_LINE.match(ln) and ln.startswith("tag "))
    lines = base.splitlines()
    hit = [k for k, ln in enumerate(lines) if _GIVE_LINE.match(ln)]
    if not hit:
        return 0
    first = hit[0]
    keep = [ln for k, ln in enumerate(lines) if k not in set(hit)]
    new_lines = keep[:first] + give_block(assignment) + keep[first:]
    new = "\n".join(new_lines) + ("\n" if base.endswith("\n") else "")
    if not orig.exists():
        orig.write_text(text, encoding="utf-8")
    if new != text:
        give_file.write_text(new, encoding="utf-8")
    return sum(len(ms) for ms in assignment.values())


def patch_win_count(tick_file: Path, n: int) -> int:
    """tick.mcfunction のタスク勝ちの数を n に合わせる。当たった箇所の数を返す"""
    tick_file = Path(tick_file)
    if not tick_file.exists():
        return 0
    text = tick_file.read_text(encoding="utf-8")
    new, a = _WIN_EQ.subn(lambda m: f"{m.group(1)}{int(n)}{m.group(2)}", text)
    new, b = _WIN_GE.subn(lambda m: f"{m.group(1)}{int(n)}{m.group(2)}", new)
    new, c = _WIN_LT.subn(lambda m: f"{m.group(1)}{int(n) - 1}", new)
    if new != text:
        orig = tick_file.with_name(tick_file.name + ".orig")
        if not orig.exists():
            orig.write_text(text, encoding="utf-8")
        tick_file.write_text(new, encoding="utf-8")
    return a + b + c


def patch_datapack(functions_dir: Path, assignment: Optional[Mapping[str, Sequence[int]]]) -> Dict[str, int]:
    """割り当てを書き込む（None なら公式に戻す）。{"give": 割り当ての数, "win": タスク勝ちの数を合わせた箇所}"""
    functions_dir = Path(functions_dir)
    n = OFFICIAL_TASKS_PER_CREW
    if assignment:
        counts = {len(ms) for ms in assignment.values()}
        if len(counts) != 1:
            raise ValueError(f"クルーごとのタスクの数がそろっていない: {sorted(counts)}")
        n = counts.pop()
    return {"give": patch_give(functions_dir / GIVE_REL, assignment),
            "win": patch_win_count(functions_dir / "tick.mcfunction", n)}


# ── personal message ────────────────────────────────────────────────

_PM_MISSIONS = re.compile(r"^(\s*-\s*Your missions are:).*$", re.M)
_PM_LOCS = re.compile(r"^(\s*-\s*Mission Location:)[ \t]*\n(?:[ \t]+\d+:\s*\([^)]*\)[ \t]*\n?)+", re.M)


def personal_message(text: Optional[str], missions: Optional[Sequence[int]],
                     locations: Mapping[int, Pos]) -> Optional[str]:
    """クルーの personal message の割り当ての欄を作り直す（missions が None なら変えない）"""
    if not text or missions is None:
        return text
    ms = list(missions)
    new = _PM_MISSIONS.sub(lambda m: f"{m.group(1)} " + ", ".join(str(i) for i in ms), text, count=1)
    indent = "  "
    loc_lines = "".join(f"{indent}{i}: ({locations[i][0]}, {locations[i][1]}, {locations[i][2]})\n" for i in ms)
    new = _PM_LOCS.sub(lambda m: f"{m.group(1)}\n{loc_lines}", new, count=1)
    return new


# ── インポスターの偽タスク（--official-fake-list でないとき） ──────────────────
#
# 公式のインポスターの personal message には、偽タスクの場所として 20 か所全部が並ぶ。本家の Among Us では、インポスターにも
# クルーと同じ数の偽タスクが、クルーと同じやり方で配られる（こなしてもバーは進まない。偽装の手がかり）。
# クルーとは別にくじを引く（一緒に引くと、クルーの使っていない場所に偏り、かえって目立つ）。

_PM_ALL_LOCS = re.compile(r"^-\s*All mission locations:[ \t]*\n(?:[ \t]*\d+:.*\n?)+", re.M)


def assign_fake(imposters: Sequence[str], n: int, locations: Mapping[int, Pos],
                seed: Optional[int] = None) -> Dict[str, List[int]]:
    """インポスターごとに n 個の偽タスク（クルーと同じルール：全部違う部屋・互いに遠い場所）"""
    return assign(imposters, n, locations, seed=None if seed is None else seed + 7919)


def fake_personal_message(text: Optional[str], fakes: Optional[Sequence[int]],
                          locations: Mapping[int, Pos]) -> Optional[str]:
    """インポスターの personal message の「All mission locations」（20 か所）を、配られた偽タスクだけにする"""
    if not text or not fakes:
        return text
    ms = list(fakes)
    lines = [f"- Your fake missions are: {', '.join(str(i) for i in ms)} "
             f"(the same number of tasks as each Crewmate has; pretend to do these)",
             "- Your fake mission locations:"]
    lines += [f"  {i}: ({locations[i][0]}, {locations[i][1]}, {locations[i][2]})" for i in ms]
    new, k = _PM_ALL_LOCS.subn("\n".join(lines) + "\n", text, count=1)
    return new if k else text


def describe_fake(fakes: Sequence[int], locations: Mapping[int, Pos]) -> str:
    return ", ".join(f"{m}（{_room(locations[m]) or '?'}）" for m in fakes)
