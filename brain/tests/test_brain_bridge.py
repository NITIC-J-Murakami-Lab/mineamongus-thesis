"""試合側（mineland/aria/brain_meeting.py）と会議サーバー（偽物のモデル）を、本物の HTTP でつなぐテスト。

    cd brain && python -m pytest tests/test_brain_bridge.py -q      （deepagents 環境で）
"""

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

os.environ["BRAIN_FAKE"] = "1"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "brain"))
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

import meeting_server  # noqa: E402
from mineland.aria import brain_meeting as bm  # noqa: E402

PLAYERS = [("James", "imposter"), ("Steve", "crewmate"), ("Jason", "crewmate"), ("Olivia", "imposter")]


class Adapter:
    @staticmethod
    def build_chat_js(text):
        return f"CHAT:{text}"

    @staticmethod
    def build_vote_js(target, player_id_map):
        return f"VOTE:{target}"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server():
    meeting_server.FAKE = True
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(meeting_server.app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(timeout=5)


def llm(temp):
    return NS(model_name="gpt-4.1-mini", openai_api_base=None, temperature=temp, reasoning_effort=None, extra_body=None)


def aria(name, role):
    """Aria の会議・投票モジュールの代わり（元のモジュールが呼ばれたら印を返す）"""
    mm = NS(bot_name=name, role=role, _chain=NS(first=llm(0.7)), _speech_count=0,
            run=lambda sb, mem, v=False: {"code": f"ORIGINAL_MEETING:{name}"})
    vm = NS(bot_name=name, role=role, _chain=NS(first=llm(0.2)), player_id_map={}, _has_voted=False,
            _last_vote_target=None, run=lambda gs, sb, mem, v=False: {"code": f"ORIGINAL_VOTE:{name}"})
    return NS(bot_name=name, role=role, meeting_module=mm, vote_module=vm)


def builder(meeting=1, log=()):
    alive = [n for n, _ in PLAYERS]
    return NS(can_talk=True, _meeting_count=meeting, chat_log=[], speech_counts={},
              meeting_log=["(SERVER) Steve reported Noah's body!"] + list(log),
              get_tick=lambda: 5000, alive_player_names=lambda: list(alive), get_dead_player_names=lambda: ["Noah"],
              current_meeting_reporter="Steve", current_meeting_victim="Noah")


def memory():
    m = NS(entries=[])
    m.add_module_entry = lambda module, entry: m.entries.append((module, entry))
    return m


@pytest.fixture
def game(server, tmp_path):
    meeting_server.GAMES.clear()
    root = tmp_path / "history"
    agents = [aria(n, r) for n, r in PLAYERS]
    bridge = bm.install_brain(agents, server, "g1", str(root), adapter=Adapter)
    return agents, bridge, root


def test_install_replaces_modules_and_passes_model(game):
    agents, bridge, root = game
    assert bridge is not None
    assert all(isinstance(a.meeting_module, bm.BrainMeetingModule) for a in agents)
    assert all(isinstance(a.vote_module, bm.BrainVoteModule) for a in agents)
    g = meeting_server.GAMES["g1"]
    assert g.model.name == "gpt-4.1-mini" and g.model.temperature == 0.7  # Aria の会議用の LLM と同じ


def test_speak_through_server(game):
    agents, bridge, root = game
    sb, mem = builder(log=["<Steve> Noah を見つけた"]), memory()
    res = agents[0].meeting_module.run(sb, mem)  # James
    assert res["code"] == "CHAT:James です。記録を確かめた（偽物のモデルの発言）"
    assert agents[0].meeting_module._speech_count == 1
    assert sb.chat_log[-1].startswith("James: ") and mem.entries[0][0] == "meeting"
    mt = (root / "agents" / "James" / "meetings.log").read_text(encoding="utf-8")
    assert "会議1 #1 Steve：Noah を見つけた" in mt     # 本人の記録はターンの初めの時点
    master = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    assert "会議1 #2 James：James です" in master        # 正本には今の発言も入っている
    t = json.loads((root / "system" / "brain" / "James.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "1. Steve：Noah を見つけた" in t["prompt"]


def test_vote_through_server_once_per_meeting(game):
    agents, bridge, root = game
    vm = agents[1].vote_module  # Steve
    gs = NS(alive_votable_players=["James", "Jason", "Olivia"])
    assert vm.run(gs, builder(), memory())["code"] == "VOTE:skip"
    assert vm._has_voted and vm._last_vote_target == "skip"
    assert vm.run(gs, builder(), memory()) is None          # 同じ会議では1回だけ
    assert vm.run(gs, builder(meeting=2), memory())["code"] == "VOTE:skip"  # 次の会議ではまた投票する


def test_vote_result_goes_to_meeting_record(game):
    agents, bridge, root = game
    agents[1].meeting_module.run(builder(), memory())
    bridge.on_vote({"ejected": "James", "role": "imposter", "skipped": False})
    mt = (root / "agents" / "Steve" / "meetings.log").read_text(encoding="utf-8")
    assert "会議1 結果：James が追放された（インポスターだった）" in mt
    st = bridge.state_for("Steve", builder())
    assert st["ejected"] == {"James": "imposter"} and "James" not in st["alive"]


def test_fallback_to_aria_when_server_fails(game):
    agents, bridge, root = game
    bridge.client.url = "http://127.0.0.1:9"  # つながらない
    assert agents[2].meeting_module.run(builder(), memory())["code"] == "ORIGINAL_MEETING:Jason"
    gs = NS(alive_votable_players=["James", "Steve", "Olivia"])
    assert agents[2].vote_module.run(gs, builder(), memory())["code"] == "ORIGINAL_VOTE:Jason"
    assert bridge.fallbacks == 2
    assert bridge.fallback_kinds == {"speak": 1, "vote": 1, "floor": 0}   # 試合の result.json の brain に残す


def test_no_server_keeps_aria(tmp_path):
    agents = [aria(n, r) for n, r in PLAYERS]
    assert bm.install_brain(agents, "http://127.0.0.1:9", "g2", str(tmp_path)) is None
    assert not isinstance(agents[0].meeting_module, bm.BrainMeetingModule)


def test_chat_helpers():
    assert bm.chat_from(NS(meeting_log=["(SERVER) x", "<Steve> やあ", "<James>   ", "Steve: own line"])) == \
        [{"speaker": "Steve", "message": "やあ"}]
    assert bm.clean_chat("あ\nい\\う") == "あ い う"
    assert bm.clean_chat("あ" * 400) == "あ" * 400                       # 切るのは極端に長いときだけ
    assert len(bm.clean_chat("あ" * 1000)) == bm.CHAT_HARD_MAX


def test_chat_from_drops_server_lines_and_doubled_notices():
    # 5試合目の meetings.md：チャットの知らせが2重に届き、サーバーの文も混ざっていた
    log = ["<Steve> O2 で死体を見た", "<Steve> O2 で死体を見た", "<SERVER> [DEAD]: Michael",
           "<Server> Set [meeting_timer] to 120", "<James> Admin にいた", "<James> Admin にいた"]
    assert bm.chat_from(NS(meeting_log=log), ["Steve", "James"]) == [
        {"speaker": "Steve", "message": "O2 で死体を見た"}, {"speaker": "James", "message": "Admin にいた"}]


def test_long_speech_is_split_and_joined_back():
    text = "".join(f"tick {4500 + i} に Security で Olivia と Steve を見た。" for i in range(12))  # 約 500 文字
    parts = bm.split_chat(text)
    assert len(parts) >= 2 and all(len(p) <= bm.CHAT_MAX_CHARS for p in parts) and "".join(parts) == text
    assert parts[0].endswith("。")
    js = bm.chat_js(NS(build_chat_js=lambda t: "ONE"), text)
    assert js.count("bot.chat(") == len(parts) and "waitForTicks" in js
    assert bm.chat_js(NS(build_chat_js=lambda t: "ONE"), "短い") == "ONE"
    # 分けて流した分は、チャットの記録では1つの発言に戻る（2重の知らせが混ざっても）
    log = [f"<Jason> {parts[0]}", f"<Jason> {parts[0]}"] + [f"<Jason> {p}" for p in parts[1:]]
    assert bm.chat_from(NS(meeting_log=log), ["Jason"]) == [{"speaker": "Jason", "message": text}]


def test_fallback_when_server_turn_fails(game):
    agents, bridge, root = game
    # 会議サーバーの中でエラー（API キーがないなど）で、発言も票も決まらなかった
    bridge.client.speak = lambda st: {"message": "", "error": "AuthenticationError: no api key", "calls": 1}
    bridge.client.vote = lambda st: {"vote": "skip", "reason": "", "error": "AuthenticationError: no api key"}
    assert agents[3].meeting_module.run(builder(), memory())["code"] == "ORIGINAL_MEETING:Olivia"
    gs = NS(alive_votable_players=["James", "Steve", "Jason"])
    assert agents[3].vote_module.run(gs, builder(), memory())["code"] == "ORIGINAL_VOTE:Olivia"
    assert bridge.fallbacks == 2


# ── 挙手制（--floor bid） ──────────────────────────────────
@pytest.fixture
def floor_game(server, tmp_path):
    meeting_server.GAMES.clear()
    root = tmp_path / "history"
    agents = [aria(n, r) for n, r in PLAYERS]
    bridge = bm.install_brain(agents, server, "g3", str(root), adapter=Adapter,
                              options={"floor": "bid", "floor_max_total": 6})
    return agents, bridge, root


def test_floor_picks_speaker_and_their_module_uses_the_speech(floor_game):
    agents, bridge, root = floor_game
    by_name = {a.bot_name: a for a in agents}
    log, spoken = [], []
    for _ in range(10):
        r = bridge.floor_next(builder(log=log), "James")
        assert r is not None
        if r["done"]:
            break
        who = r["speaker"]
        sb, mem = builder(log=log), memory()
        res = by_name[who].meeting_module.run(sb, mem)   # 試合側：選ばれた人のボットにチャットさせる
        assert res["code"] == "CHAT:" + r["message"]     # 会議サーバーが作った発言をそのまま使う（もう一度聞かない）
        assert who not in bridge.prefetched
        log.append(f"<{who}> {r['message']}")
        spoken.append(who)
    assert r["done"] and spoken[0] == "Steve" and len(spoken) <= 6
    master = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    assert master.count(" James：James です") == spoken.count("James")   # 発言は1回ずつ記録されている


def test_floor_falls_back_when_server_is_gone(floor_game):
    agents, bridge, root = floor_game
    bridge.client.url = "http://127.0.0.1:9"
    assert bridge.floor_next(builder(), "James") is None
    assert bridge.fallbacks == 1 and bridge.fallback_kinds["floor"] == 1


# ── 自由発言（--floor free） ─────────────────────────────────
def test_free_poll_returns_speeches_until_done(server, tmp_path):
    import time
    meeting_server.GAMES.clear()
    root = tmp_path / "history"
    agents = [aria(n, r) for n, r in PLAYERS]
    bridge = bm.install_brain(agents, server, "g4", str(root), adapter=Adapter,
                              options={"floor": "free", "free_time": 20, "free_cooldown": 1})
    log, tick, r = [], 5000, None
    for _ in range(300):
        sb = builder(log=log)
        sb.get_tick = lambda t=tick: t
        r = bridge.free_poll(sb, "James")
        assert r is not None
        if r.get("preparing") and not r["done"]:
            time.sleep(0.05)   # 会議の始めの準備が終わるまで、時計を進めない
            continue
        for m in r["messages"]:
            assert m["speaker"] in bridge.players
            log.append(f"<{m['speaker']}> {m['message']}")   # 試合側がチャットに流したつもり
        if r["done"]:
            break
        tick += 10
        time.sleep(0.02)
    assert r["done"] and r["reason"]
    bridge.client.url = "http://127.0.0.1:9"
    assert bridge.free_poll(builder(), "James") is None and bridge.fallbacks == 1


# ── 質疑型（--floor qa） ─────────────────────────────────
def test_qa_poll_returns_speeches_until_done(server, tmp_path):
    meeting_server.GAMES.clear()
    root = tmp_path / "history"
    agents = [aria(n, r) for n, r in PLAYERS]
    bridge = bm.install_brain(agents, server, "g5", str(root), adapter=Adapter, options={"floor": "qa"})
    log, r = [], None
    for _ in range(60):
        r = bridge.qa_poll(builder(log=log), "James")
        log += [f"<{m['speaker']}> {m['message']}" for m in r["messages"]]
        if r["done"]:
            break
    assert r["done"] and "総括" in r["reason"] and len(log) >= 8
    assert not bridge.prefetched                       # 会議モジュールは通さない
    master = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    assert sum(" #" in x for x in master.splitlines()) == len(log)      # 続けて話した分も 1 件ずつ残る
    bridge.client.url = "http://127.0.0.1:9"
    assert bridge.qa_poll(builder(), "James") is None and bridge.fallbacks == 1


# ── 人間がまざる（--human-name） ─────────────────────────────
def test_human_player_is_heard_but_not_played(server, tmp_path):
    import time
    meeting_server.GAMES.clear()
    root = tmp_path / "history"
    agents = [aria(n, r) for n, r in PLAYERS if n != "Steve"]
    bridge = bm.install_brain(agents, server, "gh", str(root), adapter=Adapter, humans=[{"name": "Steve", "role": "crewmate"}],
                              options={"floor": "free", "free_time": 20, "free_cooldown": 1})
    g = meeting_server.GAMES["gh"]
    assert g.opts.humans == ["Steve"] and g.roles["Steve"] == "crewmate"
    assert "Steve" in bridge.players                    # 人間の発言もチャットから拾う
    log, tick, r, spoke = ["<Steve> 私は Reactor にいて、Jason を見た"], 5000, None, []
    for _ in range(300):
        sb = builder(log=log)
        sb.get_tick = lambda t=tick: t
        r = bridge.free_poll(sb, "James")
        if r.get("preparing") and not r["done"]:
            time.sleep(0.05)   # 会議の始めの準備が終わるまで、時計を進めない
            continue
        for m in r["messages"]:
            spoke.append(m["speaker"])
            log.append(f"<{m['speaker']}> {m['message']}")
        if r["done"]:
            break
        tick += 10
        time.sleep(0.02)
    assert r["done"] and spoke and "Steve" not in spoke   # 会議サーバーは人間の代わりに話さない
    master = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    assert "Steve：私は Reactor にいて、Jason を見た" in master
    t = root / "agents" / "Steve" / "trust.jsonl"
    assert not t.exists() or not t.read_text(encoding="utf-8").strip()   # 人間には信頼度も聞かない
    # 人間の番として speak・vote を頼まれても断る
    st = bridge.state_for("Steve", builder())
    with pytest.raises(Exception):
        bridge.client.speak(st)
