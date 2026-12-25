"""死体が誰のキルのものか（RecordingEnv.body_owner と、インポスターの記録）。12/25 の試合で起きた取り違えの再現"""
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria.recorder import RecorderConfig, RecordingEnv, RunHistory  # noqa: E402

ROLES = {"James": "crewmate", "Olivia": "crewmate", "Noah": "imposter", "Michael": "imposter"}
V, FAR = (91.0, 65.0, 114.0), (107.0, 65.0, 60.0)
BODY = (91.4, 63.5, 114.1)


def st(tick, pos, corpses=(), ghost=False, phase=0):
    return NS(tick=tick, phase=phase, is_ghost=ghost, own_position=pos, doing_mission=False, visible_players=[],
              visible_corpses=[NS(position=c, distance=None) for c in corpses], events=[], mission_status={})


def game(tmp_path, frames, aims=("Noah",)):
    h, names = RunHistory(tmp_path / "run", ROLES), list(ROLES)
    ag = [NS(_last_mode="KILL" if n in aims else None, planner=NS(_history=[]), memory=None,
             kill_module=NS(_current_target="James" if n in aims else None)) for n in names]
    it = iter(frames)
    e = RecordingEnv(NS(step=lambda *_: (list(next(it).values()), None)), h, names=names, agents=ag,
                     adapter_factory=lambda n: NS(parse_obs=lambda o: o),
                     config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9))
    for _ in frames:
        e.step([])
    return h, e


def rows(h, n):
    return [(r["kind"], r["text"]) for r in h.read_jsonl(h.system_dir(n) / "history.jsonl") if "body" in r["kind"] or r["kind"] == "corpse"]


def frame(t, noah, michael, dead, phase=0):
    def see(p):
        return [BODY] if dead and phase == 0 and abs(p[2] - V[2]) < 9 else []
    return {"James": st(t, V, ghost=dead, phase=phase), "Olivia": st(t, FAR, phase=phase),
            "Noah": st(t, noah, see(noah), phase=phase), "Michael": st(t, michael, see(michael), phase=phase)}


NEAR, MID = (91.0, 65.0, 112.0), (90.0, 65.0, 108.0)


def test_mate_and_killer_are_told_apart(tmp_path):
    fs = [frame(100, NEAR, FAR, False), frame(106, NEAR, FAR, False), frame(112, FAR, FAR, True)]
    fs += [frame(t, FAR, MID, True) for t in (120, 126, 132)]              # Michael が見つける
    fs += [frame(t, MID, FAR, True) for t in (3000, 3006, 3012)]           # Noah が後で戻る
    h, e = game(tmp_path, fs)
    assert e.body_owner("Noah", BODY) == (True, "James") and e.body_owner("Michael", BODY) == (False, None)
    assert e.body_owner("Noah", (60.0, 63.5, 60.0)) is None
    assert rows(h, "Noah") == [("own_body", rows(h, "Noah")[0][1])] and "自分がキルした James の死体がまだあった" in rows(h, "Noah")[0][1]
    ((kind, text),) = rows(h, "Michael")
    assert kind == "corpse" and text.endswith("自分がキルした死体ではない") and "James" not in text


def test_unknown_killer_is_unknown_and_meeting_clears(tmp_path):
    fs = [frame(100, FAR, FAR, False), frame(106, FAR, FAR, False), frame(112, FAR, FAR, True)]
    _, e = game(tmp_path, fs, aims=())
    assert e.body_owner("Noah", BODY) is None
    fs = [frame(100, NEAR, FAR, False), frame(106, NEAR, FAR, False), frame(112, NEAR, FAR, True), frame(118, NEAR, FAR, True, phase=1)]
    _, e = game(tmp_path / "b", fs)
    assert e.body_owner("Noah", BODY) is None
