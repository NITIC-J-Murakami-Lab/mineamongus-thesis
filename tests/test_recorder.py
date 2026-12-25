"""記録係（mineland/aria/recorder）の単体テスト。Docker も LLM も使わない。

    python -m pytest tests/test_recorder.py -q

座標の目安（rooms.pos_to_room）:
    Cafeteria (90, 66, 75)   Admin (107, 66, 75)   Storage (115, 66, 80)
    Electrical (118, 66, 95)  Hallway (105, 66, 65)
"""

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria.recorder import ActionRecorder, RecorderConfig, RecordingEnv, RunHistory  # noqa: E402
from mineland.aria.recorder.rooms import pos_to_room  # noqa: E402
from mineland.aria.recorder.store import KIND_LABELS, SEEN_END  # noqa: E402

CAFE = (90.0, 66.0, 75.0)
ADMIN = (107.0, 66.0, 75.0)
STORAGE = (115.0, 66.0, 80.0)
ELEC = (118.0, 66.0, 95.0)
HALL = (105.0, 66.0, 65.0)

ROLES = {"Steve": "crewmate", "James": "imposter", "Noah": "crewmate", "Ethan": "crewmate", "Olivia": "imposter",
         "Michael": "crewmate", "Jason": "crewmate"}


def player(name, pos, in_sight=True):
    return NS(name=name, position=pos, distance=None, in_sight=in_sight)


def state(tick, pos, players=(), corpses=(), events=(), phase=0, doing=False, missions=None, ghost=False, **extra):
    return NS(tick=tick, phase=phase, is_ghost=ghost, own_position=pos, doing_mission=doing, **extra,
              visible_players=list(players), visible_corpses=[NS(position=c, distance=None) for c in corpses],
              events=[NS(type=t, message="", data=d) for t, d in events],
              mission_status=dict(missions or {}))


@pytest.fixture
def hist(tmp_path):
    return RunHistory(tmp_path / "run", ROLES)


def rec(name, role, hist, cfg=None, teleport=False):
    """テスト用：最初の観測ですぐスタートの行を書く（テレポート待ちをしない）。
    テストの座標は数 tick で部屋をまたぐので、teleport=False ならテレポートの判定を切る。"""
    cfg = cfg or RecorderConfig()
    cfg.start_wait_ticks = 0
    if not teleport:
        cfg.teleport_speed = 1e9
    return ActionRecorder(name, role, hist, cfg)


def rows(hist, name):
    """記録係が書いた行（history.jsonl）を (tick, 場所, 種類, 内容) で返す。目撃の終わりの印（seen_end）は除く。
    history.log は目撃と見失ったを1行にまとめた形なので、記録係の出来事はこちらで確かめる（log_rows を参照）。"""
    return [(r["tick"], r["place"] or "-", KIND_LABELS.get(r["kind"], r["kind"]), r["text"])
            for r in hist.read_jsonl(hist.system_dir(name) / "history.jsonl") if r["kind"] != SEEN_END]


_LOG_ROW = re.compile(r"^(\S+)(?: \[(.+?)\])? (\S+?)：(.*)$")


def log_rows(hist, name):
    """history.log の行（「tick [場所] 種類：内容」）を (tick の列, 場所, 種類, 内容) で返す。場所がなければ "-"。"""
    out = []
    for ln in (hist.agent_dir(name) / "history.log").read_text(encoding="utf-8").splitlines():
        m = _LOG_ROW.match(ln)
        assert m, ln
        out.append((m.group(1), m.group(2) or "-", m.group(3), m.group(4)))
    return out


def lines(hist, name):
    return [f"tick {t}: {text}" for t, _, _, text in rows(hist, name)]


def kinds(hist, name):
    return [r["kind"] for r in hist.read_jsonl(hist.system_dir(name) / "history.jsonl") if r["kind"] != SEEN_END]


def test_room_table_matches_expected_points():
    assert pos_to_room(*CAFE[::2]) == "Cafeteria"
    assert pos_to_room(*ADMIN[::2]) == "Admin"
    assert pos_to_room(*STORAGE[::2]) == "Storage"
    assert pos_to_room(*ELEC[::2]) == "Electrical"
    assert pos_to_room(*HALL[::2]) == "Hallway"


def test_start_and_move_through_hallway(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE, [player("Noah", (91, 66, 76))]))
    for t in (5, 10, 15):
        r.observe(state(t, HALL))
    for t in (20, 25, 30, 35, 40, 45):
        r.observe(state(t, STORAGE))
    r.close()
    assert lines(hist, "Steve")[0] == "tick 0: Cafeteria でスタートした。Noah がいた"
    assert "tick 20: Cafeteria から Hallway を通って Storage に入った。入ったときには誰も見えなかった" in lines(hist, "Steve")


def test_one_observation_flicker_does_not_change_room(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE))
    r.observe(state(5, HALL))      # 境目で1回だけ Hallway
    r.observe(state(10, CAFE))
    r.observe(state(15, CAFE))
    r.close()
    assert kinds(hist, "Steve") == ["start"]


def test_entry_line_lists_people_inside(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, ADMIN))
    r.observe(state(5, STORAGE))
    r.observe(state(10, STORAGE, [player("Noah", (116, 66, 81))]))
    r.observe(state(15, STORAGE, [player("Noah", (116, 66, 81)), player("Ethan", (117, 66, 82))]))
    r.observe(state(40, STORAGE, [player("Noah", (116, 66, 81)), player("Ethan", (117, 66, 82))]))
    r.close()
    assert "tick 5: Admin から Storage に入った。Noah と Ethan がいた" in lines(hist, "Steve")
    assert "seen" not in kinds(hist, "Steve")  # 入った行にまとめたので、別の「見た」行は出ない


def test_sighting_then_moving_away(hist):
    cfg = RecorderConfig(lost_after_ticks=20)
    r = rec("Steve", "crewmate", hist, cfg)
    r.observe(state(0, CAFE))
    r.observe(state(100, CAFE, [player("James", (92, 66, 70))]))
    r.observe(state(105, CAFE, [player("James", (101, 66, 66))]))
    r.observe(state(110, CAFE, [player("James", HALL)]))
    r.observe(state(120, CAFE))
    r.observe(state(130, CAFE))  # 見えなくなって 20 tick
    r.close()
    ls = lines(hist, "Steve")
    assert "tick 100: Cafeteria で James を見た" in ls
    assert "tick 130: James が Cafeteria から Cafeteria の外の Hallway の方へ移動していった" in ls


def test_flicker_in_sight_does_not_duplicate(hist):
    r = rec("Steve", "crewmate", hist, RecorderConfig(lost_after_ticks=20))
    r.observe(state(0, CAFE))
    for t in range(100, 200, 5):
        visible = [player("Noah", (91, 66, 76))] if (t // 5) % 2 == 0 else []  # 1回おきに見え隠れ
        r.observe(state(t, CAFE, visible))
    r.close()
    assert kinds(hist, "Steve").count("seen") == 1


def test_staying_player(hist):
    r = rec("Steve", "crewmate", hist, RecorderConfig(lost_after_ticks=20, stay_ticks=60))
    r.observe(state(0, STORAGE))
    for t in range(100, 200, 10):
        r.observe(state(t, STORAGE, [player("Noah", (116, 66, 81))]))
    r.observe(state(230, STORAGE))
    r.close()
    assert "tick 230: Noah は Storage でしばらくその場にとどまっていた" in lines(hist, "Steve")


def test_crew_mission_start_and_done(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE, missions={"mission1": 0, "mission2": None}))
    r.observe(state(100, CAFE, doing=True, missions={"mission1": 0, "mission2": None}))
    r.observe(state(1900, CAFE, doing=False, missions={"mission1": 1, "mission2": None}))
    r.close()
    ls = lines(hist, "Steve")
    assert "tick 100: Cafeteria でタスクを始めた" in ls
    assert "tick 1900: Cafeteria でタスクを完了した" in ls
    assert "mission_stop" not in kinds(hist, "Steve")


def test_imposter_fake_mission(hist):
    r = rec("James", "imposter", hist)
    r.observe(state(0, ADMIN), mode="EXPLORE")
    r.observe(state(50, ADMIN), mode="MISSION")
    r.observe(state(300, ADMIN), mode="MOVE")
    r.close()
    ls = lines(hist, "James")
    assert "tick 50: Admin でタスクをするふりを始めた" in ls
    assert "tick 300: Admin でタスクのふりをやめた" in ls
    intents = hist.read_jsonl(hist.system_dir("James") / "intent.jsonl")
    assert [i["mode"] for i in intents] == ["EXPLORE", "MISSION", "MOVE"]




def test_unknown_body_is_not_named(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, ELEC))
    r.observe(state(5, ELEC, corpses=[(119, 66, 96)]))
    r.observe(state(10, ELEC, corpses=[(119, 66, 96)]))  # 同じ死体は1回だけ
    r.close()
    assert kinds(hist, "Steve").count("corpse") == 1
    assert "tick 5: Electrical で死体を見つけた。近くに誰もいなかった" in lines(hist, "Steve")


def test_meeting_report_vote_and_restart(hist):
    r = rec("Olivia", "imposter", hist)
    r.observe(state(0, ELEC))
    r.observe(state(4800, ELEC, events=[("meeting_start", {"trigger": "report", "reporter": "Olivia", "victim": "Noah"})]))
    r.observe(state(4805, CAFE, phase=1))
    r.observe(state(4810, CAFE, phase=1, events=[("player_died", {"player_name": "Noah"})]))
    r.observe(state(7000, CAFE, phase=1, events=[("vote_result", {"ejected": "Steve", "ejected_role": "crewmate", "skipped": False})]))
    r.observe(state(7200, CAFE, phase=0))
    r.close()
    assert lines(hist, "Olivia")[1:] == [
        "tick 4800: Electrical で Noah の死体を通報した",
        "tick 4800: 会議1が始まった（自分が Noah の死体を通報）",
        "tick 4810: Noah の死亡が知らされた",
        "tick 7000: 会議1の投票の結果、Steve が追放された（クルーだった）",
        "tick 7200: 会議1が終わった。Cafeteria から探索を再開した",
    ]


def test_meeting_without_event_is_still_recorded(hist):
    r = rec("Steve", "crewmate", hist, RecorderConfig(meeting_event_grace_obs=2))
    r.observe(state(0, CAFE))
    r.observe(state(10, CAFE, phase=1))
    r.observe(state(15, CAFE, phase=1))
    r.observe(state(20, CAFE, phase=1, events=[("meeting_start", {"trigger": "emergency"})]))  # 遅れて来ても二重にしない
    r.close()
    assert kinds(hist, "Steve").count("meeting_start") == 1


def test_no_sightings_during_meeting(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE))
    r.observe(state(10, CAFE, [player("Noah", (91, 66, 76)), player("James", (92, 66, 77))], phase=1))
    r.close()
    assert "seen" not in kinds(hist, "Steve")


def test_ghost_line_once(hist):
    r = rec("Noah", "crewmate", hist)
    r.observe(state(0, ELEC))
    r.observe(state(5, ELEC, ghost=True))
    r.observe(state(10, ELEC, ghost=True))
    r.close()
    assert kinds(hist, "Noah").count("self_dead") == 1


def test_folders_keep_system_files_out_of_agent_dir(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE), mode="MISSION")
    r.close()
    hist.finalize()
    assert sorted(p.name for p in hist.agent_dir("Steve").iterdir()) == ["history.log"]
    assert {"history.jsonl", "intent.jsonl", "track.jsonl"} <= {p.name for p in hist.system_dir("Steve").iterdir()}
    assert (hist.system_dir() / "truth.md").exists()
    row = json.loads((hist.system_dir() / "truth.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["observer"] == "Steve" and row["kind"] == "start"


# ── RecordingEnv ─────────────────────────────────────────────────
class FakeAdapter:
    def __init__(self, name):
        self.name = name

    def parse_obs(self, obs):
        if obs == "broken":
            raise ValueError("壊れた観測")
        return obs


class FakeEnv:
    def __init__(self, frames):
        self.frames = list(frames)
        self.closed = False
        self.extra = "delegated"

    def step(self, actions):
        return self.frames.pop(0), None, None, False, None

    def close(self):
        self.closed = True


def test_recording_env_records_every_step_and_survives_errors(hist, capsys):
    frames = [
        [state(0, CAFE), state(0, CAFE)],
        [state(5, HALL), "broken"],          # James の観測だけ壊れている
        [state(10, HALL), None],             # 切断された人は飛ばす
        [state(15, ADMIN), state(15, CAFE)],
        [state(20, ADMIN), state(20, CAFE)],
    ]
    agents = [NS(_last_mode="MOVE", planner=NS(_history=[{"tick": 0, "mode": "explore", "source": "llm"}])),
              NS(_last_mode="MISSION")]
    env = RecordingEnv(FakeEnv(frames), hist, names=["Steve", "James"], agents=agents,
                       config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    for _ in range(5):
        env.step([None, None])
    assert env.extra == "delegated"
    env.close()
    assert env._env.closed
    assert any("Admin に入った" in line for line in lines(hist, "Steve"))
    assert "tick 0: Cafeteria でタスクをするふりを始めた" in lines(hist, "James")
    assert "記録に失敗した James" in capsys.readouterr().err
    assert (hist.system_dir() / "truth.md").exists()
    plans = hist.read_jsonl(hist.system_dir("Steve") / "plans.jsonl")
    assert plans == [{"tick": 0, "mode": "explore", "source": "llm"}]  # 何ステップ見ても1回だけ書く


def test_mission_stop_is_written_where_it_started(hist):
    r = rec("Noah", "crewmate", hist)
    r.observe(state(0, STORAGE, missions={"mission11": 0}))
    r.observe(state(100, STORAGE, doing=True, missions={"mission11": 0}))
    r.observe(state(200, ELEC, doing=False, missions={"mission11": 0}))  # 離れてから中断が分かる
    r.close()
    assert "tick 200: Storage でのタスクを中断した" in lines(hist, "Noah")


def test_people_leaving_together_are_one_line(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE, [player("Noah", (91, 66, 76)), player("James", (92, 66, 77)), player("Ethan", (89, 66, 74))]))
    r.observe(state(100, CAFE))
    r.close()
    assert lines(hist, "Steve")[1] == "tick 100: Ethan と James と Noah が見えなくなった（最後に見たのは Cafeteria）"


# ── 実際の試合のログを見て足した規則 ──────────────────────────────
LOBBY = (90.0, 66.0, 30.0)  # 待機場所（座標の表では Navigation になる）


def test_start_waits_for_teleport_from_lobby(hist):
    r = ActionRecorder("Ethan", "crewmate", hist)  # 既定の設定（テレポートを待つ）
    r.observe(state(220, LOBBY, [player("James", (91, 66, 31))]))
    r.observe(state(400, LOBBY, [player("James", (91, 66, 31))]))
    r.observe(state(521, CAFE, [player("Steve", (91, 66, 76))]))  # 全員 Cafeteria に移された
    r.observe(state(600, CAFE, [player("Steve", (91, 66, 76))]))
    r.close()
    ls = lines(hist, "Ethan")
    assert ls[0] == "tick 521: ゲームが始まった。Cafeteria にいた。Steve がいた"
    assert not any("Navigation" in line or "James" in line for line in ls)


def test_start_without_teleport_after_wait(hist):
    r = ActionRecorder("Ethan", "crewmate", hist, RecorderConfig(start_wait_ticks=100))
    r.observe(state(0, CAFE))
    r.observe(state(50, CAFE))
    r.observe(state(100, CAFE))
    r.close()
    assert lines(hist, "Ethan") == ["tick 0: Cafeteria でスタートした"]


def test_activity_before_teleport_starts_recording(hist):
    r = ActionRecorder("Ethan", "crewmate", hist)  # 既定の設定（テレポートを待つ）
    r.observe(state(0, CAFE, missions={"mission1": 0}))
    r.observe(state(100, CAFE, doing=True, missions={"mission1": 0}))  # 待っている間にタスクを始めた
    r.close()
    assert lines(hist, "Ethan") == ["tick 0: Cafeteria でスタートした", "tick 100: Cafeteria でタスクを始めた"]


def test_teleport_during_game(hist):
    r = rec("Ethan", "crewmate", hist, teleport=True)
    r.observe(state(0, CAFE))
    r.observe(state(20, CAFE))
    r.observe(state(25, ELEC))  # 5 tick で約34ブロック
    r.close()
    assert lines(hist, "Ethan")[1] == "tick 25: Cafeteria から Electrical に移された（テレポート）"
    assert "move" not in kinds(hist, "Ethan")


def test_walking_is_not_teleport(hist):
    r = rec("Ethan", "crewmate", hist, teleport=True)
    r.observe(state(0, ADMIN))
    r.observe(state(40, STORAGE))  # 2秒で約9ブロック（歩きより少し速いが、テレポートほどではない）
    r.observe(state(80, STORAGE))
    r.close()
    assert "teleport" not in kinds(hist, "Ethan")
    assert "move" in kinds(hist, "Ethan")


def test_boundary_flicker_between_rooms_is_dropped(hist):
    r = rec("Ethan", "crewmate", hist)
    r.observe(state(5800, ADMIN))
    r.observe(state(5856, STORAGE))
    r.observe(state(5864, ADMIN))  # 8 tick で戻った
    r.observe(state(5900, ADMIN))
    r.close()
    assert kinds(hist, "Ethan") == ["start"]


def test_short_step_out_of_door_is_dropped(hist):
    r = rec("Ethan", "crewmate", hist, RecorderConfig(short_trip_ticks=60))
    r.observe(state(0, CAFE))
    r.observe(state(10, HALL))
    r.observe(state(15, HALL))
    r.observe(state(40, CAFE))   # 30 tick で戻った
    r.observe(state(100, CAFE))
    r.close()
    assert kinds(hist, "Ethan") == ["start"]


def test_long_walk_back_to_same_room(hist):
    r = rec("Ethan", "crewmate", hist, RecorderConfig(short_trip_ticks=60))
    r.observe(state(0, CAFE))
    r.observe(state(10, HALL))
    r.observe(state(15, HALL))
    r.observe(state(200, CAFE))  # しばらく Hallway を歩いてから戻った
    r.observe(state(300, CAFE))
    r.close()
    assert "tick 200: Cafeteria を出て Hallway を歩き、また Cafeteria に戻った。入ったときには誰も見えなかった" in lines(hist, "Ethan")


def test_people_left_behind_when_i_move_are_not_written(hist):
    r = rec("Ethan", "crewmate", hist)
    r.observe(state(0, CAFE, [player("Jason", (91, 66, 76)), player("Steve", (92, 66, 77))]))
    r.observe(state(50, CAFE, [player("Jason", (91, 66, 76)), player("Steve", (92, 66, 77))]))
    r.observe(state(60, ADMIN))  # 自分が Admin に移ったので、2人は見えなくなる
    r.observe(state(100, ADMIN))
    r.close()
    assert "lost" not in kinds(hist, "Ethan")


def test_someone_leaving_while_i_stay_is_written(hist):
    r = rec("Ethan", "crewmate", hist)
    r.observe(state(0, CAFE, [player("Jason", (91, 66, 76))]))
    r.observe(state(10, CAFE, [player("Jason", (95, 66, 80))]))
    r.observe(state(40, CAFE))  # 自分は動いていない
    r.close()
    assert "tick 40: Jason が見えなくなった（最後に見たのは Cafeteria）" in lines(hist, "Ethan")


def test_hallway_named_after_my_room(hist):
    r = rec("Ethan", "crewmate", hist)
    r.observe(state(0, CAFE))
    r.observe(state(10, CAFE, [player("Michael", HALL)]))
    r.close()
    assert "tick 10: Cafeteria の外の Hallway にいる Michael を見た" in lines(hist, "Ethan")


# ── Aria の試合のログを見て足した規則 ──────────────────────────────
def atk_state(tick, pos, atk, **kw):
    st = state(tick, pos, **kw)
    st.attack_ready = atk
    return st






def test_ghost_records_nothing_while_exploring(hist):
    r = rec("Michael", "crewmate", hist)
    r.observe(state(0, ADMIN))
    r.observe(state(10, ADMIN, ghost=True, corpses=[(108, 66, 76)]))
    r.observe(state(15, ADMIN, ghost=True, corpses=[(108, 66, 76)]))
    r.observe(state(20, STORAGE, [player("Steve", (116, 66, 81))], ghost=True))
    r.observe(state(80, STORAGE, ghost=True))
    r.close()
    assert kinds(hist, "Michael") == ["start", "self_dead"]


def test_moving_armor_stand_is_not_a_corpse(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, ADMIN))
    r.observe(state(5, ADMIN, corpses=[(106, 66, 72)]))
    r.observe(state(10, ADMIN, corpses=[(108, 66, 76)]))  # 4ブロック以上動いた（ゴーストなど）
    r.observe(state(15, ADMIN))
    r.close()
    assert "corpse" not in kinds(hist, "Steve")


def test_shared_mission_flags_do_not_make_everyone_finish(hist):
    r = rec("Jason", "crewmate", hist)
    r.observe(state(0, ELEC, missions={"mission1": 0, "mission15": 0}))
    r.observe(state(2488, ELEC, missions={"mission1": 1, "mission15": 1}))  # 自分は作業していない
    r.close()
    assert kinds(hist, "Jason") == ["start"]




def test_unknown_name_is_still_written(tmp_path):
    h = RunHistory(tmp_path / "run", {"Steve": "crewmate"})
    r = rec("Human1", "crewmate", h)  # 役職の表にない名前
    r.observe(state(0, CAFE))
    r.close()
    assert lines(h, "Human1") == ["tick 0: Cafeteria でスタートした"]
    h.finalize()




# ── 調査用の記録（track・events・server_log） ──────────────────────
class FakeEvent:
    """公式の Event と同じく、値を属性で持つ"""
    def __init__(self, type, message, tick):
        self.type, self.message, self.tick = type, message, tick


def test_recording_env_keeps_raw_values_events_and_server_log(hist):
    s0 = state(0, CAFE, [player("James", (91, 66, 76), in_sight=False)], corpses=[(95, 66, 70)])
    s0.attack_ready = True
    s0.atk_ready = 1
    s0.event = [FakeEvent("chat", "(SERVER) Steve reported Noah's body!", 0)]
    s1 = state(5, CAFE)
    s1.attack_ready = False
    s1.atk_ready = 0
    s1.event = []
    server = NS(outputs=["[12:00:00] <Server> Imposter Win!"])
    env = FakeEnv([[s0], [s1]])
    env.server_manager = server  # 公式の MineLand と同じく、server_manager を直接持つ
    agents = [NS(_last_mode="KILL", kill_module=NS(_current_target="Noah"))]
    renv = RecordingEnv(env, hist, names=["Steve"], agents=agents,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    renv.step([None])
    server.outputs.append("[12:00:01] <Server> Crew Win!")
    renv.step([None])

    track = hist.read_jsonl(hist.system_dir("Steve") / "track.jsonl")
    assert track[0]["attack_ready"] is True and track[1]["attack_ready"] is False
    assert track[0]["raw"]["atk_ready"] == 1
    assert track[0]["kill_target"] == "Noah"
    assert track[0]["players"]["James"] == {"pos": [91, 66, 76], "in_sight": False}
    assert track[0]["visible"] == []  # 壁の向こうの人は目撃に数えない
    assert track[0]["corpses"][0]["pos"] == [95, 66, 70]

    events = hist.read_jsonl(hist.system_dir("Steve") / "events.jsonl")
    assert events == [{"tick": 0, "event": {"type": "chat", "message": "(SERVER) Steve reported Noah's body!", "tick": 0}}]

    log = hist.read_jsonl(hist.system_dir() / "server_log.jsonl")
    assert [r["line"] for r in log] == ["[12:00:00] <Server> Imposter Win!", "[12:00:01] <Server> Crew Win!"]
    assert [r["tick"] for r in log] == [0, 5]



# ── キルの判定（RecordingEnv が全員の観測から決める） ─────────────────
def run_game(hist, names, frames, agent_steps):
    """frames[k][名前] = state、agent_steps[k][名前] = (mode, kill_target, plan[, kill モジュールの記録])"""
    def memory():
        m = NS(entries=[])
        m.add_module_entry = lambda module, entry: m.entries.append((module, entry))
        return m
    agents = [NS(_last_mode=None, kill_module=NS(_current_target=None), planner=NS(_history=[]), memory=memory())
              for _ in names]
    env = FakeEnv([[f.get(n) for n in names] for f in frames])
    renv = RecordingEnv(env, hist, names=names, agents=agents,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    for k in range(len(frames)):
        for a, n in zip(agents, names):
            mode, target, plan, *rest = agent_steps[k].get(n, (None, None, None))
            a._last_mode, a.kill_module._current_target = mode, target
            if plan:
                a.planner._history.append(plan)
            for entry in rest:
                if entry:
                    a.memory.add_module_entry("kill", entry)  # kill モジュールと同じ呼び方
        renv.step([None] * len(names))
    renv.close()
    return renv


ADMIN_HALL = (106.5, 65.0, 61.5)  # 3試合目で Michael が死んだ場所


def admin_frames(michael_dead_at, olivia_pos=(107.0, 65.0, 63.5), james_pos=(105.0, 65.0, 64.0)):
    frames = []
    for t in (5162, 5183, 5203, 5224):
        dead = t >= michael_dead_at
        body = [ADMIN_HALL] if dead else []
        frames.append({
            "Michael": state(t, ADMIN_HALL, ghost=dead),
            "Olivia": state(t, olivia_pos, [] if dead else [player("Michael", ADMIN_HALL)], corpses=body),
            "James": state(t, james_pos, [player("Olivia", olivia_pos)], corpses=body),
        })
    return frames


def test_killer_is_the_imposter_aiming_at_the_victim(hist):
    # 3試合目と同じ：Olivia は KILL で Michael を狙い 2.2 ブロック、James は EXPLORE で 3.0 ブロック
    steps = [{"Olivia": ("KILL", "Michael", None), "James": ("EXPLORE", None, None)}] * 4
    run_game(hist, ["Michael", "Olivia", "James"], admin_frames(5203), steps)
    assert kinds(hist, "Olivia").count("kill") == 1
    assert "tick 5203: Hallway で Michael をキルした。周りに誰もいなかった" in lines(hist, "Olivia")
    assert "corpse" not in kinds(hist, "Olivia")          # 自分のキルの死体は「見つけた」と書かない
    assert "kill" not in kinds(hist, "James")
    assert "corpse" in kinds(hist, "James")               # James は死体を見つけたことになる
    md = (hist.system_dir() / "truth.md").read_text(encoding="utf-8")
    assert "| 5203 | Olivia | Michael | Hallway | 被害者を狙っていた |" in md


def test_killer_from_planner_target(hist):
    plan = {"tick": 5162, "mode": "kill", "target": "Michael", "source": "llm"}
    steps = [{"Olivia": ("KILL", None, plan)}] + [{"Olivia": ("KILL", None, None)}] * 3
    run_game(hist, ["Michael", "Olivia", "James"], admin_frames(5203), steps)
    row = [r for r in hist.read_jsonl(hist.system_dir("Olivia") / "history.jsonl") if r["kind"] == "kill"][0]
    assert row["data"]["evidence"] == "plan_target"


def test_killer_by_distance_when_nobody_aimed(hist):
    steps = [{}] * 4  # 誰も狙いを持っていない
    run_game(hist, ["Michael", "Olivia", "James"],
             admin_frames(5203, olivia_pos=(107.0, 65.0, 63.0), james_pos=(115.0, 65.0, 75.0)), steps)
    row = [r for r in hist.read_jsonl(hist.system_dir("Olivia") / "history.jsonl") if r["kind"] == "kill"][0]
    assert row["data"]["evidence"] == "nearest"
    assert "kill" not in kinds(hist, "James")


def test_unresolved_kill_is_only_in_truth(hist):
    steps = [{}] * 4  # 狙いなし、2人とも同じくらい近い
    run_game(hist, ["Michael", "Olivia", "James"],
             admin_frames(5203, olivia_pos=(107.0, 65.0, 63.5), james_pos=(105.0, 65.0, 63.5)), steps)
    assert "kill" not in kinds(hist, "Olivia") and "kill" not in kinds(hist, "James")
    md = (hist.system_dir() / "truth.md").read_text(encoding="utf-8")
    assert "| 5203 | 不明 | Michael | Hallway | 決め手なし |" in md


def test_ejection_is_not_a_kill(hist):
    # 投票の結果の知らせはないが、会議が始まってから meeting_kill_window_ticks より後にゴーストになった＝追放
    frames = []
    for t, phase, ghost in ((100, 0, False), (200, 1, False), (1000, 1, True), (1100, 0, True)):
        frames.append({"Michael": state(t, CAFE, phase=phase, ghost=ghost),
                       "Olivia": state(t, (91.0, 66.0, 76.0), phase=phase)})
    steps = [{"Olivia": ("KILL", "Michael", None)}] * 4
    run_game(hist, ["Michael", "Olivia"], frames, steps)
    assert "kill" not in kinds(hist, "Olivia")
    assert "kill_unresolved" not in [r["kind"] for r in hist.truth_records()]


def test_crew_sees_victim_become_corpse(hist):
    steps = [{"Olivia": ("KILL", "Michael", None)}] * 4
    frames = admin_frames(5203)
    for f in frames:  # Ethan が少し離れて見ている
        t = f["Michael"].tick
        dead = t >= 5203
        f["Ethan"] = state(t, (104.0, 65.0, 60.0),
                           [player("Olivia", (107.0, 65.0, 63.5))] + ([] if dead else [player("Michael", ADMIN_HALL)]),
                           corpses=[ADMIN_HALL] if dead else [])
    run_game(hist, ["Michael", "Olivia", "James", "Ethan"], frames, steps)
    assert ("tick 5203: Hallway で、さっきまで見えていた Michael が死体になっているのを見つけた。近くに Olivia がいた"
            in lines(hist, "Ethan"))
    md = (hist.system_dir() / "truth.md").read_text(encoding="utf-8")
    assert "Ethan" in [line for line in md.splitlines() if line.startswith("| 5203 | Olivia")][0]  # 目撃者



def test_both_imposters_aiming_close_together_is_unresolved(hist):
    # 2人とも Michael を狙っていて、距離の差が 1 ブロック未満
    steps = [{"Olivia": ("KILL", "Michael", None), "James": ("KILL", "Michael", None)}] * 4
    run_game(hist, ["Michael", "Olivia", "James"],
             admin_frames(5203, olivia_pos=(107.0, 65.0, 63.5), james_pos=(105.0, 65.0, 64.0)), steps)
    assert "kill" not in kinds(hist, "Olivia") and "kill" not in kinds(hist, "James")
    # 2人とも狙っていたので、2人とも「襲った（どちらのとどめか分からない）」
    assert "kill_shared" in kinds(hist, "Olivia") and "kill_shared" in kinds(hist, "James")
    assert "kill_unresolved" in [r["kind"] for r in hist.truth_records()]


def test_both_imposters_aiming_one_clearly_closer(hist):
    steps = [{"Olivia": ("KILL", "Michael", None), "James": ("KILL", "Michael", None)}] * 4
    run_game(hist, ["Michael", "Olivia", "James"],
             admin_frames(5203, olivia_pos=(107.0, 65.0, 63.0), james_pos=(103.0, 65.0, 67.0)), steps)
    assert kinds(hist, "Olivia").count("kill") == 1
    assert "kill" not in kinds(hist, "James")



def test_kill_decision_breaks_the_tie(hist):
    # 4試合目の Martin と同じ：2人とも Martin を狙い、2人とも 1.1 ブロック。James だけがキルの実行を決めていた
    same = (100.3, 65.0, 90.8)
    martin = (100.3, 65.0, 89.7)
    frames = []
    for t in (9630, 9652, 9672):
        dead = t >= 9652
        frames.append({"Martin": state(t, martin, ghost=dead),
                       "James": state(t, same, corpses=[martin] if dead else []),
                       "Olivia": state(t, same, corpses=[martin] if dead else [])})
    decision = {"tick": 9630, "killable": True, "target": "Martin", "policy": "text",
                "summary": "TEXT-KILL Martin (dist=1)"}
    steps = [{"James": ("KILL", "Martin", None, decision), "Olivia": ("KILL", "Martin", None)},
             {"James": ("KILL", "Martin", None), "Olivia": ("KILL", "Martin", None)},
             {"James": ("KILL", "Martin", None), "Olivia": ("KILL", "Martin", None)}]
    renv = run_game(hist, ["Martin", "James", "Olivia"], frames, steps)
    assert kinds(hist, "James").count("kill") == 1
    assert "kill" not in kinds(hist, "Olivia")
    md = (hist.system_dir() / "truth.md").read_text(encoding="utf-8")
    assert "| 9652 | James | Martin |" in md and "キルの実行を決めていた" in md
    # kill モジュールの記録は modules.jsonl に写し取られ、元の記憶にも届いている
    assert hist.read_jsonl(hist.system_dir("James") / "modules.jsonl")[0]["policy"] == "text"
    assert renv.agents[1].memory.entries[0][0] == "kill"


def test_old_kill_decision_is_ignored(hist):
    # 30 秒より前の決定は決め手にしない（そのあと見送ったかもしれない）
    old = {"tick": 8000, "killable": True, "target": "Michael", "policy": "text"}
    steps = [{"James": ("EXPLORE", None, None, old)}] + [{}] * 3
    run_game(hist, ["Michael", "Olivia", "James"],
             admin_frames(5203, olivia_pos=(107.0, 65.0, 63.5), james_pos=(105.0, 65.0, 63.5)), steps)
    assert "kill" not in kinds(hist, "James")



# ── キルの待ち時間（atk_ready）で後から確定する ───────────────────────
MARTIN = (100.3, 65.0, 89.7)
NEXT_TO_MARTIN = (100.3, 65.0, 90.8)


def ct_frames(after, both_decided=True):
    """Martin が tick 9652 に死ぬ。after = [(tick, James の atk_ready, Olivia の atk_ready, 観測のイベント)]"""
    frames = []
    for t, dead in ((9630, False), (9652, True)):
        f = {"Martin": state(t, MARTIN, ghost=dead),
             "James": state(t, NEXT_TO_MARTIN, corpses=[MARTIN] if dead else []),
             "Olivia": state(t, NEXT_TO_MARTIN, corpses=[MARTIN] if dead else [])}
        f["James"].attack_ready = f["Olivia"].attack_ready = True
        frames.append(f)
    for t, ja, oa, ev in after:
        f = {"Martin": state(t, MARTIN, ghost=True),
             "James": state(t, (90.0, 66.0, 75.0)), "Olivia": state(t, (91.0, 66.0, 76.0))}
        f["James"].attack_ready, f["Olivia"].attack_ready = ja, oa
        f["James"].event = ev
        frames.append(f)
    decision = lambda who: {"tick": 9630, "killable": True, "target": "Martin", "policy": "text"}
    steps = [{"James": ("KILL", "Martin", None, decision("James")),
              "Olivia": ("KILL", "Martin", None, decision("Olivia") if both_decided else None)}]
    steps += [{"James": ("KILL", "Martin", None), "Olivia": ("KILL", "Martin", None)}] * (len(frames) - 1)
    return frames, steps


def test_shared_kill_is_confirmed_by_cooldown_drop(hist):
    # 4試合目の Martin と同じ：2人とも実行を決めていた。約 2400 tick 後に Olivia だけ atk_ready が 0 になる
    frames, steps = ct_frames([(10000, True, True, []), (12050, True, False, [])])
    run_game(hist, ["Martin", "James", "Olivia"], frames, steps)
    assert ("tick 9652: Hallway で Martin を襲った。Martin は死んだが、自分と James のどちらがとどめを刺したかは"
            "分からない。周りに誰もいなかった") in lines(hist, "Olivia")
    assert "tick 12050: 自分のキルの待ち時間が始まっていた。tick 9652 の Martin へのとどめは自分だった" in lines(hist, "Olivia")
    assert ("tick 12050: 自分のキルの待ち時間は始まっていない。tick 9652 の Martin へのとどめは Olivia だった"
            in lines(hist, "James"))
    md = (hist.system_dir() / "truth.md").read_text(encoding="utf-8")
    row = [line for line in md.splitlines() if line.startswith("| 9652 |")][0]
    assert row.startswith("| 9652 | Olivia | Martin | Hallway | 2人とも襲った → キルの待ち時間が始まった")
    assert "| Olivia |" in row  # CT の列


def test_shared_kill_is_confirmed_by_atk_ready_up(hist):
    up = [{"type": "atk_ready_up", "entity_name": "James", "message": "[Scoreboard] James atk_ready 0->1",
           "tick": 9652 + 3600 - 15}]
    frames, steps = ct_frames([(10000, True, True, []), (13240, True, True, up)])
    run_game(hist, ["Martin", "James", "Olivia"], frames, steps)
    assert any("とどめは自分だった" in line for line in lines(hist, "James"))
    assert any("とどめは James だった" in line for line in lines(hist, "Olivia"))


def test_both_cooldowns_started_stays_unresolved(hist):
    frames, steps = ct_frames([(10000, True, True, []), (12050, False, False, [])])
    run_game(hist, ["Martin", "James", "Olivia"], frames, steps)
    assert not any("とどめは" in line for n in ("James", "Olivia") for line in lines(hist, n))
    assert "kill_cooldown_unresolved" in [r["kind"] for r in hist.truth_records()]


def test_drop_explained_by_another_kill_is_ignored(hist):
    # James は tick 9000 に別の人を確実にキルしている → James の 1→0 はそのキルのもの。Olivia も 0 になったので Olivia
    frames, steps = ct_frames([(10000, True, True, []), (11400, False, True, []), (12050, False, False, [])])
    # 先に James の確実なキルを入れておく
    names = ["Martin", "James", "Olivia"]
    agents = [NS(_last_mode=None, kill_module=NS(_current_target=None), planner=NS(_history=[]),
                 memory=NS(add_module_entry=lambda *a: None)) for _ in names]
    env = FakeEnv([[f.get(n) for n in names] for f in frames])
    renv = RecordingEnv(env, hist, names=names, agents=agents,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    renv._kills["James"].append(9000)
    for k in range(len(frames)):
        for a, n in zip(agents, names):
            mode, target, plan, *rest = steps[k].get(n, (None, None, None))
            a._last_mode, a.kill_module._current_target = mode, target
            for entry in rest:
                if entry:
                    a.memory.add_module_entry("kill", entry)
        renv.step([None] * 3)
    renv.close()
    assert any("とどめは自分だった" in line for line in lines(hist, "Olivia"))


def test_unresolved_kill_without_attack_is_found_later(hist):
    # 誰も狙っていない・実行を決めていない。距離も同じ。あとで Olivia だけ待ち時間が始まる
    frames, steps = ct_frames([(10000, True, True, []), (12050, True, False, [])], both_decided=False)
    steps = [{}] * len(frames)
    run_game(hist, ["Martin", "James", "Olivia"], frames, steps)
    assert "kill_shared" not in kinds(hist, "Olivia")
    assert ("tick 12050: 自分のキルの待ち時間が始まっていた。tick 9652 に Cafeteria で Martin をキルしていた"
            in lines(hist, "Olivia"))
    assert not any("Martin" in line for line in lines(hist, "James"))



# ── 投票の結果 ─────────────────────────────────────────────────────
def vote_game(hist, frames, inject_at=None, injected=None):
    """frames: [(tick, phase, Steve の ghost, 観測のイベント)]。inject_at の tick で、公式スクリプトと同じく
    各エージェントの state_builder._process_event に仮の投票の結果を直接渡す。"""
    names = ["Steve", "James", "Olivia"]
    seen = {n: [] for n in names}

    def sb(n):
        b = NS()
        b._process_event = lambda ev: seen[n].append(ev)
        return b
    agents = [NS(_last_mode=None, state_builder=sb(n)) for n in names]
    fr = []
    for t, phase, ghost, ev in frames:
        f = [state(t, CAFE, phase=phase, ghost=ghost), state(t, CAFE, phase=phase), state(t, CAFE, phase=phase)]
        f[1].event = ev
        fr.append(f)
    env = FakeEnv(fr)
    renv = RecordingEnv(env, hist, names=names, agents=agents,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9, meeting_event_grace_obs=1),
                        adapter_factory=FakeAdapter)
    for t, *_ in frames:
        renv.step([None] * 3)
        if t == inject_at:
            for a in agents:
                a.state_builder._process_event(NS(type="vote_result", message="(orchestration provisional)",
                                                  data=injected))
    renv.close()
    return renv, seen


def test_provisional_vote_result_from_state_builder(hist):
    data = {"ejected": "Steve", "ejected_role": "crewmate", "skipped": False,
            "source": "orchestration_tally", "authoritative": False}
    frames = [(100, 0, False, []), (200, 1, False, []), (300, 1, False, []),
              (400, 1, True, []), (600, 1, True, []), (700, 0, True, [])]
    renv, seen = vote_game(hist, frames, inject_at=300, injected=data)
    assert "tick 300: 会議1の投票の結果、Steve が追放された（クルーだった）" in lines(hist, "James")
    assert "tick 300: 会議1の投票の結果、自分が追放された" in lines(hist, "Steve")
    assert "self_dead" not in kinds(hist, "Steve")          # 追放はキルではない
    assert "kill_unresolved" not in [r["kind"] for r in hist.truth_records()]
    assert len(seen["James"]) == 1                          # 元の state_builder にも届いている
    assert kinds(hist, "James").count("vote_result") == 1   # 8人分届いても1回だけ


def test_server_vote_text_wins_over_provisional(hist):
    reveal = [{"type": "chat", "message": "James was an Imposter.", "tick": 300}]
    wrong = {"ejected": None, "skipped": True, "source": "orchestration_tally", "authoritative": False}
    frames = [(100, 0, False, []), (200, 1, False, []), (300, 1, False, reveal),
              (400, 1, False, []), (700, 0, False, [])]
    vote_game(hist, frames, inject_at=300, injected=wrong)
    ls = lines(hist, "Steve")
    assert "tick 300: 会議1の投票の結果、James が追放された（インポスターだった）" in ls
    assert not any("誰も追放されなかった" in line for line in ls)


def test_player_chat_is_not_a_vote_result(hist):
    chat = [{"type": "chat", "message": "<Steve> I think Michael was a Crewmate.", "tick": 300}]
    frames = [(100, 0, False, []), (200, 1, False, []), (300, 1, False, chat), (700, 0, False, [])]
    vote_game(hist, frames)
    assert "vote_result" not in kinds(hist, "Steve")


def test_corrected_vote_result(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE))
    r.observe(state(10, CAFE, phase=1, events=[("meeting_start", {"trigger": "emergency"})]))
    r.record_vote_result(20, None, None, True, "orchestration")
    r.record_vote_result(25, None, None, True, "server")           # 同じ結果は書かない
    r.record_vote_result(30, "James", "imposter", False, "server")  # 違う結果は訂正として書く
    r.close()
    assert lines(hist, "Steve")[-2:] == ["tick 20: 会議1の投票の結果、誰も追放されなかった",
                                         "tick 30: （訂正）会議1の投票の結果、James が追放された（インポスターだった）"]


def test_ejected_player_dead_notice_is_not_death(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, CAFE))
    r.observe(state(10, CAFE, phase=1, events=[("meeting_start", {"trigger": "emergency"})]))
    r.record_vote_result(20, "James", "imposter", False, "server")
    r.observe(state(30, CAFE, phase=1, events=[("player_died", {"player_name": "James"})]))
    r.close()
    assert "death_notice" not in kinds(hist, "Steve")


def test_vote_listener_is_called(hist):
    got = []
    reveal = [{"type": "chat", "message": "James was an Imposter.", "tick": 300}]
    frames = [(100, 0, False, []), (200, 1, False, []), (300, 1, False, reveal), (700, 0, False, [])]
    names = ["Steve", "James", "Olivia"]
    fr = []
    for t, phase, ghost, ev in frames:
        f = [state(t, CAFE, phase=phase), state(t, CAFE, phase=phase), state(t, CAFE, phase=phase)]
        f[1].event = ev
        fr.append(f)
    renv = RecordingEnv(FakeEnv(fr), hist, names=names, config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9),
                        adapter_factory=FakeAdapter)
    renv.add_vote_listener(got.append)
    renv.add_vote_listener(lambda v: 1 / 0)  # 知らせる先が失敗しても記録は止まらない
    for _ in frames:
        renv.step([None] * 3)
    assert [(v["ejected"], v["role"], v["skipped"]) for v in got] == [("James", "imposter", False)]


def _report_game(hist, frames):
    """通報の知らせ（reported_id）だけで会議が始まる試合。frames: (tick, phase, {名前: reported_id})"""
    names = ["Steve", "James", "Olivia"]
    ids = {"Steve": 1, "James": 2, "Olivia": 3}
    agents = [NS(env_adapter=NS(player_id_map=ids)) for _ in names]
    fr = []
    for t, phase, rep in frames:
        fr.append([state(t, ELEC if n == "Steve" else CAFE, phase=phase, reported_id=rep.get(n, 0)) for n in names])
    renv = RecordingEnv(FakeEnv(fr), hist, names=names, agents=agents,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    for _ in fr:
        renv.step([None] * 3)
    renv.close()


def test_report_from_reported_id_before_meeting(hist):
    # サーバーの「X reported Y's body!」が届かず、会議開始のイベントもない。通報者の reported_id だけが変わる
    _report_game(hist, [(100, 0, {}), (200, 0, {"Steve": 2}), (205, 1, {"Steve": 2}), (210, 1, {"Steve": 2}),
                        (215, 1, {"Steve": 2}), (220, 1, {"Steve": 2})])
    assert "tick 215: Electrical で James の死体を通報した" in lines(hist, "Steve")
    assert "tick 215: 会議1が始まった（自分が James の死体を通報）" in lines(hist, "Steve")
    assert "tick 215: 会議1が始まった（Steve が James の死体を通報）" in lines(hist, "Olivia")
    assert "report" not in kinds(hist, "Olivia")
    truth = [r for r in hist.truth_records() if r["kind"] == "report" and r["observer"] == "(system)"]
    assert len(truth) == 1 and truth[0]["data"]["reporter"] == "Steve" and truth[0]["data"]["source"] == "reported_id"


def test_report_from_reported_id_after_meeting_opened(hist):
    # reported_id が会議の始まりより遅れて届いたら、通報の行を書き足す。最初の観測の値は前の試合の残りかもしれないので使わない
    _report_game(hist, [(100, 0, {"Olivia": 1}), (200, 1, {"Olivia": 1}), (205, 1, {"Olivia": 1}),
                        (210, 1, {"Olivia": 1}), (300, 1, {"Olivia": 1, "Steve": 2}), (400, 1, {"Olivia": 1, "Steve": 2})])
    assert "tick 210: 会議1が始まった" in lines(hist, "Olivia")
    assert "tick 300: 会議1は Steve が James の死体を通報して始まった" in lines(hist, "Olivia")
    assert "tick 300: Electrical で James の死体を通報した" in lines(hist, "Steve")
    assert kinds(hist, "Steve").count("report") == 1


# ── 本物のモデルの試合（5試合目）で起きた場面 ──────────────────────────
COMMS = (122.0, 66.0, 65.0)
MEDBAY = (90.0, 66.0, 92.0)


def test_kill_before_meeting_when_ghost_arrives_late(hist):
    # James が Communications で Noah に近づいてキルの実行を決め、離れる。Noah のゴーストは会議の始まりに届く
    decision = {"tick": 5430, "killable": True, "target": "Noah", "policy": "text"}
    frames, steps = [], []
    for t, jpos, phase, noah_ghost in ((5400, (121.0, 66.0, 64.0), 0, False), (5430, (122.0, 66.0, 64.5), 0, False),
                                       (5600, CAFE, 0, False), (5950, CAFE, 0, False),
                                       (5969, CAFE, 1, True), (6000, CAFE, 1, True)):
        frames.append({"Noah": state(t, COMMS, phase=phase, ghost=noah_ghost),
                       "James": state(t, jpos, phase=phase), "Olivia": state(t, (90.0, 66.0, 30.0), phase=phase),
                       "Steve": state(t, ADMIN, phase=phase)})
        steps.append({"James": ("KILL", "Noah", None, decision if t == 5430 else None)})
    run_game(hist, ["Noah", "James", "Olivia", "Steve"], frames, steps)
    assert "tick 5969: tick 5430 ごろ、Communications で Noah をキルした" in lines(hist, "James")
    assert "self_ejected" not in kinds(hist, "Noah")
    assert "tick 5969: 会議の前に死亡していた（ゴーストになった）" in lines(hist, "Noah")
    md = (hist.system_dir() / "truth.md").read_text(encoding="utf-8")
    assert "| 5430 | James | Noah | Communications | キルの実行を決めていた |" in md


def test_kill_at_game_end_uses_positions_before_teleport(hist):
    # 次の観測で全員が待機場所へテレポートされ、Ethan がゴーストになる（試合の終わり）
    lobby = (90.0, 66.0, 30.0)
    frames = [
        {"Ethan": state(15450, MEDBAY), "Olivia": state(15450, (91.0, 66.0, 93.0)),
         "James": state(15450, STORAGE), "Steve": state(15450, ADMIN)},
        {"Ethan": state(15475, lobby, ghost=True), "Olivia": state(15475, lobby),
         "James": state(15475, lobby), "Steve": state(15475, lobby)},
    ]
    steps = [{"Olivia": ("KILL", "Ethan", None), "James": ("EXPLORE", None, None)}] * 2
    run_game(hist, ["Ethan", "Olivia", "James", "Steve"], frames, steps)
    assert kinds(hist, "Olivia").count("kill") == 1
    assert "tick 15475: Medbay で Ethan をキルした。周りに誰もいなかった" in lines(hist, "Olivia")
    assert "kill_unresolved" not in [r["kind"] for r in hist.truth_records()]


def test_ejected_player_late_ghost_is_not_a_kill(hist):
    # 投票で Jason が追放された。Jason のゴーストの知らせは、試合の終わりになってやっと届く
    names = ["Jason", "Olivia"]
    frames = [[state(100, CAFE, phase=1), state(100, (91.0, 66.0, 76.0), phase=1)],
              [state(200, CAFE), state(200, (91.0, 66.0, 76.0))],
              [state(300, CAFE, ghost=True), state(300, (91.0, 66.0, 76.0))]]
    agents = [NS(_last_mode=None, kill_module=NS(_current_target="Jason")), NS(_last_mode="KILL",
              kill_module=NS(_current_target="Jason"))]
    renv = RecordingEnv(FakeEnv(frames), hist, names=names, agents=agents,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    renv.step([None, None])
    renv._on_vote({"ejected": "Jason", "ejected_role": "crewmate", "skipped": False}, authoritative=True)
    renv.step([None, None])
    renv.step([None, None])
    renv.close()
    assert "kill" not in kinds(hist, "Olivia")
    assert "self_dead" not in kinds(hist, "Jason")
    assert "kill_unresolved" not in [r["kind"] for r in hist.truth_records()]


def test_history_log_is_one_line_per_event_with_place_and_kind(hist):
    decision = {"tick": 5430, "killable": True, "target": "Noah", "policy": "text"}
    frames, steps = [], []
    for t, jpos, phase, noah_ghost in ((5400, (121.0, 66.0, 64.0), 0, False), (5430, (122.0, 66.0, 64.5), 0, False),
                                       (5600, CAFE, 0, False), (5950, CAFE, 0, False),
                                       (5969, CAFE, 1, True), (6000, CAFE, 1, True)):
        frames.append({"Noah": state(t, COMMS, phase=phase, ghost=noah_ghost),
                       "James": state(t, jpos, phase=phase), "Steve": state(t, ADMIN, phase=phase)})
        steps.append({"James": ("KILL", "Noah", None, decision if t == 5430 else None)})
    run_game(hist, ["Noah", "James", "Steve"], frames, steps)
    text = (hist.agent_dir("James") / "history.log").read_text(encoding="utf-8")
    assert "|" not in text and not text.startswith("tick")   # 表でも見出しつきでもない、1行1件
    r = rows(hist, "James")
    assert (5969, "Communications", "キル", "tick 5430 ごろ、Communications で Noah をキルした") in r
    assert all(len(row) == 4 and row[1] and row[2] for row in r)
    assert (5969, "Communications", "死亡", "会議の前に死亡していた（ゴーストになった）") in rows(hist, "Noah")


def test_corpse_place_is_the_room_of_the_corpse(hist):
    # 5試合目：Steve が Admin を出た Hallway から、隣の O2 にある死体を見た。
    # 文には死体の場所（O2）、場所の列には自分のいた場所を書く（ほかの行と同じく、場所の列は自分の居場所）
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, ADMIN))
    for t in (5, 10, 15):
        r.observe(state(t, (104.0, 66.0, 62.0)))
    r.observe(state(20, (104.0, 66.0, 62.0), corpses=[(98.0, 66.0, 58.0)]))
    r.observe(state(25, (104.0, 66.0, 62.0), corpses=[(98.0, 66.0, 58.0)]))
    r.close()
    row = [x for x in rows(hist, "Steve") if x[2] == "死体"]
    assert row == [(20, "Admin の外の Hallway", "死体", "Admin の外の Hallway から、O2 に死体が見えた。近くに誰もいなかった")]
    assert [r for r in hist.read_jsonl(hist.system_dir("Steve") / "history.jsonl") if r["kind"] == "corpse"][0]["data"]["place"] == "O2"


def test_corpse_in_same_room_keeps_the_short_text(hist):
    r = rec("Steve", "crewmate", hist)
    r.observe(state(0, ELEC))
    r.observe(state(5, ELEC, corpses=[(119, 66, 96)]))
    r.observe(state(10, ELEC, corpses=[(119, 66, 96)]))
    r.close()
    assert (5, "Electrical", "死体", "Electrical で死体を見つけた。近くに誰もいなかった") in rows(hist, "Steve")


def test_vote_result_is_written_once_in_truth(hist):
    # 5試合目：正式な結果の文が何ステップも続けて届き、仮の結果も同じだった。truth にも1回だけ書く
    reveal = [{"type": "chat", "message": "Jason was a Crewmate.", "tick": 300}]
    same = {"ejected": "Jason", "ejected_role": "crewmate", "skipped": False,
            "source": "orchestration_tally", "authoritative": False}
    frames = [(100, 0, False, []), (200, 1, False, []), (300, 1, False, reveal), (320, 1, False, reveal),
              (340, 1, False, reveal), (600, 1, False, []), (700, 0, False, [])]
    renv, _ = vote_game(hist, frames, inject_at=300, injected=same)
    votes = [r for r in hist.truth_records() if r["observer"] == "(system)" and r["kind"].startswith("vote_result")]
    assert [(r["kind"], r["text"]) for r in votes] == [("vote_result", "投票の結果、Jason が追放された（crewmate）")]


def test_vote_result_correction_in_truth(hist):
    reveal = [{"type": "chat", "message": "James was an Imposter.", "tick": 300}]
    frames = [(100, 0, False, []), (200, 1, False, []), (300, 1, False, reveal), (400, 1, False, [])]
    renv, _ = vote_game(hist, frames)
    renv._on_vote({"ejected": "James", "ejected_role": "imposter", "skipped": False}, authoritative=True)  # 同じ
    renv._on_vote({"ejected": None, "skipped": True}, authoritative=True)                              # 違う
    votes = [(r["kind"], r["text"]) for r in hist.truth_records()
             if r["observer"] == "(system)" and r["kind"].startswith("vote")]
    assert votes == [("vote_result", "投票の結果、James が追放された（imposter）"),
                     ("vote_result_fix", "（訂正）投票の結果、誰も追放されなかった")]


# ── 探索のステップの長さ（step_stats） ─────────────────────────────
class CodeEnv:
    """step() が code_info も返す偽の環境。frames: [(観測のリスト, 各人のコードが動いているか)]"""

    def __init__(self, frames):
        self.frames = list(frames)

    def step(self, action):
        obs, running = self.frames.pop(0)
        return obs, [{"is_running": r} for r in running], None, False, None


def test_step_stats_finds_waiting_imposter(hist):
    from mineland.aria.recorder import step_stats
    from mineland.aria.recorder.env_wrapper import RecordingEnv as RE
    Act = lambda t, c="": NS(type=t, code=c)  # noqa: E731  mineland.Action（RESUME=0, NEW=1）
    names = ["Steve", "James"]
    frames = []
    # tick 100 に2人とも考える。James（インポスター）は Steve のいた所へ歩いて tick 200 で終わり、
    # Steve（クルー）はタスクを続けて tick 1000 に終わる。次に2人が考えるのは tick 1000
    for t in range(100, 1001, 100):
        steve = (90.0 + t / 100, 66.0, 75.0)
        james = (100.0, 66.0, 75.0) if t >= 200 else (110.0, 66.0, 75.0)
        # James はキルの待ち時間中（attack_ready 0）。待ちのうちタスク中の時間を数えるため、
        # tick 600〜1000 は doing_mission を立てておく
        frames.append(([state(t, steve), state(t, james, doing=600 <= t < 1000, attack_ready=0)], [t < 1000, t < 200]))
    frames.append(([state(1010, (100.0, 66.0, 75.0)), state(1010, (100.0, 66.0, 75.0))], [True, True]))
    agents = [NS(_last_mode=None), NS(_last_mode="KILL", planner=NS(_history=[]))]
    renv = RE(CodeEnv(frames), hist, names=names, agents=agents,
              config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    for i, t in enumerate(list(range(100, 1001, 100)) + [1010]):
        new = t in (100, 1000)
        if t == 100:
            agents[1].planner._history.append({"tick": 100, "mode": "KILL", "target": "Steve"})
        renv.step([Act(1, "go()") if new else Act(0), Act(1, "go()") if new else Act(0)])
    renv.close()
    tr = [json.loads(x) for x in (hist.system_dir("James") / "track.jsonl").read_text(encoding="utf-8").splitlines()]
    assert tr[0]["action"] == "new" and tr[1]["action"] == "resume" and tr[1]["running"] is False
    text = step_stats.analyze(hist.run_dir, show_steps=5)
    assert "code_info.is_running（正確）" in text
    assert "| imposter | 1 | 900 | 100 | 800 |" in text      # 100 tick で尾行を終え、800 tick 待たされた
    assert "| crewmate | 1 | 900 | 900 | 0 |" in text
    assert "待たされた時間（中央値）: 800 tick" in text
    assert "| imposter | 1 | 900 | 100 | 800 | 800 | 400 |" in text   # 待ちのうちタスク中は tick 600〜1000
    assert "キルの待ち時間中（attack_ready が 0）だった判断の割合: 100%" in text
    assert "| James | 100 | Steve |" in text and "| はい |" in text


def test_corpse_behind_wall_is_not_recorded(hist):
    # 観測の target_entities で in_sight でない死体（壁の向こう）は、記録係も見ていないことにする
    names = ["Steve"]
    fr = []
    for t, sight in ((100, False), (105, False), (110, False), (200, True), (205, True)):
        st = state(t, ELEC, corpses=[(119, 66, 96)])
        st.target_entities = [{"name": "armor_stand", "in_sight": sight}]
        fr.append([st])
    renv = RecordingEnv(FakeEnv(fr), hist, names=names,
                        config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    for _ in fr:
        renv.step([None])
    renv.close()
    rows_ = [r for r in rows(hist, "Steve") if r[2] == "死体"]
    assert [r[0] for r in rows_] == [200]


def test_raw_corpses_keep_in_sight_for_track():
    from mineland.aria.recorder.env_wrapper import _raw_corpses
    obs = {"target_entities": [{"name": "armor_stand", "position": {"x": 1.04, "y": 2, "z": 3}, "distance": 7.26,
                                "in_sight": False}, {"name": "Steve", "in_sight": True}]}
    assert _raw_corpses(obs) == [{"pos": [1.0, 2.0, 3.0], "dist": 7.3, "in_sight": False}]
    assert _raw_corpses({}) == []


# ── history.log：目撃と見失ったを1行にまとめる ─────────────────────────────

def test_md_merges_sighting_and_lost_into_one_row(hist):
    cfg = RecorderConfig(lost_after_ticks=20)
    r = rec("Steve", "crewmate", hist, cfg)
    r.observe(state(0, CAFE))
    r.observe(state(100, CAFE, [player("James", (92, 66, 70))]))
    r.observe(state(105, CAFE, [player("James", (101, 66, 66))]))
    r.observe(state(110, CAFE, [player("James", HALL)]))
    r.observe(state(120, CAFE))
    r.observe(state(130, CAFE))
    r.close()
    md = log_rows(hist, "Steve")
    assert ("100〜110", "Cafeteria", "目撃", "Cafeteria で James を見た。Cafeteria の外の Hallway の方へ移動していった") in md
    assert "見失った" not in [k for _, _, k, _ in md]
    assert kinds(hist, "Steve").count("lost") == 1      # history.jsonl は元の行のまま


def test_md_still_visible_and_plain_lost(hist):
    r = rec("Steve", "crewmate", hist, RecorderConfig(lost_after_ticks=20))
    r.observe(state(0, STORAGE))
    r.observe(state(100, STORAGE, [player("Noah", (116, 66, 81))]))
    assert log_rows(hist, "Steve")[-1] == ("100〜", "Storage", "目撃", "Storage で Noah を見た（まだ見えている）")
    r.observe(state(110, STORAGE, [player("Noah", (116, 66, 81))]))
    r.observe(state(140, STORAGE))
    r.close()
    assert ("100〜110", "Storage", "目撃", "Storage で Noah を見た") in log_rows(hist, "Steve")


def test_md_flicker_is_one_row():
    from mineland.aria.recorder.store import render_history
    seen = lambda t: {"tick": t, "kind": "seen", "place": "Storage", "text": "Storage で Noah を見た",
                      "data": {"players": ["Noah"], "room": "Storage"}}
    lost = lambda t, last: {"tick": t, "kind": "lost", "place": "Storage", "text": "Noah が見えなくなった（最後に見たのは Storage）",
                            "data": {"players": ["Noah"], "last_room": "Storage", "last_ticks": {"Noah": last}}}
    md = render_history([seen(100), lost(130, 110), seen(150), lost(220, 200), seen(400), lost(430, 410)])
    body = md.splitlines()
    assert body == ["100〜200 [Storage] 目撃：Storage で Noah を見た",   # 40 tick の見え隠れはつなぐ
                    "400〜410 [Storage] 目撃：Storage で Noah を見た"]  # 200 tick 空いたら別の目撃


def test_md_room_entry_row_gets_how_long_people_stayed_in_view():
    from mineland.aria.recorder.store import render_history
    recs = [{"tick": 10, "kind": "move", "place": "Cafeteria", "text": "Admin から Cafeteria に入った。Ethan と Olivia がいた",
             "data": {"room": "Cafeteria", "present": ["Ethan", "Olivia"]}},
            {"tick": 60, "kind": "lost", "place": "Cafeteria", "text": "Olivia が Cafeteria から Admin の方へ移動していった",
             "data": {"player": "Olivia", "first_tick": 10, "last_tick": 40}},
            {"tick": 70, "kind": "seen_end", "place": "Cafeteria", "text": "",
             "data": {"player": "Ethan", "last_tick": 55}}]
    body = render_history(recs).splitlines()
    assert body == ["10 [Cafeteria] 移動：Admin から Cafeteria に入った。Ethan と Olivia がいた"
                    "（Ethan は 55 まで見えていた／Olivia は 40 まで見えていた。Admin の方へ移動していった）"]


def test_md_lost_without_sighting_is_kept():
    from mineland.aria.recorder.store import render_history
    rec_ = {"tick": 60, "kind": "lost", "place": "Storage", "text": "Noah が見えなくなった（最後に見たのは Storage）",
            "data": {"players": ["Noah"], "last_room": "Storage"}}
    assert render_history([rec_]).splitlines() == [
        "60 [Storage] 見失った：Noah が見えなくなった（最後に見たのは Storage）"]


def test_self_move_ends_sighting_quietly(hist):
    # 自分が部屋を移ったせいで見えなくなった人は「見失った」と書かないが、目撃の行の終わりは残す
    r = rec("Steve", "crewmate", hist, RecorderConfig(lost_after_ticks=20))
    r.observe(state(0, CAFE))
    r.observe(state(100, CAFE, [player("Noah", (91, 66, 76))]))
    r.observe(state(105, HALL))
    for t in (110, 115, 120, 125, 130, 135, 140):
        r.observe(state(t, STORAGE))
    r.close()
    assert "lost" not in kinds(hist, "Steve")
    ends = [x for x in hist.read_jsonl(hist.system_dir("Steve") / "history.jsonl") if x["kind"] == SEEN_END]
    assert [(e["data"]["player"], e["data"]["last_tick"]) for e in ends] == [("Noah", 100)]
    assert ("100", "Cafeteria", "目撃", "Cafeteria で Noah を見た") in log_rows(hist, "Steve")


def emergency_game(hist, calls):
    names = ["Olivia", "Steve", "James"]

    def memory():
        return NS(add_module_entry=lambda module, entry: None)
    agents = [NS(_last_mode=None, kill_module=NS(_current_target=None), planner=NS(_history=[]), memory=memory()) for _ in names]
    ev = [("meeting_start", {"trigger": "emergency"})]
    frames = [[state(1000, HALL), state(1000, ADMIN), state(1000, ADMIN)],
              [state(1200, (88, 66, 76)), state(1200, ADMIN), state(1200, ADMIN)],
              [state(1210, CAFE, phase=1, events=ev) for _ in names]]
    env = RecordingEnv(FakeEnv(frames), hist, names=names, agents=agents,
                       config=RecorderConfig(start_wait_ticks=0, teleport_speed=1e9), adapter_factory=FakeAdapter)
    env.step([None] * 3)
    for n, entry in calls:
        agents[names.index(n)].memory.add_module_entry("emergency", entry)
    env.step([None] * 3)
    env.step([None] * 3)
    env.close()
    return {n: next(r for r in hist.read_jsonl(hist.system_dir(n) / "history.jsonl") if r["kind"] == "meeting_start") for n in names}


def test_history_says_who_opened_the_emergency_meeting(hist):
    why = "I saw James | near\nthe body"
    got = emergency_game(hist, [("Steve", {"tick": 1000, "action": "call", "reasoning": "other"}),
                                ("Olivia", {"tick": 1000, "action": "call", "reasoning": why}),
                                ("James", {"tick": 1000, "action": "skip", "reasoning": "no"})])
    # 2 人が開こうとしていたら、ボタンの近くにいた人。理由は本人だけ
    assert "自分が緊急会議を開いた" in got["Olivia"]["text"] and "I saw James / near the body" in got["Olivia"]["text"]
    for n in ("Steve", "James"):
        assert got[n]["text"] == "会議1が始まった（Olivia が緊急会議を開いた）"
        assert why not in str(got[n]) and "I saw" not in str(got[n])
    assert all(r["data"]["opener"] == "Olivia" and r["data"]["trigger"] == "emergency" for r in got.values())
    assert any("自分が緊急会議を開いた" in x for x in (hist.agent_dir("Olivia") / "history.log").read_text(encoding="utf-8").splitlines())


def test_unknown_opener_stays_plain(hist):
    got = emergency_game(hist, [])
    assert all(r["text"] == "会議1が始まった（緊急会議）" and "opener" not in r["data"] for r in got.values())
