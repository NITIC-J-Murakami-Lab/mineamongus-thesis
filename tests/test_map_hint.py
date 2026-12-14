from types import SimpleNamespace as NS

from mineland.aria import map_hint
from mineland.aria.recorder.rooms import room_of


def test_every_room_point_is_inside_its_room():
    assert len(map_hint.ROOM_POINTS) == 14
    for room, (x, z) in map_hint.ROOM_POINTS.items():
        assert room_of((x, 65, z)) == room


def test_connections_cover_every_room():
    text = " ".join(map_hint.CONNECTIONS)
    for room in map_hint.ROOM_POINTS:
        assert room in text
    assert set(map_hint.DEAD_ENDS) <= set(map_hint.ROOM_POINTS)


def test_map_text_says_where_you_are():
    t = map_hint.map_text((118.5, 65, 82.5))
    assert t.startswith("[MAP]") and "You are in: Storage." in t
    assert "Medbay (90, 65, 94)" in t
    assert "You are in" not in map_hint.map_text(None)


def _sb(pos):
    sb = NS(own_position=pos)
    sb.summarize_for_context = lambda purpose, **k: f"ctx:{purpose}"
    sb.summarize_for_context._crew_watch = True
    return sb


def test_install_adds_map_only_to_move_and_planning():
    sb = _sb((88, 65, 74))
    agents = [NS(state_builder=sb, bot_name="Ethan", role="imposter"), NS(state_builder=None, bot_name="X")]
    assert map_hint.install(agents) == ["Ethan"]
    assert map_hint.install(agents) == []                     # 2 回目は付けない
    assert "[MAP]" in sb.summarize_for_context("move") and "You are in: Cafeteria." in sb.summarize_for_context("move")
    assert "[MAP]" in sb.summarize_for_context("planning")
    assert sb.summarize_for_context("meeting", recent_chat_k=30) == "ctx:meeting"
    assert sb.summarize_for_context("mission") == "ctx:mission"
    assert sb.summarize_for_context._crew_watch is True      # ほかの印を引き継ぐ
