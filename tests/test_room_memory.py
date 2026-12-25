from types import SimpleNamespace as NS

from mineland.aria import room_memory as rm
from mineland.aria import map_hint

P = {r: (x, 65, z) for r, (x, z) in map_hint.ROOM_POINTS.items()}
HALL = (108, 65, 88)


def walk(mem, steps):
    for tick, where, *phase in steps:
        mem.update(tick, P.get(where, HALL if where == "Hallway" else where), phase[0] if phase else 0)


def test_recent_rooms_newest_first_without_current_room():
    m = rm.RoomMemory()
    walk(m, [(0, "Cafeteria"), (100, "Hallway"), (200, "Storage"), (300, "Hallway"), (400, "Electrical")])
    assert m.cur == "Electrical"
    assert m.recent() == [("Storage", 5), ("Cafeteria", 15)]       # 出てからの秒（400-300, 400-100）
    assert m.text().startswith("[RECENT ROOMS]") and "Storage (left 5 s ago), Cafeteria (left 15 s ago)" in m.text()


def test_same_room_once_with_newest_time_and_max_five():
    m = rm.RoomMemory()
    seq = ["Reactor", "Lower Engine", "Reactor", "Lower Engine", "Storage", "Admin", "Storage", "Cafeteria",
           "Weapons", "O2", "Navigation"]
    walk(m, [(i * 100, r) for i, r in enumerate(seq)])
    names = [r for r, _ in m.recent()]
    assert names == ["O2", "Weapons", "Cafeteria", "Storage", "Admin"]
    assert len(set(names)) == len(names) and "Navigation" not in names


def test_meeting_counts_as_leaving_and_memory_survives():
    m = rm.RoomMemory()
    walk(m, [(0, "Reactor"), (100, "Reactor", 1), (5000, "Reactor", 1), (5100, "Cafeteria")])
    assert m.recent() == [("Reactor", 250)]                       # 会議の始まり（100）に出たことにする
    assert m.cur == "Cafeteria"


def test_nothing_before_leaving_any_room():
    m = rm.RoomMemory()
    walk(m, [(0, "Cafeteria"), (50, "Cafeteria")])
    assert m.text() is None


def test_install_shows_only_for_move_and_planning():
    state = NS(tick=0, own_position=None, phase=0)
    sb = NS()
    sb.update = lambda gs: None
    sb.update._crew_watch = True
    sb.summarize_for_context = lambda purpose, **k: f"ctx:{purpose}"
    sb.summarize_for_context._map_hint = True
    agents = [NS(state_builder=sb, bot_name="Jason")]
    assert rm.install(agents) == ["Jason"] and rm.install(agents) == []
    for t, r in [(0, "Reactor"), (200, "Lower Engine")]:
        sb.update(NS(tick=t, own_position=P[r], phase=0))
    assert sb.summarize_for_context("move").endswith("[RECENT ROOMS] (rooms you have been in, most recent first)\n"
                                                      "  Reactor (left 0 s ago)")
    assert "[RECENT ROOMS]" in sb.summarize_for_context("planning")
    assert sb.summarize_for_context("meeting", recent_chat_k=30) == "ctx:meeting"
    assert sb.update._crew_watch is True and sb.summarize_for_context._map_hint is True
