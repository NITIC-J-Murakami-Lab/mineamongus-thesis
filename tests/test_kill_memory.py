import json
from types import SimpleNamespace as NS

from mineland.aria import kill_memory as km


def kill(tick, victim, place="Weapons", kind="kill"):
    return {"tick": tick, "kind": kind, "place": place, "data": {"victim": victim, "place": place}}


def meeting(tick, no, reporter=None, victim=None):
    return {"tick": tick, "kind": "meeting_start", "data": {"meeting": no, "reporter": reporter, "victim": victim}}


def test_no_kill_no_text():
    assert km.kills_text([meeting(100, 1, "James", "Steve")], 200, "Noah") is None


def test_says_who_where_when_and_whether_reported():
    rows = [kill(1000, "Steve")]
    assert "You killed: Steve, in Weapons, 95 s ago; body not reported yet" in km.kills_text(rows, 2900, "Noah")
    assert "body reported by you (meeting 1)" in km.kills_text(rows + [meeting(3000, 1, "Noah", "Steve")], 3100, "Noah")
    assert "body reported by James (meeting 1)" in km.kills_text(rows + [meeting(3000, 1, "James", "Steve")], 3100, "Noah")
    assert "was not the one reported" in km.kills_text(rows + [meeting(3000, 1)], 3100, "Noah")


def test_older_meeting_does_not_count_and_hallway_is_english():
    t = km.kills_text([meeting(500, 1, "James", "Olivia"), kill(1000, "Steve", "Electrical の外の Hallway")], 1100, "Noah")
    assert "in the Hallway near Electrical" in t and "not reported yet" in t


def agent(name, role):
    def summ(module_name, recent_chat_k=10):
        return f"base:{module_name}"
    summ._human_view = True
    return NS(bot_name=name, role=role, state_builder=NS(tick=2900, summarize_for_context=summ))


def test_only_the_killer_sees_it_and_only_while_exploring(tmp_path):
    noah, jason, crew = agent("Noah", "imposter"), agent("Jason", "imposter"), agent("James", "crewmate")
    assert km.install([noah, jason, crew], tmp_path) == ["Noah", "Jason"]
    assert km.install([noah], tmp_path) == []                                  # 二重には付けない
    f = tmp_path / "system" / "Noah" / "history.jsonl"
    f.parent.mkdir(parents=True)
    see = noah.state_builder.summarize_for_context
    assert see("planning") == "base:planning"                                  # まだ記録がない
    f.write_text(json.dumps(kill(1000, "Steve"), ensure_ascii=False) + "\n" + '{"tick": 1200, "kind": "kill", "da')
    for p in km.PURPOSES:
        assert "You killed: Steve" in see(p)
    assert "You killed: Steve" in see("report", recent_chat_k=5) and "You killed: Steve" in see(module_name="move")
    assert see("meeting", recent_chat_k=30) == "base:meeting" and see("vote") == "base:vote"
    assert see._human_view is True
    assert "KILLS" not in jason.state_builder.summarize_for_context("planning")
    assert "KILLS" not in crew.state_builder.summarize_for_context("planning")


def test_bodies_in_view_are_told_apart():
    from types import SimpleNamespace as NS
    c = lambda x: NS(position=(x, 63.5, 0.0))
    own = lambda n, p: {1: (True, "James"), 8: (False, None)}.get(round(p[0]))
    t = km.bodies_text("Noah", NS(own_position=(0.0, 65.0, 0.0), visible_corpses=[c(1), c(8), c(30)]), own)
    assert "1 block(s) away: James, whom you killed" in t and "8 block(s) away: not one of your kills" in t
    assert t.count("block(s)") == 2                                  # 誰のキルか分からない死体は書かない
    assert km.bodies_text("Noah", NS(own_position=(0.0, 65.0, 0.0), visible_corpses=[]), own) is None
