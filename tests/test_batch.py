import json
import sys
from pathlib import Path

import pytest

from mineland.aria import batch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_batch  # noqa: E402


def _w(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def make_game(d: Path, result="IMPOSTER WIN", cond="parity", seed=1001):
    s = d / "history" / "system"
    roles = {"A": "imposter", "B": "imposter", "C": "crewmate", "D": "crewmate", "E": "crewmate", "F": "crewmate"}
    truth = [{"tick": 0, "observer": "(system)", "kind": "crew_tasks",
              "data": {"tasks": {"C": [1, 2], "D": [3, 4], "E": [5, 6], "F": [7, 8]}}}]
    truth += [{"tick": 1, "observer": n, "role": r, "kind": "start"} for n, r in roles.items()]
    truth += [
        {"tick": 100, "observer": "A", "role": "imposter", "kind": "kill", "data": {"victim": "C"}},
        {"tick": 300, "observer": "(system)", "kind": "report", "data": {"tick": 300, "reporter": "A", "victim": "C"}},
        {"tick": 310, "observer": "D", "role": "crewmate", "kind": "meeting_start",
         "data": {"meeting": 1, "trigger": "report"}},
        {"tick": 310, "observer": "E", "role": "crewmate", "kind": "meeting_start",
         "data": {"meeting": 1, "trigger": "report"}},
        {"tick": 900, "observer": "(system)", "kind": "vote_result",
         "data": {"meeting": 1, "ejected": "B", "ejected_role": "imposter"}},
        {"tick": 1000, "observer": "B", "role": "imposter", "kind": "kill", "data": {"victim": "D"}},
        {"tick": 1100, "observer": "E", "role": "crewmate", "kind": "meeting_start",
         "data": {"meeting": 2, "trigger": "emergency"}},
        {"tick": 1500, "observer": "(system)", "kind": "vote_result", "data": {"meeting": 2, "ejected": None}},
        {"tick": 1600, "observer": "E", "role": "crewmate", "kind": "mission_done"},
    ]
    _w(s / "truth.jsonl", truth)
    _w(s / "meetings.jsonl", [
        {"meeting": 1, "kind": "vote", "who": "D", "text": "B"},
        {"meeting": 1, "kind": "vote", "who": "E", "text": "skip"},
        {"meeting": 1, "kind": "vote", "who": "F", "text": "D"},
        {"meeting": 1, "kind": "vote", "who": "A", "text": "D"},
        {"meeting": 1, "kind": "speak", "who": "E", "text": "B"},
    ])
    (s / "condition.json").write_text(json.dumps({"condition": cond}), encoding="utf-8")
    (s / "result.json").write_text(json.dumps({"result": result, "final_tick": 2000, "wall_sec": 600,
                                               "role_seed": seed, "task_seed": seed}), encoding="utf-8")
    (d / "main.log").write_text("[JSTimeout] x\n[JSTimeout] y\n[Report] A: 8 番が REPORT の棒ではない（空）\n",
                                encoding="utf-8")


def test_game_row(tmp_path):
    make_game(tmp_path / "game_001")
    r = batch.game_row(tmp_path / "game_001")
    assert (r["status"], r["winner"], r["win_by"], r["condition"]) == ("ok", "imposter", "imposter", "parity")
    assert r["kills"] == 2 and r["meetings"] == 2 and r["emergencies"] == 1
    assert r["reports"] == 1 and r["reports_by_imposter"] == 1 and r["self_reports"] == 1
    assert r["report_delay_med"] == 200 and r["bodies_unreported"] == 1
    assert (r["ejections"], r["imposters_ejected"], r["crew_ejected"], r["skips"]) == (1, 1, 0, 1)
    assert (r["crew_votes"], r["crew_votes_on_imposter"], r["crew_votes_skip"]) == (3, 1, 1)   # A の票は数えない
    assert (r["tasks_done"], r["tasks_total"]) == (1, 8)
    assert (r["js_timeouts"], r["report_fails"]) == (2, 1)
    assert r["wall_min"] == 10.0 and r["role_seed"] == 1001


def test_result_kinds_and_missing(tmp_path):
    make_game(tmp_path / "g1", result="CREWMATE MISSION WIN")
    make_game(tmp_path / "g2", result="TIMEOUT IMPOSTER WIN")
    (tmp_path / "g3" / "history").mkdir(parents=True)
    rows = [batch.game_row(tmp_path / g) for g in ("g1", "g2", "g3")]
    assert [(r["status"], r["winner"], r["win_by"]) for r in rows] == [
        ("ok", "crew", "task"), ("timeout", "imposter", "timeout"), ("error", None, None)]


def test_summarize_and_wilson(tmp_path):
    for i, res in enumerate(["IMPOSTER WIN", "CREWMATE MISSION WIN", "IMPOSTER WIN"]):
        make_game(tmp_path / f"game_{i:03d}", result=res)
    make_game(tmp_path / "game_009", cond="official")
    rows = [batch.game_row(g) for g in batch.find_games([str(tmp_path)])]
    text = batch.summarize(rows)
    assert "| official | 1 / 1 |" in text and "| parity | 3 / 3 | 67%" in text
    lo, hi = batch.wilson(5, 10)
    assert 0.23 < lo < 0.24 and 0.76 < hi < 0.77


FAKE_GAME = r'''
import json, sys, os, time
from pathlib import Path
a = sys.argv[1:]
root = Path(a[a.index("--agent-save-root") + 1])
seed = int(a[a.index("--role-seed") + 1])
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "fail":
    sys.exit(1)
if mode == "hang":
    time.sleep(60)
if mode == "slow":
    time.sleep(2)
s = root / "history" / "system"
s.mkdir(parents=True, exist_ok=True)
(s / "condition.json").write_text(json.dumps({"condition": a[a.index("--condition") + 1]}))
(s / "truth.jsonl").write_text("")
(s / "result.json").write_text(json.dumps({"result": "IMPOSTER WIN" if seed % 2 else "CREWMATE MISSION WIN",
                                           "role_seed": seed, "task_seed": int(a[a.index("--task-seed") + 1]),
                                           "extra": a}))
if mode == "linger":
    time.sleep(60)
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "fake_game.py"
    script.write_text(FAKE_GAME, encoding="utf-8")
    monkeypatch.setattr(run_batch, "GAME_SCRIPT", script)
    monkeypatch.setattr(run_batch, "ROOT", tmp_path)
    return tmp_path


def args(*more):
    return ["--name", "t", "--condition", "parity", "--seed-base", "1000", "--rest-sec", "0", *more,
            "--", "--model", "x"]


def test_runs_games_with_seeds_and_resumes(fake, monkeypatch):
    run_batch.main(args("--games", "2"))
    out = fake / "batch" / "t"
    res = [json.loads((out / f"game_{i:03d}" / "history/system/result.json").read_text()) for i in (1, 2)]
    assert [r["role_seed"] for r in res] == [1001, 1002] and res[0]["task_seed"] == 1001
    assert "--model" in res[0]["extra"] and "parity" in res[0]["extra"]
    assert len((out / "results.csv").read_text().strip().splitlines()) == 3
    assert "| parity | 2 / 2 | 50%" in (out / "summary.md").read_text()
    run_batch.main(args("--games", "3"))                      # 終わった 2 つは飛ばし、3 番だけ回す
    assert "game_001 は終わっているので飛ばす" in (out / "batch.log").read_text()
    assert (out / "game_003" / "history/system/result.json").exists()
    assert len((out / "results.jsonl").read_text().strip().splitlines()) == 3


def test_stop_file_and_max_fail(fake, monkeypatch):
    out = fake / "batch" / "t"
    out.mkdir(parents=True)
    (out / "STOP").write_text("")
    run_batch.main(args("--games", "2"))
    assert not (out / "game_001").exists()
    (out / "STOP").unlink()
    monkeypatch.setenv("FAKE_MODE", "fail")
    run_batch.main(args("--games", "5", "--max-fail", "2"))
    assert (out / "game_002").exists() and not (out / "game_003").exists()
    monkeypatch.setenv("FAKE_MODE", "ok")
    run_batch.main(args("--games", "1"))                      # 途中の試合は名前を変えて残し、やり直す
    assert list(out.glob("game_001.failed-*")) and (out / "game_001/history/system/result.json").exists()


def test_timeout_kills_the_game(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    run_batch.main(args("--games", "1", "--timeout-min", "0.02"))
    assert "分を超えたので止めた" in (fake / "batch" / "t" / "batch.log").read_text()


def test_reserved_options_are_refused():
    with pytest.raises(SystemExit):
        run_batch.parse(["--name", "t", "--condition", "parity", "--games", "1", "--", "--condition", "official"])


def test_lingering_game_is_stopped_after_result(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "linger")
    t0 = __import__("time").time()
    run_batch.main(args("--games", "1", "--grace-sec", "1"))
    out = fake / "batch" / "t"
    assert __import__("time").time() - t0 < 30
    assert "秒たっても終わらないので止めた" in (out / "batch.log").read_text()
    row = json.loads((out / "results.jsonl").read_text().strip().splitlines()[-1])
    assert row["status"] == "ok"


WRAPPER = r'''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run_batch
run_batch.GAME_SCRIPT = Path(sys.argv[2])
run_batch.ROOT = Path(sys.argv[3])
run_batch.main(sys.argv[4:])
'''


def test_sigterm_stops_the_running_game(fake, tmp_path):
    import os, signal, subprocess, time
    w = tmp_path / "wrap.py"
    w.write_text(WRAPPER, encoding="utf-8")
    env = dict(os.environ, FAKE_MODE="hang")
    scripts = str(Path(__file__).resolve().parents[1] / "scripts")
    p = subprocess.Popen([sys.executable, str(w), scripts, str(fake / "fake_game.py"), str(fake),
                          *args("--games", "2")], env=env, cwd=str(Path(__file__).resolve().parents[1]))
    log = fake / "batch" / "t" / "batch.log"
    for _ in range(100):
        if log.exists() and "game_001 を始める" in log.read_text():
            break
        time.sleep(0.1)
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=40) == 0
    text = log.read_text()
    assert "試合も止めた" in text and "game_002" not in text
    left = subprocess.run(["pgrep", "-f", str(fake / "fake_game.py")], capture_output=True, text=True).stdout
    assert left.strip() == ""
