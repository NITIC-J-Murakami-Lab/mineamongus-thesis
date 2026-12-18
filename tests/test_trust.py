"""信頼度の記録（mineland/aria/trust_store.py）と、探索中の更新（mineland/aria/trust.py）のテスト"""

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import trust_store as ts  # noqa: E402
from mineland.aria.trust import TrustTracker  # noqa: E402

NAMES = ["James", "Steve", "Olivia", "Noah"]
ROLES = {"James": "imposter", "Steve": "crewmate", "Olivia": "imposter", "Noah": "crewmate"}


def test_initial_values():
    assert ts.initial("Steve", NAMES) == {"James": 50, "Olivia": 50, "Noah": 50}
    assert ts.initial("James", NAMES, "imposter", "Olivia") == {"Steve": 50, "Olivia": 100, "Noah": 50}


def test_validate_strict_reports_every_problem():
    prev = {"James": 50, "Olivia": 50, "Noah": 50}
    vals, why, err = ts.validate({"James": 20, "Olivia": 150, "Bob": 3}, {}, ["James", "Olivia", "Noah"], prev)
    assert err and "Bob" in err and "Noah の信頼度がない" in err and "0〜100 の外" in err and "James を 50 から 20" in err
    vals, why, err = ts.validate({"James": 20, "Olivia": 50, "Noah": "60"}, {"James": "嘘", "Noah": "一緒にいた"},
                                 ["James", "Olivia", "Noah"], prev)
    assert err is None and vals == {"James": 20, "Olivia": 50, "Noah": 60} and why == {"James": "嘘", "Noah": "一緒にいた"}


def test_validate_lenient_fills_and_clamps():
    vals, why, err = ts.validate({"James": 120, "Bob": 1}, {"Olivia": "変えていない"}, ["James", "Olivia"],
                                 {"Olivia": 70}, strict=False)
    assert err is None and vals == {"James": 100, "Olivia": 70} and why == {}


def test_record_writes_agent_and_system_files(tmp_path):
    ts.record(tmp_path, "Steve", 0, "start", ts.initial("Steve", NAMES))
    ts.record(tmp_path, "Steve", 4800, "speak", {"James": 20, "Olivia": 50, "Noah": 70},
              {"James": "Admin にいたと嘘", "Noah": "ずっと一緒"}, meeting=1)
    assert ts.latest(tmp_path / "agents" / "Steve") == {"James": 20, "Olivia": 50, "Noah": 70}
    assert len((tmp_path / "system" / "trust.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    md = (tmp_path / "agents" / "Steve" / "trust.txt").read_text(encoding="utf-8")
    assert "\nJames 20（最後に変えた理由：Admin にいたと嘘。tick 4800・会議1・発言のとき）\n" in md
    assert "\n4800 会議1・発言のとき James 50→20：Admin にいたと嘘\n" in md
    assert md.index("\nJames 20") < md.index("\nOlivia 50")   # 信頼度の低い順
    assert "|" not in md and "#" not in md                          # 表や見出しのない、1行1件


def test_parse_json_reply():
    assert ts.parse_json_reply('```json\n{"trust": {"A": 1}, "reasons": {}}\n```') == ({"A": 1}, {})
    assert ts.parse_json_reply("はい {\"trust\": {\"A\": 2}} です") == ({"A": 2}, None)
    assert ts.parse_json_reply("読めない") == (None, None)


# ── 探索中の更新 ──────────────────────────────────────────────────────

class FakeLLM:
    def __init__(self, reply, gate=None):
        self.reply, self.gate, self.calls = reply, gate, []

    def invoke(self, messages):
        self.calls.append(messages)
        if self.gate is not None:
            self.gate.wait(5)
        return NS(content=self.reply)


def write_rows(root, name, rows):
    d = root / "system" / name
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "history.jsonl", "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def tracker(root, llms, dead=None, alive=None, interval=600):
    return TrustTracker(root, NAMES, ROLES, lambda n: llms[n], known_dead=lambda n: (dead or {}).get(n, set()),
                        is_alive=lambda n: (alive or {}).get(n, True), interval_ticks=interval, max_workers=2)


def test_tracker_updates_on_sightings_only_and_respects_interval(tmp_path):
    reply = json.dumps({"trust": {"James": 30, "Olivia": 60, "Noah": 55}, "reasons": {"James": "死体のそばにいた"}},
                       ensure_ascii=False)
    llms = {n: FakeLLM(reply) for n in NAMES}
    tr = tracker(tmp_path, llms)
    tr.start(0)
    assert ts.latest(tmp_path / "agents" / "James")["Olivia"] == 100
    write_rows(tmp_path, "Steve", [{"tick": 100, "kind": "move", "text": "Admin に入った", "place": "Admin"}])
    tr.poll(100)
    tr.drain()
    assert not llms["Steve"].calls                          # 移動だけでは見直さない
    write_rows(tmp_path, "Steve", [{"tick": 200, "kind": "seen", "text": "Admin で James を見た", "place": "Admin"}])
    tr.poll(200)
    tr.drain()
    assert len(llms["Steve"].calls) == 1
    human = llms["Steve"].calls[0][1][1]
    assert "100 [Admin] 移動：Admin に入った" in human and " 目撃：" in human   # 前に見直してからの行を全部渡す
    rec = ts.load_records(tmp_path / "agents" / "Steve" / "trust.jsonl")[-1]
    assert rec["when"] == "explore" and rec["tick"] == 200 and rec["trust"]["James"] == 30
    assert rec["reasons"] == {"James": "死体のそばにいた"}   # 変えていない Olivia（60 は変更）… 理由なしでも記録する
    write_rows(tmp_path, "Steve", [{"tick": 300, "kind": "seen", "text": "Admin で Noah を見た", "place": "Admin"}])
    tr.poll(300)
    tr.drain()
    assert len(llms["Steve"].calls) == 1                    # 600 tick たっていない
    tr.poll(800)
    tr.drain()
    assert len(llms["Steve"].calls) == 2                    # たまっていた行で見直す
    tr.close()


def test_tracker_does_not_wait_for_llm_and_skips_meetings_and_dead(tmp_path):
    gate = threading.Event()
    llms = {n: FakeLLM('{"trust": {}}', gate) for n in NAMES}
    tr = tracker(tmp_path, llms, dead={"Steve": {"Noah"}}, alive={"Olivia": False})
    tr.start(0)
    for n in NAMES:
        write_rows(tmp_path, n, [{"tick": 100, "kind": "seen", "text": "人を見た"}])
    tr.poll(100, exploring=False)
    assert not tr._pending                                  # 会議の間は見直さない
    tr.poll(150)                                            # 待たずに返る（LLM は gate で止まっている）
    assert set(tr._pending) == {"James", "Steve", "Noah"}   # ゴーストの Olivia は見直さない
    gate.set()
    tr.drain()
    rec = ts.load_records(tmp_path / "agents" / "Steve" / "trust.jsonl")[-1]
    assert set(rec["trust"]) == {"James", "Olivia"}         # 死んだと知っている Noah は出さない
    assert ts.load_records(tmp_path / "agents" / "James" / "trust.jsonl")[-1]["trust"]["Olivia"] == 100
    tr.close()


def test_tracker_survives_llm_failure(tmp_path):
    class Boom:
        def invoke(self, m):
            raise RuntimeError("API が落ちた")
    tr = TrustTracker(tmp_path, NAMES, ROLES, lambda n: Boom(), known_dead=lambda n: set(), is_alive=lambda n: True)
    tr.start(0)
    write_rows(tmp_path, "Steve", [{"tick": 100, "kind": "corpse", "text": "死体を見つけた"}])
    tr.poll(700)
    tr.drain()
    assert tr.failures["Steve"] == 1 and len(ts.load_records(tmp_path / "agents" / "Steve" / "trust.jsonl")) == 1
    tr.close()
