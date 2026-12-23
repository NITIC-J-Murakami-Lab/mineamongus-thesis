"""会議サーバー（brain/meeting_server.py）のテスト。偽物のモデルで、HTTP 越しに会議を回す（API なし）。

    cd brain && python -m pytest tests/test_meeting_server.py -q      （deepagents 環境で）
"""

import json
import time
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

os.environ["BRAIN_FAKE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import meeting_server  # noqa: E402

PLAYERS = [("James", "imposter"), ("Steve", "crewmate"), ("Jason", "crewmate"), ("Olivia", "imposter"),
           ("Noah", "crewmate")]
HISTORY = {
    "Steve": "tick 521: ゲームが始まった。Cafeteria にいた\ntick 4000: Storage から Admin に入った。James がいた\n",
    "James": "tick 521: ゲームが始まった。Cafeteria にいた\ntick 4800: Electrical で Noah をキルした。周りに誰もいなかった\n",
}


@pytest.fixture
def game(tmp_path):
    meeting_server.GAMES.clear()
    root = tmp_path / "history"
    for n, _ in PLAYERS:  # 記録係が書いたフォルダのつもり
        d = root / "agents" / n
        d.mkdir(parents=True)
        (d / "history.log").write_text(HISTORY.get(n, "tick 521: ゲームが始まった。Cafeteria にいた\n"), encoding="utf-8")
    client = TestClient(meeting_server.app)
    r = client.post("/game/start", json={
        "run_id": "t1", "history_root": str(root),
        "players": [{"name": n, "role": r} for n, r in PLAYERS],
        "model": {"provider": "openai", "name": "gpt-4.1-mini", "temperature": 0.3},
    })
    assert r.status_code == 200
    return client, root


def state(agent, chat=(), meeting=1, **kw):
    base = {"run_id": "t1", "agent": agent, "meeting": meeting, "tick": 5000,
            "alive": ["James", "Steve", "Jason", "Olivia"], "dead": ["Noah"],
            "reporter": "Steve", "body": "Noah", "body_room": "Electrical",
            "chat": [{"speaker": s, "message": m} for s, m in chat]}
    base.update(kw)
    return base


def turns(root, name):
    p = root / "system" / "brain" / f"{name}.jsonl"
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]


def test_prompt_version_is_recorded(game):
    _, root = game
    rec = json.loads((root / "system" / "brain" / "prompts.json").read_text(encoding="utf-8"))
    assert rec["version"] == meeting_server.core.prompts_hash()
    assert "meeting/crewmate.poml" in rec["files"]


def test_speak_reads_own_folder_and_cannot_rewrite_history(game):
    client, root = game
    r = client.post("/meeting/speak", json=state("Steve"))
    assert r.status_code == 200
    body = r.json()
    assert body["message"] == "Steve です。記録を確かめた（偽物のモデルの発言）"
    assert body["error"] is None
    d = root / "agents" / "Steve"
    # 記録係の history.log は書き換えられていない
    assert (d / "history.log").read_text(encoding="utf-8") == HISTORY["Steve"]
    # 会議の記録はサーバーが書く
    assert (d / "meetings.log").read_text(encoding="utf-8").startswith(
        "会議1（tick 5000 開始。Steve が Electrical で Noah の死体を通報）")
    # 信頼度：会議の始め（全員）と、speak のとき（信頼度のない speak はエラーになり、出し直す）
    recs = [json.loads(x) for x in (d / "trust.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["when"] for r in recs] == ["meeting_start", "speak"]
    assert recs[1]["meeting"] == 1 and recs[1]["trust"]["James"] == 30 and recs[1]["reasons"]["James"] == "偽物の理由"
    assert "Steve" not in recs[1]["trust"] and set(recs[1]["trust"]) == set(recs[0]["trust"])
    assert "\nJames 30（" in (d / "trust.txt").read_text(encoding="utf-8")
    bad = [s for s in turns(root, "Steve")[0]["steps"] if s.get("tool") == "speak"][0]
    assert bad["result"].startswith("エラー：") and "信頼度がない" in bad["result"]
    # 各ターンの中身はエージェントに見えない場所に残る
    t = turns(root, "Steve")[0]
    write_try = [s for s in t["steps"] if s.get("tool") == "write_file"][0]
    assert write_try["result"].startswith("Error: write_file is not a valid tool")   # 書くツールは渡していない
    assert t["speech"] == body["message"]
    assert "（まだ誰も発言していない）" in t["prompt"]
    assert not (d / "players").exists() and (d / "map.txt").exists()


def test_chat_is_shared_and_new_speeches_are_notified(game):
    client, root = game
    steve = client.post("/meeting/speak", json=state("Steve")).json()["message"]
    # 試合側のチャットに Steve の発言が届いた状態で James の番
    client.post("/meeting/speak", json=state("James", chat=[("Steve", steve)]))
    mt = (root / "agents" / "James" / "meetings.log").read_text(encoding="utf-8")
    assert f"会議1 #1 Steve：{steve}" in mt
    assert "1. Steve：" in turns(root, "James")[0]["prompt"]
    # Steve の2回目の番。前に話してから James が話したことが知らされ、変わっていないファイルは読み直さない
    james = turns(root, "James")[0]["speech"]
    client.post("/meeting/speak", json=state("Steve", chat=[("Steve", steve), ("James", james)]))
    t2 = turns(root, "Steve")[1]
    assert "Steve）の2回目の番" in t2["prompt"] and "2. James：" in t2["prompt"]
    reads = [s["result"] for s in t2["steps"] if s.get("tool") == "read_file"]
    assert any("前に読んだときから変わっていない" in x for x in reads)


def test_speech_not_yet_in_game_chat_is_kept(game):
    client, root = game
    steve = client.post("/meeting/speak", json=state("Steve")).json()["message"]
    # 試合側のチャットにまだ Steve の発言が届いていなくても、会議の記録には残っている
    client.post("/meeting/speak", json=state("Jason", chat=[]))
    assert f" Steve：{steve}" in (root / "agents" / "Jason" / "meetings.log").read_text(encoding="utf-8")


def test_votes_at_the_same_time(game):
    client, root = game
    voters = ["James", "Steve", "Jason", "Olivia"]
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(lambda n: client.post("/meeting/vote", json=state(n)).json(), voters))
    assert [r["vote"] for r in res] == ["skip"] * 4
    assert all(r["error"] is None for r in res)
    # 会議の始めの信頼度は、同時に来ても1回だけ。投票のときの信頼度も残る
    whens = [json.loads(x)["when"] for x in (root / "agents" / "James" / "trust.jsonl").read_text(encoding="utf-8").splitlines()]
    assert whens == ["meeting_start", "vote"]
    james = [json.loads(x) for x in (root / "agents" / "James" / "trust.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(r["trust"]["Olivia"] == 100 for r in james)   # インポスターの相方は 100 のまま


def test_result_and_second_meeting(game):
    client, root = game
    client.post("/meeting/speak", json=state("Steve"))
    assert client.post("/meeting/result", json={"run_id": "t1", "text": "誰も追放されなかった"}).status_code == 200
    client.post("/meeting/speak", json=state("Steve", meeting=2, reporter="Jason", body="Olivia",
                                             body_room="Admin", chat=[]))
    mt = (root / "agents" / "Steve" / "meetings.log").read_text(encoding="utf-8")
    assert "会議1 結果：誰も追放されなかった" in mt
    assert "会議2（tick 5000 開始。Jason が Admin で Olivia の死体を通報）" in mt
    # 前の会議の会話も覚えている（keep_history）
    assert "会議2・あなた（Steve）の1回目の番" in turns(root, "Steve")[1]["prompt"]


def test_unknown_game_and_auto_start(game, tmp_path):
    client, root = game
    assert client.post("/meeting/speak", json=state("Steve", run_id="nope")).status_code == 404
    r = client.post("/meeting/speak", json=state("Steve", run_id="t2", history_root=str(tmp_path / "h2"),
                                                  players=[{"name": n, "role": r} for n, r in PLAYERS]))
    assert r.status_code == 200 and r.json()["message"]
    assert client.post("/meeting/speak", json=state("Nobody")).status_code == 400


def test_meetings_md_has_only_player_speeches_once(game):
    # 5試合目：チャットの知らせが2重に届き、サーバーの文が混ざり、長い発言が分けて流れていた
    client, root = game
    long = "".join(f"tick {4500 + i} に Security で Olivia と Steve を見た。" for i in range(12))
    half = len(long) // 2
    chat = [("Steve", "O2 で死体を見た"), ("Steve", "O2 で死体を見た"), ("SERVER", "[DEAD]: Noah"),
            ("Server", "Set [meeting_timer] to 120"), ("James", long[:half]), ("James", long[:half]),
            ("James", long[half:])]
    client.post("/meeting/speak", json=state("Jason", chat=chat))
    md = (root / "agents" / "Jason" / "meetings.log").read_text(encoding="utf-8")
    assert md.count("O2 で死体を見た") == 1
    assert "SERVER" not in md and "meeting_timer" not in md
    assert f"会議1 #2 James：{long}" in md


def test_long_speech_is_recorded_once_after_it_reaches_the_chat(game):
    client, root = game
    steve = client.post("/meeting/speak", json=state("Steve")).json()["message"]
    # 試合側では、分けて流した発言が届く（区切りの空白は消えることがある）
    parts = [steve[: len(steve) // 2].rstrip(), steve[len(steve) // 2:].lstrip()]
    client.post("/meeting/speak", json=state("Jason", chat=[("Steve", p) for p in parts]))
    md = (root / "agents" / "Jason" / "meetings.log").read_text(encoding="utf-8")
    assert md.count(" Steve：") == 1


def test_extremely_long_speech_is_cut():
    assert meeting_server.cap_speech("あ" * 300) == "あ" * 300
    assert len(meeting_server.cap_speech("あ" * 1000)) == meeting_server.SPEECH_HARD_MAX


# ── 挙手制（/meeting/floor） ─────────────────────────────────
@pytest.fixture
def floor_game(game):
    client, root = game
    r = client.post("/game/start", json={
        "run_id": "t1", "history_root": str(root),
        "players": [{"name": n, "role": r} for n, r in PLAYERS],
        "options": {"floor": "bid", "floor_max_total": 8, "floor_max_per_player": 3},
    })
    assert r.status_code == 200
    return client, root


def test_floor_first_round_then_bids_until_done(floor_game):
    client, root = floor_game
    alive = ["James", "Steve", "Jason", "Olivia"]
    chat, speakers, rounds = [], [], []
    for _ in range(20):
        r = client.post("/meeting/floor", json=state("", chat=chat, alive=alive)).json()
        if r["done"]:
            break
        speakers.append(r["speaker"])
        rounds.append(r["reason"])
        chat.append((r["speaker"], r["message"]))  # 試合側がチャットに流したつもり
    assert r["done"] and r["reason"]
    # 最初の一巡：通報者（Steve）が先、全員が1回ずつ
    assert speakers[0] == "Steve" and sorted(speakers[:4]) == sorted(alive) and rounds[:4] == ["最初の一巡"] * 4
    assert len(speakers) <= 8 and all(speakers.count(p) <= 3 for p in alive)
    # 挙手の記録と、会議の記録の指名
    floor = [json.loads(x) for x in (root / "system" / "brain" / "floor.jsonl").read_text(encoding="utf-8").splitlines()]
    assert floor and set(floor[0]["bids"]) <= set(alive)
    md = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    assert "を指名した" in md
    t = turns(root, "Steve")[0]
    assert "最初の一巡" in t["prompt"] and t["nominated"]


def test_floor_bid_turn_prompt_says_chosen_and_nominated(floor_game):
    client, root = floor_game
    alive = ["James", "Steve", "Jason", "Olivia"]
    chat, last_nom = [], None
    for _ in range(4):  # 最初の一巡
        r = client.post("/meeting/floor", json=state("", chat=chat, alive=alive)).json()
        chat.append((r["speaker"], r["message"]))
        last_nom = r["nominated"]
    r = client.post("/meeting/floor", json=state("", chat=chat, alive=alive)).json()
    if r["done"]:
        return  # 偽物の挙手で、話したい人がいなかった
    assert r["reason"] in ("挙手", "最後の確認で挙手") and set(r["bids"]) == set(alive)
    assert r["scores"][last_nom] == r["bids"][last_nom]["want"] + 3.0 - (3.0 if last_nom == chat[-1][0] else 0)
    prompt = turns(root, r["speaker"])[-1]["prompt"]
    assert "次に話す人に選ばれた" in prompt
    assert ("を指名していた" in prompt) == (r["speaker"] == last_nom)


def test_floor_last_call_before_ending(game, monkeypatch):
    """誰も手を挙げなかったら、すぐには終えず「最後の確認」でもう一度だけ聞く。記録も添える"""
    client, root = game
    client.post("/game/start", json={
        "run_id": "t1", "history_root": str(root), "players": [{"name": n, "role": r} for n, r in PLAYERS],
        "options": {"floor": "bid", "floor_max_total": 8, "floor_max_per_player": 3, "floor_nominate_bonus": 0},
    })
    (root / "agents" / "Jason" / "history.log").write_text(
        "3321 [Storage] 目撃：Storage にいる Noah を見た\n",
        encoding="utf-8")
    seen = []

    def fake_bid(model, system, user):
        last = "最後の確認" in system
        seen.append((last, user))
        name = system.split("あなたは Among Us の")[1].split("。")[0]
        want = 7 if (last and "Jason" in name and sum(1 for l, _ in seen if l) <= 4) else 0
        return want, "テスト", 0.0

    monkeypatch.setattr(meeting_server.core, "ask_bid", fake_bid)
    alive = ["James", "Steve", "Jason", "Olivia"]
    chat = []
    for _ in range(4):  # 最初の一巡
        r = client.post("/meeting/floor", json=state("", chat=chat, alive=alive)).json()
        chat.append((r["speaker"], r["message"]))
    r = client.post("/meeting/floor", json=state("", chat=chat, alive=alive)).json()
    assert not r["done"] and r["speaker"] == "Jason" and r["reason"] == "最後の確認で挙手"
    assert "議論を終える前の最後の確認" in turns(root, "Jason")[-1]["prompt"]
    assert any("Storage にいる Noah を見た" in u for _, u in seen)       # 自分の記録を見て手を挙げられる
    chat.append((r["speaker"], r["message"]))
    r = client.post("/meeting/floor", json=state("", chat=chat, alive=alive)).json()
    assert r["done"]                                                   # 最後の確認でも誰も挙げなければ終える
    floor = [json.loads(x) for x in (root / "system" / "brain" / "floor.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [f["last_call"] for f in floor] == [False, True, False, True]


def test_order_mode_speak_has_no_nominate(game):
    client, root = game
    client.post("/meeting/speak", json=state("Steve"))
    md = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    assert "を指名した" not in md


# ── 自由発言（/meeting/free） ─────────────────────────────────
import threading  # noqa: E402
import time  # noqa: E402

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402


def free_game(game, **opts):
    client, root = game
    r = client.post("/game/start", json={
        "run_id": "t1", "history_root": str(root),
        "players": [{"name": n, "role": r} for n, r in PLAYERS],
        "options": dict({"floor": "free", "free_time": 10, "free_cooldown": 1}, **opts),
    })
    assert r.status_code == 200
    return client, root


def want(monkeypatch, fn):
    monkeypatch.setattr(meeting_server.FakeBidModel, "invoke",
                        lambda self, msgs: AIMessage(content=json.dumps({"want": fn(self.name), "reason": "テスト"})))


def run_free(client, alive, tick=5000, step=5, polls=400, chat=None, on_poll=None):
    """試合側のつもり：毎 step 聞きに行き、返ってきた発言をチャットに流す"""
    chat = chat if chat is not None else []
    got = []
    r = None
    n = 0
    t_end = time.time() + 60
    while n < polls:
        r = client.post("/meeting/free", json=state("", chat=chat, alive=alive, tick=tick)).json()
        if r.get("preparing") and not r["done"] and time.time() < t_end:
            time.sleep(0.05)   # 会議の始めの準備（信頼度の見直し・プロンプトの展開）が終わるまで、時計を進めない
            continue
        n += 1
        for m in r["messages"]:
            chat.append((m["speaker"], m["message"]))
            got.append((tick, m["speaker"]))
        if r["done"]:
            break
        if on_poll:
            on_poll(tick, chat)
        tick += step
        time.sleep(0.02)
    return r, got, tick


def free_recs(root):
    p = root / "system" / "brain" / "free.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


ALIVE = ["James", "Steve", "Jason", "Olivia"]


def test_free_ends_on_time_and_keeps_cooldown(game, monkeypatch):
    client, root = free_game(game)
    want(monkeypatch, lambda n: 9)
    r, got, tick = run_free(client, ALIVE)
    assert r["done"] and r["reason"] == "時間切れ" and tick >= 5000 + 200
    assert len(got) >= 4 and {w for _, w in got} == set(ALIVE)
    speaks = [x for x in free_recs(root) if x["act"] == "speak"]
    for p in ALIVE:
        ts = [x["tick"] for x in speaks if x["who"] == p]
        assert all(b - a >= 20 for a, b in zip(ts, ts[1:])), (p, ts)   # クールダウン 1 秒 = 20 tick
    assert all(x["tick"] < 5000 + 200 for x in speaks)                   # 時間切れの後の発言は流さない
    md = (root / "system" / "brain" / "meetings_master.md").read_text(encoding="utf-8")
    # 偽物のモデルは毎回同じ文なので、同じ人が続けて話すと1つにまとまることがある
    assert all(f" {p}：{p} です。" in md for p in ALIVE) and md.count("偽物のモデルの発言") <= len(got)


def test_free_ends_early_when_everyone_is_quiet(game, monkeypatch):
    client, root = free_game(game)
    want(monkeypatch, lambda n: 0)
    r, got, tick = run_free(client, ALIVE)
    assert r["done"] and r["reason"] == "全員が今は言うことがないと決めた" and got == [] and tick < 5000 + 200
    assert sorted(x["who"] for x in free_recs(root) if x["act"] == "pass") == sorted(ALIVE)


def test_free_drops_speech_that_went_stale(game, monkeypatch):
    client, root = free_game(game, free_time=30)
    want(monkeypatch, lambda n: 9 if n == "James" else 0)
    gate = threading.Event()
    calls = []
    orig = meeting_server.run_turn

    def slow_turn(g, name, st, phase, head=None, commit=True):
        calls.append(name)
        if len(calls) == 1:
            gate.wait(5)         # 1回目の発言を作っている間に、ほかの人が 2 回話す
        return orig(g, name, st, phase, head=head, commit=commit)
    monkeypatch.setattr(meeting_server, "run_turn", slow_turn)

    injected = []

    def others_talk(tick, chat):
        # 割り込みを入れた次の問い合わせでサーバーに届くので、その後で 1 回目の発言を終わらせる
        if injected and not gate.is_set():
            gate.set()
        elif calls and not injected:
            chat += [("Steve", "Steve の割り込み1"), ("Jason", "Jason の割り込み2")]
            injected.append(tick)
    r, got, _ = run_free(client, ALIVE, on_poll=others_talk, polls=200)
    acts = [(x["who"], x["act"]) for x in free_recs(root) if x["who"] == "James"]
    assert ("James", "drop") in acts and acts.index(("James", "drop")) < acts.index(("James", "speak"))
    drop = next(x for x in free_recs(root) if x["act"] == "drop")
    assert "2 件の発言" in drop["reason"]
    assert [w for _, w in got].count("James") >= 1


def _count_writers(monkeypatch, delay=0.3):
    """発言のターンが同時にいくつ走ったかの最大を数える"""
    orig = meeting_server.run_turn
    state_ = {"now": 0, "max": 0}
    lock = threading.Lock()

    def counted(g, name, st, phase, head=None, commit=True):
        with lock:
            state_["now"] += 1
            state_["max"] = max(state_["max"], state_["now"])
        try:
            time.sleep(delay)
            return orig(g, name, st, phase, head=head, commit=commit)
        finally:
            with lock:
                state_["now"] -= 1
    monkeypatch.setattr(meeting_server, "run_turn", counted)
    return state_


def test_free_limits_writers_at_the_same_time(game, monkeypatch):
    client, root = free_game(game, free_max_writers=2)
    want(monkeypatch, lambda n: 9)
    seen = _count_writers(monkeypatch)
    r, got, _ = run_free(client, ALIVE)
    assert seen["max"] == 2 and len(got) >= 2


def test_free_without_writer_limit_lets_everyone_write(game, monkeypatch):
    client, root = free_game(game, free_max_writers=0)
    want(monkeypatch, lambda n: 9)
    seen = _count_writers(monkeypatch)
    run_free(client, ALIVE, polls=60)
    assert seen["max"] == len(ALIVE)          # 以前の動き：話したい人が全員同時に作る


def test_dropped_speech_is_not_kept_in_memory(game, monkeypatch):
    """捨てた発言のターンは、本人の会話の記憶に残さない（言ったつもりにならない）。ターンの記録には残る"""
    test_free_drops_speech_that_went_stale(game, monkeypatch)
    _, root = game
    g = meeting_server.GAMES["t1"]
    speaks = sum(1 for x in free_recs(root) if x["who"] == "James" and x["act"] == "speak")
    drops = sum(1 for x in free_recs(root) if x["who"] == "James" and x["act"] == "drop")
    asked = [x for x in g.histories["James"] if isinstance(x, HumanMessage) and "今話すことにした" in str(x.content)]
    assert drops >= 1 and len(asked) == speaks
    assert len(turns(root, "James")) == speaks + drops


def test_free_mode_prompt_and_no_nominate(game, monkeypatch):
    client, root = free_game(game)
    want(monkeypatch, lambda n: 9 if n == "Steve" else 0)
    run_free(client, ALIVE, polls=60)
    t = turns(root, "Steve")[0]
    assert "自由に話せる議論の途中" in t["prompt"] and t["nominated"] == ""


# ── tips の書き直し（/coach）と版の固定（options.tips_version） ──
def test_coach_writes_new_version(tmp_path):
    meeting_server.GAMES.clear()
    client = TestClient(meeting_server.app)
    tips_dir = tmp_path / "tips"
    digest = "## game_001\n結果：インポスターの勝ち\n| 1 | 310 | 発言 | James | Steve が怪しい |"
    r = client.post("/coach", json={"role": "crewmate", "tips_dir": str(tips_dir), "digest": digest, "n_games": 1,
                                    "names": ["James", "Steve"], "run_info": {"batch": "t", "after_game": 1}})
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] and (d["from_version"], d["to_version"]) == (0, 1)
    assert d["tips"] == [f"偽物の教訓{i}（crewmate）" for i in range(1, 7)]
    hist = json.loads((tips_dir / "crewmate.json").read_text(encoding="utf-8"))["history"]
    assert [h["version"] for h in hist] == [0, 1] and hist[1]["based_on"] == 0
    assert hist[1]["run"]["after_game"] == 1 and hist[1]["run"]["n_games"] == 1
    assert not (tips_dir / "imposter.json").exists()
    turn = json.loads((tips_dir / "coach" / "crewmate_v0" / "turn.json").read_text(encoding="utf-8"))
    assert digest in turn["prompt"] and "今の版: 0" in turn["prompt"]
    results = [s["result"] for s in turn["steps"] if s.get("tool") == "revise_tips"]
    assert "プレイヤーの名前（James）" in results[0] and "記録した" in results[1]   # 名前入りの書き直しは拒否された
    # 2回目は版 1 から
    r = client.post("/coach", json={"role": "crewmate", "tips_dir": str(tips_dir), "digest": digest, "names": ["James"]})
    assert (r.json()["from_version"], r.json()["to_version"]) == (1, 2)


def test_game_uses_fixed_tips_version(tmp_path):
    meeting_server.GAMES.clear()
    client = TestClient(meeting_server.app)
    tips_dir = tmp_path / "tips"
    for _ in range(2):
        client.post("/coach", json={"role": "crewmate", "tips_dir": str(tips_dir), "digest": "x", "names": []})
    root = tmp_path / "history"
    for n, _ in PLAYERS:
        (root / "agents" / n).mkdir(parents=True)
        (root / "agents" / n / "history.log").write_text("tick 1: はじまり\n", encoding="utf-8")
    for run_id, ver, want in (("latest", None, 2), ("fixed", 0, 0)):
        r = client.post("/game/start", json={"run_id": run_id, "history_root": str(root),
                                             "players": [{"name": n, "role": r} for n, r in PLAYERS],
                                             "options": {"crew_style": "tips", "tips_dir": str(tips_dir),
                                                         "tips_version": ver}})
        assert r.status_code == 200
        g = meeting_server.GAMES[run_id]
        assert g.tips_versions["crewmate"] == want
    assert "偽物の教訓1" in meeting_server.GAMES["latest"].tips_text["crewmate"]
    assert "偽物の教訓1" not in meeting_server.GAMES["fixed"].tips_text["crewmate"]


def test_usage_is_counted_per_game(game):
    """会議サーバーのトークンは試合ごとに system/brain/usage.json に数える（試合側が cost.json に足す）"""
    client, root = game
    client.post("/meeting/speak", json=state("Steve"))
    usage = json.loads((root / "system" / "brain" / "usage.json").read_text(encoding="utf-8"))
    n = len([s for s in turns(root, "Steve")[0]["steps"] if "ai" in s])   # このターンの LLM の呼び出し
    assert usage["fake"] == {"input": 100 * n, "output": 10 * n, "calls": n}
    t = turns(root, "Steve")[0]
    assert t["calls"][0]["output_tokens"] == 10


def test_coach_returns_usage(tmp_path):
    client = TestClient(meeting_server.app)
    r = client.post("/coach", json={"role": "crewmate", "tips_dir": str(tmp_path / "tips"), "digest": "x", "names": []})
    assert r.json()["usage"] == {"fake": {"input": 2000, "output": 400, "calls": 2}}


def test_records_are_given_with_the_turn(game):
    """記録をターンの初めに渡す。次のターンには、変わったものだけを渡す"""
    client, root = game
    steve = client.post("/meeting/speak", json=state("Steve")).json()["message"]
    p1 = turns(root, "Steve")[0]["prompt"]
    assert "Storage から Admin に入った" in p1 and "Steve が Electrical で Noah の死体を通報" in p1 and "【/map.txt】" in p1
    assert "キルした" not in p1                                                # ほかの人の記録は渡らない
    client.post("/meeting/speak", json=state("Steve", chat=[("Steve", steve)]))
    p2 = turns(root, "Steve")[1]["prompt"]
    assert "Storage から Admin に入った" not in p2 and "【/map.txt】" not in p2
    # 次の会議では、増えた行動履歴と、終わった会議の記録だけ
    client.post("/meeting/result", json={"run_id": "t1", "meeting": 1, "text": "誰も追放されなかった"})
    with open(root / "agents" / "Steve" / "history.log", "a", encoding="utf-8") as f:
        f.write("tick 9000: Reactor に入った\n")
    client.post("/meeting/speak", json=state("Steve", meeting=2, tick=9500, reporter="Jason", body="James"))
    p3 = turns(root, "Steve")[2]["prompt"]
    assert "Reactor に入った" in p3 and "Storage から Admin に入った" not in p3
    assert "会議1 結果：誰も追放されなかった" in p3 and "James の死体を通報" in p3
    kinds = json.loads((root / "system" / "brain" / "usage_kinds.json").read_text(encoding="utf-8"))
    assert set(kinds) == {"speak"} and kinds["speak"]["calls"] > 0


def test_records_are_given_again_after_a_failed_turn(game, monkeypatch):
    client, root = game
    orig = meeting_server.core.build_agent

    def broken(*a, **k):
        class A:
            def invoke(self, *a, **k):
                raise RuntimeError("つながらない")
        return A()
    monkeypatch.setattr(meeting_server.core, "build_agent", broken)
    client.post("/meeting/speak", json=state("Steve"))
    monkeypatch.setattr(meeting_server.core, "build_agent", orig)
    client.post("/meeting/speak", json=state("Steve"))
    assert "Storage から Admin に入った" in turns(root, "Steve")[1]["prompt"]


def test_bid_effort_only_for_reasoning_models():
    S, f = meeting_server.ModelSpec, meeting_server.bid_spec
    assert f(S(name="gpt-6-luna"), "low").effort == "low" and f(S(name="gpt-6-luna"), None).effort is None
    assert f(S(name="gpt-4.1-mini"), "low").effort is None
    assert f(S(name="gpt-6-luna", effort="high"), "low").effort == "high"
    assert f(S(name="gpt-6-luna", base_url="http://localhost:8000"), "low").effort is None
    assert f(S(provider="gemini", name="gemini-flash-latest"), "low").effort is None
