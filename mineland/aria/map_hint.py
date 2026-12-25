"""探索中にマップの説明を見せる（--condition parity / full で入る。--no-map-hint で外す。②）。

公式の探索（MoveModule → codegen）は、部屋の名前しか知らない。部屋のつながりも部屋の座標も知らないので、codegen の LLM は
「今いる所」と「自分のタスクの場所」しか座標を知らず、近くを行ったり来たりしやすい（game9：せいぜい 2 部屋）。
人間はマップが見える（本家の Among Us にもマップのボタンがある）し、会議サーバーは全員に map.txt を渡しているので、
探索中にも同じことを教える。どこへ行くべきかの助言（最近行っていない部屋など）は入れない（それは ③）。

  - 部屋ごとに 1 か所、歩ける点：過去の試合（game1〜9）の track.jsonl で実際に立った位置のうち、その部屋の真ん中あたり
    （訪れた回数で重みをつけたメドイド）。部屋の境界の真ん中だと壁の中に落ちることがある
  - 部屋のつながり：brain/core.py の MAP_MD（会議の map.txt）と同じ中身の英語版
  - 今いる部屋

見せるのは状況の説明（summarize_for_context）の "move"（探索の行き先。codegen にもそのまま渡る）と "planning"（次に何をするか）。
"""

from __future__ import annotations

from typing import Any, List, Optional, Sequence

from mineland.aria.recorder.rooms import room_of

PURPOSES = ("move", "planning")

# (x, z)。y はどこも 65
ROOM_POINTS = {
    "Cafeteria": (88, 74),
    "Weapons": (86, 58),
    "O2": (93, 56),
    "Navigation": (101, 38),
    "Shields": (114, 52),
    "Communications": (125, 67),
    "Storage": (118, 82),
    "Admin": (107, 74),
    "Electrical": (120, 93),
    "Lower Engine": (118, 114),
    "Reactor": (107, 124),
    "Security": (104, 114),
    "Upper Engine": (92, 116),
    "Medbay": (90, 94),
}

CONNECTIONS = [
    "Cafeteria <-> Upper Engine through a Hallway; Medbay opens off that Hallway",
    "Cafeteria <-> Weapons, directly connected",
    "Cafeteria <-> Storage through a Hallway; Admin opens off that Hallway",
    "Weapons <-> Shields through a Hallway; O2 and Navigation open off that Hallway",
    "Storage <-> Shields through a Hallway; Communications opens off that Hallway",
    "Storage <-> Lower Engine through a Hallway; Electrical opens off that Hallway",
    "Upper Engine <-> Lower Engine through a Hallway; Reactor and Security open off that Hallway",
]
DEAD_ENDS = ["Medbay", "Admin", "O2", "Navigation", "Communications", "Electrical", "Reactor", "Security"]


def map_text(own_pos: Optional[Sequence[float]] = None) -> str:
    rooms = "; ".join(f"{r} ({x}, 65, {z})" for r, (x, z) in ROOM_POINTS.items())
    lines = [
        "[MAP] (the map layout, known to every player)",
        f"Rooms, each with one walkable point inside: {rooms}.",
        "Connections (rooms are linked by Hallways; there are no vents):",
    ]
    lines += [f"  - {c}" for c in CONNECTIONS]
    lines.append(f"Dead-end rooms (entered from a Hallway, no way through): {', '.join(DEAD_ENDS)}.")
    here = room_of(own_pos) if own_pos else None
    if here:
        lines.append(f"You are in: {here}.")
    return "\n".join(lines)


_MARKS = ("_human_view", "_kill_site", "_crew_watch", "_mission_progress")


def _purpose(a, k) -> Optional[str]:
    if a:
        return a[0]
    return k.get("purpose") or k.get("context_type") or k.get("mode")


def _wrap_summary(sb: Any) -> bool:
    orig = getattr(sb, "summarize_for_context", None)
    if not callable(orig) or getattr(orig, "_map_hint", False):
        return False

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        try:
            if _purpose(a, k) in PURPOSES and isinstance(text, str):
                return f"{text}\n{map_text(getattr(sb, 'own_position', None))}"
        except Exception:
            pass
        return text

    summarize_for_context._map_hint = True  # type: ignore[attr-defined]
    for mark in _MARKS:
        if getattr(orig, mark, False):
            setattr(summarize_for_context, mark, True)
    sb.summarize_for_context = summarize_for_context
    return True


def install(agents: Sequence[Any]) -> List[str]:
    """全員（クルーもインポスターも）に取り付ける"""
    done = []
    for a in agents:
        sb = getattr(a, "state_builder", None)
        if sb is not None and _wrap_summary(sb):
            done.append(getattr(a, "bot_name", "?"))
    return done
