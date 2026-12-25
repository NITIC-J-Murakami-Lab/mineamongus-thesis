"""キルの目撃（recorder の _kill_sight と kill_witness.py）のテスト。LLM も Docker も使わない"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mineland.aria import kill_memory as km, kill_witness as kw  # noqa: E402
from mineland.aria.async_steps import AsyncStepper  # noqa: E402
from mineland.aria.recorder import RecorderConfig, RecordingEnv, RunHistory  # noqa: E402

ROLES = {"Noah": "crewmate", "James": "crewmate", "Ethan": "crewmate", "Jason": "imposter", "Olivia": "imposter"}
V, K, FAR = (107.0, 65.0, 75.0), (107.0, 65.0, 77.0), (107.0, 65.0, 120.0)
W = (107.0, 65.0, 70.0)


def pl(name, pos, sight=True):
    return NS(name=name, position=pos, distance=None, in_sight=sight)


def st(tick, pos, sees=(), ghost=False, corpses=(), phase=0):
    return NS(tick=tick, phase=phase, is_ghost=ghost, own_position=pos, doing_mission=False, visible_players=list(sees),
              visible_corpses=[NS(position=c, distance=None) for c in corpses], events=[], mission_status={})


def play(tmp_path, frames, on=True, target=("Jason",)):
    h = RunHistory(tmp_path / "run", ROLES)
    names = list(frames[0])
    agents = [NS(_last_mode="KILL" if n in target else None, planner=NS(_history=[]), memory=None,
                 kill_module=NS(_current_target="Noah" if n in target else None)) for n in names]
    it = iter(frames)
    env = NS(step=lambda *_: (list(next(it).values()), None))
    e = RecordingEnv(env, h, names=names, agents=agents, adapter_factory=lambda n: NS(parse_obs=lambda o: o),
                     config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9, kill_witness=on))
    got = []
    e.add_sight_listener(lambda n, ev: got.append((n, ev)))
    for _ in frames:
        e.step([])
    e.close()
    return h, got


def texts(h, name, kind=None):
    return [r["text"] for r in h.read_jsonl(h.system_dir(name) / "history.jsonl") if kind in (None, r["kind"])]


def frame(t, dead=False, james=(), jason=(), ethan=(), **kw_):
    body = [(V[0], 63.5, V[2])] if dead else []
    return {"Noah": st(t, V, ghost=dead), "James": st(t, W, james, corpses=body), "Ethan": st(t, FAR, ethan),
            "Jason": st(t, K, jason, corpses=body)}


BOTH = [pl("Noah", V), pl("Jason", K)]


def test_witness_and_killer_are_written(tmp_path):
    """James は両方を見ていた。Jason からは 1 秒前まで James が見えていた。Ethan は遠くて何も見ていない"""
    fs = [frame(t, james=BOTH, jason=[pl("Noah", V), pl("James", W)] if t <= 180 else [pl("Noah", V)]) for t in (170, 180, 190, 196)]
    fs += [frame(t, True, james=[pl("Jason", K), pl("Noah", V)] if t == 200 else [pl("Jason", K)]) for t in (200, 205, 210, 240)]
    h, got = play(tmp_path, fs)
    assert [(n, e["killers"], e["victim"], e["tick"]) for n, e in got] == [("James", ["Jason"], "Noah", 200)]
    (row,) = texts(h, "James", "kill_witness")
    assert "Jason が Noah をキルするところを見た" in row and "約 5 ブロック先" in row
    assert not texts(h, "James", "corpse") and not any("Noah" in x for x in texts(h, "James", "lost"))   # 同じことを重ねて書かない
    (kill,) = texts(h, "Jason", "kill")
    assert "約 1 秒前まで James が近くに見えていた。James に見られたかもしれない" in kill and "誰もいなかった" not in kill
    assert not texts(h, "Ethan", "kill_witness")
    (truth,) = [r for r in h.read_jsonl(h.system_dir() / "truth.jsonl") if r["kind"] == "kill_sight"]
    assert [x["name"] for x in truth["data"]["seen_by"]] == ["James"]
    assert "キルの目撃" in (h.agent_dir("James") / "history.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("sees", [[pl("Noah", V)], [pl("Jason", K)], [pl("Noah", V), pl("Jason", K, sight=False)]])
def test_seeing_only_one_of_them_is_not_witnessing(tmp_path, sees):
    h, got = play(tmp_path, [frame(190, james=sees), frame(196, james=sees), frame(200, True), frame(205, True)])
    assert got == [] and not texts(h, "James", "kill_witness")


def test_killer_does_not_learn_about_a_hidden_witness(tmp_path):
    h, got = play(tmp_path, [frame(190, james=BOTH), frame(196, james=BOTH), frame(200, True), frame(205, True)])
    assert len(got) == 1 and "周りに誰もいなかった" in texts(h, "Jason", "kill")[0]


def test_someone_seen_right_after_the_kill(tmp_path):
    fs = [frame(196), frame(200, True)] + [frame(t, True, jason=[pl("James", W)]) for t in (205, 240, 245)] + \
         [frame(400, True, jason=[pl("Ethan", V)])]
    h, _ = play(tmp_path, fs)
    (row,) = texts(h, "Jason", "kill_near")                      # 1 人 1 回。5 秒より後は書かない
    assert "James が見えた" in row and "見られたかもしれない" in row
    t = km.kills_text(km.read_rows(h.system_dir("Jason") / "history.jsonl"), 500, "Jason")
    assert "James came into your view about 1 s after it" in t and "Ethan" not in t


def test_both_imposters_attacking(tmp_path):
    o = (108.0, 65.0, 76.5)
    fs = []
    for t, dead in ((190, False), (196, False), (200, True), (205, True)):
        f = frame(t, dead, james=BOTH + [pl("Olivia", o)])
        f["Olivia"] = st(t, o)
        fs.append(f)
    h, got = play(tmp_path, fs, target=("Jason", "Olivia"))
    assert sorted(got[0][1]["killers"]) == ["Jason", "Olivia"]
    assert "どちらがとどめを刺したかは分からない" in texts(h, "James", "kill_witness")[0]


def test_switched_off_leaves_history_as_before_but_keeps_truth(tmp_path):
    fs = [frame(190, james=BOTH, jason=[pl("James", W)]), frame(196, james=BOTH), frame(200, True), frame(205, True), frame(210, True)]
    h, got = play(tmp_path, fs, on=False)
    assert got == [] and not texts(h, "James", "kill_witness") and "見られた" not in texts(h, "Jason", "kill")[0]
    assert [r for r in h.read_jsonl(h.system_dir() / "truth.jsonl") if r["kind"] == "kill_sight"]


# ── 通報するかの判断 ──────────────────────────────────────────
class Act:
    RESUME, NEW = 0, 1

    def __init__(self, type, code):
        self.type, self.code = type, code


class Adapter:
    parse_obs = staticmethod(lambda o: o)

    def has_nearby_corpse(self, s):
        return bool(s.visible_corpses)

    @staticmethod
    def build_report_js():
        from mineland.aria import report_fix
        return f"REPORT {report_fix._local.known}"

    @staticmethod
    def build_interrupt_js():
        return "STOP"


class Crew:
    def __init__(self, answer, role="crewmate"):
        self.role, self.bot_name, self._last_mode, self.asked, self.official = role, "James", "MISSION", [], 0
        self.env_adapter, self.entries = Adapter(), []
        self.memory = NS(add_module_entry=lambda m, e: self.entries.append(e), get_context=lambda m: "")

        def invoke(msgs):
            self.asked.append(msgs)
            if isinstance(answer, Exception):
                raise answer
            return {"should_report": answer, "reasoning": "r"}
        self.report_module = NS(_chain=NS(invoke=invoke))
        self.state_builder = NS(tick=0, update=lambda s: None, summarize_for_context=lambda m, **k: f"ctx:{m}")

    def run(self, obs, code_info=None, done=None, task_info=None, verbose=False):
        if self._last_mode != "REPORT" and self.env_adapter.has_nearby_corpse(obs):
            self.official += 1
            return "official report?"
        self._last_mode = "MISSION"
        return "go on"


EV = {"tick": 200, "killers": ["Jason"], "victim": "Noah", "pos": V, "dist": 5.0}


def test_stops_then_asks_once_and_reports(tmp_path):
    pytest.importorskip("langchain_core")
    a = Crew(True)
    hub = kw.install([a, Crew(True, role="imposter")], tmp_path, Act)
    assert list(hub.by_name) == ["James"]
    hub.on_sight("James", EV)
    assert hub.urgent("James")
    assert a.run(st(195, W)) == "go on" and hub.urgent("James")           # 見る前の観測では動かない
    r1 = a.run(st(205, W, [pl("Jason", K)]))
    assert r1.code == "STOP" and not a.asked
    r2 = a.run(st(210, W, [pl("Jason", K)]))
    assert r2.code == "REPORT (107.0, 63.5, 75.0)" and a._last_mode == "REPORT" and not hub.urgent("James")
    text = a.asked[0][1].content[0]["text"]
    assert "You just saw Jason kill Noah" in text and "Jason is still in sight, about 7 blocks" in text and "ctx:report" in text
    assert a.entries[0]["witnessed"]["killers"] == ["Jason"] and len(a.asked) == 1
    assert a.run(st(215, W)) == "go on"


def test_declining_is_not_overturned_until_leaving(tmp_path):
    pytest.importorskip("langchain_core")
    a = Crew(False)
    kw.install([a], tmp_path, Act).on_sight("James", EV)
    c = [(V[0], 63.5, V[2])]
    a.run(st(205, W, corpses=c))
    r = a.run(st(210, W, corpses=c))
    assert r.code == "" and a.entries[0]["action"] == "ignore"
    assert [a.run(st(t, W, corpses=c)) for t in (215, 220, 300)] == ["go on"] * 3 and a.official == 0
    a.run(st(400, FAR))
    assert a.run(st(700, W, corpses=c)) == "official report?"             # 離れて戻ったら公式どおり


def test_llm_error_reports_and_meeting_cancels(tmp_path):
    pytest.importorskip("langchain_core")
    a = Crew(ValueError("x"))
    hub = kw.install([a], tmp_path, Act)
    hub.on_sight("James", EV)
    a.run(st(205, W))
    assert a.run(st(210, W)).code.startswith("REPORT")
    hub.on_sight("James", EV)
    assert a.run(st(215, W, phase=1)) == "go on" and not hub.urgent("James")
    hub.on_sight("James", EV)
    assert a.run(st(200 + kw.EXPIRE_TICKS + 1, W)) == "go on" and not hub.urgent("James")


def test_memory_is_shown_while_exploring(tmp_path):
    a = Crew(True)
    kw.install([a], tmp_path, Act)
    f = tmp_path / "system" / "James" / "history.jsonl"
    f.parent.mkdir(parents=True)
    rows = [{"tick": 200, "kind": "kill_witness", "data": {"players": ["Jason"], "victim": "Noah", "place": "Admin", "dist": 5.0}}]
    f.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    a.state_builder.tick = 400
    t = a.state_builder.summarize_for_context("planning")
    assert "You saw Jason kill Noah, in Admin, 10 s ago" in t and "not reported yet" in t
    assert "KILLS" not in a.state_builder.summarize_for_context("meeting")


def test_urgent_people_do_not_wait_for_the_minimum_interval():
    s = AsyncStepper(2, min_think_ticks=100)
    s._last_new = [190, 190]
    s.urgent = lambda i: i == 0
    assert s.choose([NS(tick=200), NS(tick=200)], [None, None], [True, True]) == {0: True}
