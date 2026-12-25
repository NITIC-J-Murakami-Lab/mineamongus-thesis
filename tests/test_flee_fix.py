from types import SimpleNamespace as NS

from mineland.aria import flee_fix as ff


def corpse(x, z=0.0):
    return NS(position=(x, 63.5, z), distance=None)


class Adapter:
    def has_nearby_corpse(self, st):
        return any(ff._hdist(c.position, st.own_position) < 10 for c in st.visible_corpses)


class Agent:
    """公式の run の、死体の割り込みの部分と同じ順番"""

    def __init__(self, role="imposter", self_report=False):
        self.bot_name, self.role, self.self_report = "Noah", role, self_report
        self.env_adapter, self._last_mode, self.asked = Adapter(), "KILL", 0

    def run(self, st):
        if self._last_mode != "REPORT" and self.env_adapter.has_nearby_corpse(st):
            if self.role == "imposter" and self._last_mode == "KILL" and not self.self_report:
                self._last_mode = "EXPLORE"
                return "flee"
            self._last_mode = "REPORT"
            self.asked += 1
            return "report?"
        if self._last_mode == "REPORT":
            self._last_mode = "EXPLORE"
        return "go on"


def st(tick, x, *corpses):
    return NS(tick=tick, own_position=(x, 65.0, 0.0), visible_corpses=list(corpses))


def test_official_asks_right_after_fleeing():
    a = Agent()
    assert [a.run(st(0, 0, corpse(1))), a.run(st(4, 1, corpse(1)))] == ["flee", "report?"]


def test_flee_is_not_cancelled_until_left_then_asked_again():
    a = Agent()
    assert ff.install([a]) == ["Noah"] and ff.install([a]) == []
    s = st(4, 2, corpse(1.4))
    assert a.run(st(0, 0, corpse(1))) == "flee"
    assert a.run(s) == "go on" and len(s.visible_corpses) == 1        # 観測そのものは変えない
    assert a.run(st(60, 12, corpse(1))) == "go on"                     # 10〜15 ブロックではまだ離れていない
    assert a.run(st(70, 9, corpse(1))) == "go on"
    assert a.run(st(100, 20)) == "go on"                               # 離れた
    assert a.run(st(300, 5, corpse(1))) == "report?"                   # 戻ってきたら LLM が決める


def test_staying_near_is_asked_after_the_time_limit():
    a = Agent()
    ff.install([a])
    a.run(st(0, 0, corpse(1)))
    assert a.run(st(ff.HOLD_TICKS - 1, 3, corpse(1))) == "go on"
    assert a.run(st(ff.HOLD_TICKS, 3, corpse(1))) == "report?"


def test_another_corpse_is_asked_at_once():
    a = Agent()
    ff.install([a])
    a.run(st(0, 0, corpse(1)))
    assert a.run(st(40, 3, corpse(1), corpse(8))) == "report?"


def test_first_self_report_and_crew_are_unchanged():
    a, crew = Agent(self_report=True), Agent(role="crewmate")
    assert ff.install([a, crew]) == ["Noah"]
    assert a.run(st(0, 0, corpse(1))) == "report?"
    assert crew.run(st(0, 0, corpse(1))) == "report?"


def owner(name, pos):
    return {1: (True, "James"), 8: (False, None)}.get(round(pos[0]))


def test_teammates_kill_is_not_taken_for_own():
    a = Agent()
    ff.install([a], owner)
    assert a.run(st(0, 0, corpse(8))) == "report?" and a.asked == 1       # 相方のキルの死体：逃げずに考える


def test_own_or_unknown_body_still_flees():
    for cs in ([corpse(1)], [corpse(1), corpse(8)], [corpse(5)], [corpse(5), corpse(8)]):
        a = Agent()
        ff.install([a], owner)
        assert a.run(st(0, 0, *cs)) == "flee"


def test_far_body_of_mine_does_not_matter():
    a = Agent()
    ff.install([a], owner)
    assert a.run(st(0, 13, corpse(1), corpse(8))) == "report?"
