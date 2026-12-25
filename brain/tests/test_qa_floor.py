"""質疑型の会議（qa_floor.py と meeting_server の qa_next）のテスト。偽物のモデルか、番ごとに決めた返事で回す（API なし）"""

import json
import os
import random
import sys
from pathlib import Path

import pytest

os.environ["BRAIN_FAKE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import qa_floor  # noqa: E402


def B(want, to="", topic=""):
    return {"want": want, "to": to, "topic": topic, "reason": ""}


def test_rank():
    r = random.Random(0)
    assert qa_floor.rank({"A": B(5), "B": B(9), "C": B(4), "D": B(None)}, {}, 5, 2, r) == ["B", "A"]
    assert qa_floor.rank({"A": B(7), "B": B(7)}, {"A": 1}, 5, 2, r) == ["B", "A"]      # 番の少ない人が先
    assert qa_floor.rank({"A": B(9), "B": B(6)}, {"A": 2}, 5, 2, r) == ["B"]           # 2 回話した人は出ない
    # 同じ相手・同じ種類は 2 人目から後ろに下げる（除かない）。種類が違えばそのまま
    bids = {"A": B(9, "X", "目撃"), "B": B(8, "X", "目撃"), "C": B(7, "X", "その他"), "D": B(6)}
    assert qa_floor.rank(bids, {}, 5, 2, r) == ["A", "C", "D", "B"]


def test_parse_plan():
    assert qa_floor.parse_plan('{"want":7,"to":"James","topic":"目撃"}', ["James"]) == ("James", "目撃")
    assert qa_floor.parse_plan('{"want":7,"to":"Noah","topic":"天気"}', ["James"]) == ("", "")
    assert qa_floor.parse_plan("7", ["James"]) == ("", "")


pytest.importorskip("deepagents")
pytest.importorskip("poml")
from fastapi.testclient import TestClient  # noqa: E402

import core  # noqa: E402
import meeting_server as ms  # noqa: E402

ROLES = {"James": "imposter", "Steve": "crewmate", "Jason": "crewmate", "Olivia": "imposter", "Noah": "crewmate"}
ALIVE = ["James", "Steve", "Jason", "Olivia"]


@pytest.fixture
def start(tmp_path):
    ms.GAMES.clear()

    def go(**opts):
        for n in ROLES:
            d = tmp_path / "agents" / n
            d.mkdir(parents=True, exist_ok=True)
            (d / "history.log").write_text("tick 521: Cafeteria にいた\n", encoding="utf-8")
        c = TestClient(ms.app)
        assert c.post("/game/start", json={"run_id": "t", "history_root": str(tmp_path),
                                           "players": [{"name": n, "role": r} for n, r in ROLES.items()],
                                           "options": dict({"floor": "qa"}, **opts)}).status_code == 200
        return c
    return go


def play(c, limit=60, **kw):
    """done になるまで発言をもらう"""
    chat, whys = [], []
    for _ in range(limit):
        st = dict({"run_id": "t", "meeting": 1, "tick": 5000, "alive": ALIVE, "dead": ["Noah"], "reporter": "Steve",
                   "body": "Noah", "chat": [{"speaker": s, "message": m} for s, m in chat]}, **kw)
        r = c.post("/meeting/floor", json=st).json()
        if r["done"]:
            return chat, whys, st
        chat.append((r["speaker"], r["message"]))
        whys.append(r["reason"])
    raise AssertionError("終わらない")


def rows(root):
    return [json.loads(x) for x in (root / "system" / "brain" / "qa.jsonl").read_text(encoding="utf-8").splitlines()]


def turns(root, name):
    return [json.loads(x) for x in (root / "system" / "brain" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]


def bids_by_cycle(monkeypatch, *cycles):
    it = iter(cycles)
    monkeypatch.setattr(ms, "_qa_bids", lambda *a: next(it))


def script_asks(monkeypatch, acts):
    """質疑の番の返事を人ごとに決める：acts[名前] = [("pass",) か ("question", 相手) か ("statement",), …]"""
    orig, acts = ms.FakeBrainModel._generate, {k: list(v) for k, v in acts.items()}

    def gen(self, messages, *a, **k):
        res = orig(self, messages, *a, **k)
        msg = res.generations[0].message
        if self.qa == "ask" and msg.tool_calls:
            act = acts[self.owner].pop(0)
            msg.tool_calls[0]["args"].update(act=act[0], to=act[1] if len(act) > 1 else "")
            if act[0] == "pass":
                msg.tool_calls[0]["args"].pop("trust", None)
        return res
    monkeypatch.setattr(ms.FakeBrainModel, "_generate", gen)


def test_whole_meeting_and_votes(start, tmp_path):
    c = start()
    chat, whys, st = play(c)
    assert whys[:4] == ["証言"] * 4 and chat[0][0] == "Steve"            # 通報者の証言が最初
    assert sorted(w for w, _ in chat[:4]) == sorted(ALIVE)
    assert whys[-4:] == ["総括"] * 4 and sorted(w for w, _ in chat[-4:]) == sorted(ALIVE)
    # 質問のすぐあとに、名指しされた人が答える
    R = rows(tmp_path)
    for a, b in zip(R, R[1:]):
        if a["kind"] == "ask" and a["act"] == "question":
            assert b["kind"] == "answer" and b["who"] == a["to"] and b["question"] == a["no"]
    # 同時に書いた証言には、ほかの人の証言が見えていない
    for p in ALIVE:
        t = turns(tmp_path, p)[0]
        assert "証言の番" in t["prompt"] and "のtestimony" not in t["prompt"]
        assert "Noah を最後に見た時刻" in t["prompt"]
    for p in ALIVE:
        assert c.post("/meeting/vote", json=dict(st, agent=p)).json()["vote"] == "skip"
    # 続けて話した人の発言がつながったり、2 重に残ったりしない
    log = (tmp_path / "agents" / "Steve" / "meetings.log").read_text(encoding="utf-8")
    assert [x for x in log.splitlines() if " #" in x] == [f"会議1 #{i} {w}：{t}" for i, (w, t) in enumerate(chat, 1)]
    R = rows(tmp_path)
    assert [r["kept"] for r in R if r["kind"] == "vote"] == [True] * 4
    s = qa_floor.stats(R, {p: "skip" for p in ALIVE}, ROLES)
    assert s["plan_kept"] == s["declared"] == 4 and s["speeches"] == len(chat)
    assert s["answered"] == s["questions"]


def test_same_cycle_answers_are_seen_and_pass_yields(start, tmp_path, monkeypatch):
    c = start()
    bids_by_cycle(monkeypatch, {"James": B(9), "Olivia": B(8), "Steve": B(7), "Jason": B(3)}, {p: B(1) for p in ALIVE})
    script_asks(monkeypatch, {"James": [("question", "Jason")], "Olivia": [("pass",)], "Steve": [("statement",)]})
    chat, whys, _ = play(c)
    mid = [w for (w, _), y in zip(chat, whys) if y not in ("証言", "総括")]
    assert mid == ["James", "Jason", "Steve"]                             # 枠 2 人。Olivia のパスは Steve へ。Jason は 5 未満
    p = next(t["prompt"] for t in turns(tmp_path, "Steve") if "質疑（" in t["prompt"])
    q, a = chat[whys.index("質疑 1 サイクル目")][1], chat[whys.index("James への回答")][1]
    assert q in p and a in p and "James → Jason" in p and "回答あり" in p
    assert "パスした" not in p                       # パスは知らせない
    R = rows(tmp_path)
    ps = [r for r in R if r.get("act") == "pass"]
    assert [r["who"] for r in ps] == ["Olivia"] and ps[0]["why"]
    assert next(r for r in R if r["kind"] == "qa_end")["reason"] == "話したい人がいなくなった"


def test_two_passes_end_the_cycle_and_nobody_speaking_ends_qa(start, tmp_path, monkeypatch):
    c = start()
    all9 = {p: B(9 - i) for i, p in enumerate(ALIVE)}
    bids_by_cycle(monkeypatch, all9, all9)
    script_asks(monkeypatch, {"James": [("statement",), ("pass",)], "Steve": [("pass",), ("pass",)], "Jason": [("pass",)]})
    play(c)
    R = rows(tmp_path)
    assert [(r["cycle"], r["who"], r["act"]) for r in R if r["kind"] == "ask"] == [
        (1, "James", "statement"), (1, "Steve", "pass"), (1, "Jason", "pass"),    # 2 人続けてパス → Olivia の番は来ない
        (2, "James", "pass"), (2, "Steve", "pass")]
    assert next(r for r in R if r["kind"] == "qa_end")["reason"] == "番が来た全員が話さなかった"


def test_limits(start, tmp_path, monkeypatch):
    c = start(qa_cycles=3)
    same = {p: B(9 if p == "James" else 6) for p in ALIVE}
    bids_by_cycle(monkeypatch, same, same, same)
    script_asks(monkeypatch, {p: [("question", "James" if p != "James" else "Steve")] * 3 for p in ALIVE})
    play(c)
    asks = [r["who"] for r in rows(tmp_path) if r["kind"] == "ask"]
    assert len(asks) == 6 and max(asks.count(p) for p in ALIVE) <= 2          # 半数 × 3 サイクル、1 人 2 回まで


def test_failed_turns_do_not_stop_the_meeting(start, tmp_path, monkeypatch):
    c = start()
    orig = core.build_agent

    def broken(model, **k):
        if model.qa in ("answer", "testimony") and model.owner == "Jason":
            class A:
                def invoke(self, *a, **k):
                    raise RuntimeError("つながらない")
            return A()
        return orig(model=model, **k)
    monkeypatch.setattr(ms.core, "build_agent", broken)
    bids_by_cycle(monkeypatch, {"James": B(9)}, {})
    script_asks(monkeypatch, {"James": [("question", "Jason")]})
    chat, whys, _ = play(c)
    assert whys.count("証言") == 3 and "James への回答" not in whys and whys.count("総括") == 4
    a = next(r for r in rows(tmp_path) if r["kind"] == "answer")
    assert a["text"] == "" and "つながらない" in a["error"]


def test_opener_explains_first_in_an_emergency(start, tmp_path, monkeypatch):
    c = start(qa_cycles=0)
    em = ms.emergency.Emergency(tick=5000, opener="Jason", reason="James を見た")
    monkeypatch.setattr(ms.emergency, "find", lambda *a: em)
    chat, whys, _ = play(c, reporter=None, body=None)
    assert whys[0] == "会議を開いた理由" and chat[0][0] == "Jason"
    assert sorted(w for (w, _), y in zip(chat, whys) if y == "証言") == ["James", "Olivia", "Steve"]
    assert chat[0][1] in turns(tmp_path, "Steve")[0]["prompt"]                 # 理由を聞いてから証言する


def test_joined_speeches_are_split_again():
    known = [("A", "答え です"), ("A", "次の 質問"), ("B", "はい")]
    assert ms.split_joined([("A", "答え です次の 質問"), ("B", "はい")], known) == known
    assert ms.split_joined([("A", "答え です次の")], known) == [("A", "答え です")]      # 次の発言は途中まで
    assert ms.split_joined([("C", "人間の発言")], known) == [("C", "人間の発言")]


def test_tool_errors():
    book = core.TurnBook()
    t = core.make_qa_speak("A", book, "ask", ["B", "C"])
    assert "次の中から選ぶ" in t.invoke({"text": "どこ？", "act": "question", "to": "A"}) and "A" not in book.spoken
    t.invoke({"text": "B、どこ？", "act": "question", "to": "B", "topic": "?"})
    assert book.qa["A"] == {"act": "question", "to": "B", "topic": "その他"}
    t = core.make_qa_speak("B", book, "summary", ["A", "C"])
    assert "形が正しくない" in t.invoke({"text": "x", "plan": "Z"}) and "B" not in book.spoken
