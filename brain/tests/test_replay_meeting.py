"""会議のデモ（brain/replay_meeting.py）のテスト。小さな試合のフォルダを作り、偽物のモデルで会議 2 を回す（API なし）。

    cd brain && python -m pytest tests/test_replay_meeting.py -q      （deepagents 環境で。poml が要る）
"""

import json
import os
import sys
from pathlib import Path

import pytest

os.environ["BRAIN_FAKE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("deepagents")
pytest.importorskip("poml")

import replay_meeting as rm  # noqa: E402

ROLES = {"Steve": "crewmate", "James": "crewmate", "Jason": "imposter", "Olivia": "imposter", "Noah": "crewmate"}


def jl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


@pytest.fixture
def game(tmp_path):
    """会議 1（tick 1000。Steve が Noah の死体を通報、追放なし）と会議 2（tick 3000。James が Steve の死体を通報）"""
    g = tmp_path / "game_001"
    s = g / "history" / "system"
    s.mkdir(parents=True)
    (s / "meta.json").write_text(json.dumps({"roles": ROLES}), encoding="utf-8")
    truth = [{"tick": 0, "observer": "(system)", "kind": "roles", "data": {"imposters": ["Jason", "Olivia"]}},
             {"tick": 800, "observer": "Jason", "role": "imposter", "kind": "kill", "data": {"victim": "Noah"}},
             {"tick": 800, "observer": "Noah", "role": "crewmate", "kind": "self_dead"},
             {"tick": 2500, "observer": "Olivia", "role": "imposter", "kind": "kill", "data": {"victim": "Steve"}},
             {"tick": 2500, "observer": "Steve", "role": "crewmate", "kind": "self_dead"}]
    for p in ROLES:
        truth.append({"tick": 1000, "observer": p, "kind": "meeting_start",
                      "data": {"meeting": 1, "trigger": "report", "reporter": "Steve", "victim": "Noah"}})
        truth.append({"tick": 1900, "observer": p, "kind": "vote_result",
                      "data": {"meeting": 1, "skipped": True, "ejected": None}})
        truth.append({"tick": 3000, "observer": p, "kind": "meeting_start",
                      "data": {"meeting": 2, "trigger": "report", "reporter": "James", "victim": "Steve"}})
        jl(s / p / "history.jsonl", [
            {"tick": 100, "observer": p, "kind": "start", "place": "Cafeteria", "text": "ゲームが始まった。Cafeteria にいた"},
            {"tick": 2000, "observer": p, "kind": "move", "place": "Admin", "text": "Admin に入った"},
            {"tick": 3000, "observer": p, "kind": "meeting_start", "place": "会議", "text": "会議2が始まった"},
            {"tick": 3600, "observer": p, "kind": "move", "place": "Storage", "text": "会議のあとの行（デモでは見えない）"}])
        jl(g / "history" / "agents" / p / "trust.jsonl", [
            {"tick": 500, "when": "explore", "meeting": None, "observer": p, "trust": {}, "reasons": {}},
            {"tick": 1000, "when": "meeting_start", "meeting": 1, "observer": p, "trust": {}, "reasons": {}},
            {"tick": 3000, "when": "meeting_start", "meeting": 2, "observer": p, "trust": {}, "reasons": {}}])
    jl(s / "truth.jsonl", truth)
    jl(s / "meetings.jsonl", [
        {"tick": 1100, "meeting": 1, "kind": "speak", "who": "Steve", "text": "Noah の死体を見つけた"},
        {"tick": 1200, "meeting": 1, "kind": "speak", "who": "Jason", "text": "Steve が怪しい"},
        {"tick": 1800, "meeting": 1, "kind": "vote", "who": "Steve", "text": "skip"},
        {"tick": 3100, "meeting": 2, "kind": "speak", "who": "James", "text": "Steve が殺された"},
        {"tick": 3800, "meeting": 2, "kind": "vote", "who": "James", "text": "Olivia"},
        {"tick": 3800, "meeting": 2, "kind": "vote", "who": "Jason", "text": "James"}])
    (g / "main.log").write_text("[Brain] 会議を会議サーバー（http://127.0.0.1:8765、run_id=x、モデル gpt-test）に任せる\n",
                                encoding="utf-8")
    return g


def test_reads_the_situation(game):
    log = rm.GameLog(game)
    assert list(log.meetings) == [1, 2]
    sit = log.situation(2)
    assert sit["dead"] == ["Noah", "Steve"] and sit["ejected"] == {}
    assert sit["alive"] == ["James", "Jason", "Olivia"]
    assert sit["reporter"] == "James" and sit["body"] == "Steve"
    assert log.meetings[1].result_text() == "誰も追放されなかった"
    assert log.meetings[2].votes == {"James": "Olivia", "Jason": "James"}
    assert log.model_spec()["name"] == "gpt-test"


def test_folder_is_cut_at_the_meeting(game, tmp_path):
    log = rm.GameLog(game)
    out = tmp_path / "out"
    rm.build_folder(log, 2, out)
    hist = (out / "agents" / "James" / "history.log").read_text(encoding="utf-8")
    assert "Admin に入った" in hist and "会議のあと" not in hist
    trust = [json.loads(x) for x in (out / "agents" / "James" / "trust.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["when"], r["meeting"]) for r in trust] == [("explore", None), ("meeting_start", 1)]


def test_tally():
    assert rm.tally({"A": "X", "B": "X", "C": "Y"}) == ("X", "2 票")
    assert rm.tally({"A": "X", "B": "Y"})[0] is None              # 同数
    assert rm.tally({"A": "skip", "B": "skip", "C": "X"})[0] is None   # スキップが最多


def test_replay_meeting_2_with_fake_model(game, tmp_path):
    out = tmp_path / "replay"
    assert rm.main([str(game), "--meeting", "2", "--fake", "--free-time", "3", "--out", str(out)]) == 0
    (mdir,) = list(out.iterdir())
    rec = json.loads((mdir / "rep1" / "replay.json").read_text(encoding="utf-8"))
    assert rec["meeting"] == 2
    assert set(rec["votes"]) == {"James", "Jason", "Olivia"}       # 生きている 3 人が投票した
    assert rec["prompts"]["version"]
    meetings = (mdir / "rep1" / "agents" / "James" / "meetings.log").read_text(encoding="utf-8")
    assert "会議1 #1 Steve：Noah の死体を見つけた" in meetings           # 前の会議は実際の発言
    assert "会議1 結果：誰も追放されなかった" in meetings
    assert "会議2（tick 3000 開始。James が Steve の死体を通報）" in meetings
    summary = (mdir / "summary.md").read_text(encoding="utf-8")
    assert "| 実際 |" in summary and "| デモ 1 |" in summary
    # 元の試合のフォルダは書き換えない
    assert not (game / "history" / "agents" / "James" / "meetings.log").exists()
