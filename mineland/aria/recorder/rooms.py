"""座標 → 部屋名。

公式実装（Lies-We-Can-See, MIT License）の
mineland/aria/state/base.py の BaseStateBuilder._pos_to_room をそのまま移したもの。
部屋の境界を変えるときは、公式側と同じ値になっているかを確かめること。
"""

from __future__ import annotations

from typing import Optional, Sequence

HALLWAY = "Hallway"


def pos_to_room(x: float, z: float) -> str:
    """x, z 座標から部屋名を返す。どの部屋にも入らなければ "Hallway"。"""
    if z <= 42:
        return "Navigation"
    if x <= 88 and 53 <= z <= 64:
        return "Weapons"
    if 89 <= x <= 99 and 53 <= z <= 60:
        return "O2"
    if x >= 113 and z <= 59:
        return "Shields"
    if x >= 120 and 60 <= z <= 70:
        return "Communications"
    if x >= 110 and 70 <= z <= 88:
        return "Storage"
    if 105 <= x <= 110 and 70 <= z <= 78:
        return "Admin"
    if x >= 115 and 88 <= z <= 100:
        return "Electrical"
    if x >= 109 and z >= 106:
        return "Lower Engine"
    if 100 <= x <= 108 and 115 <= z:
        return "Reactor"
    if 100 <= x <= 108 and 106 <= z < 115:
        return "Security"
    if x <= 95 and z >= 106:
        return "Upper Engine"
    if 88 <= x <= 95 and 88 <= z <= 100:
        return "Medbay"
    if 80 <= x <= 102 and 64 <= z <= 90:
        return "Cafeteria"
    return HALLWAY


def room_of(pos: Optional[Sequence[float]]) -> Optional[str]:
    """(x, y, z) → 部屋名。pos が None なら None。"""
    if pos is None:
        return None
    return pos_to_room(pos[0], pos[2])


def distance(a: Sequence[float], b: Sequence[float]) -> float:
    return sum((float(p) - float(q)) ** 2 for p, q in zip(a, b)) ** 0.5
