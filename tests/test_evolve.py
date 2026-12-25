"""tips を書き直しながら回す実験（mineland/aria/evolve.py・scripts/run_batch.py --evolve-role）のテスト。
会議サーバーは、/health と /coach だけを持つ偽物（版を1つ進めて保存する）を立てる"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from mineland.aria import evolve
from test_batch import fake, make_game, run_batch  # noqa: F401  （fake はフィクスチャ）


def add_md(d: Path):
    s = d / "history" / "system"
    (s / "truth.md").write_text(
        "# 正解の時系列（エージェントには見せない）\n\n役職: A（インポスター）、B（インポスター）、C（クルー）\n\n## キル\n\n"
        "| tick | 犯人 | 被害者 |\n|---|---|---|\n| 100 | A | C |\n\n## 全員の記録（tick 順）\n\n| 0 | とても長い |\n",
        encoding="utf-8")
    (s / "meetings.md").write_text(
        "# 会議の発言と投票\n\n## 会議1\n\n| 順番 | tick | 種類 | 人 | 内容 | 誰が作ったか |\n|---|---|---|---|---|---|\n"
        "| 1 | 310 | 発言 | D | B が怪しい | brain-free |\n| 2 | 900 | 投票 | D | B | brain |\n", encoding="utf-8")


def test_digest_and_names(tmp_path):
    make_game(tmp_path / "game_001")
    add_md(tmp_path / "game_001")
    text = evolve.digest([tmp_path / "game_001"])
    assert "## game_001" in text and "インポスターの勝ち" in text
    assert "役職: A（インポスター）" in text and "| 100 | A | C |" in text and "#### キル" in text and "#### 会議1" in text
    assert "とても長い" not in text and "正解の時系列" not in text      # 全員の記録は入れない
    assert "| 1 | 310 | 発言 | D | B が怪しい |" in text and "brain-free" not in text
    assert "クルーの票：3 票のうち、インポスターに 1・スキップ 1" in text
    assert evolve.player_names([tmp_path / "game_001"]) == ["A", "B", "C", "D", "E", "F"]


def test_versions_without_file(tmp_path):
    assert evolve.current_version(tmp_path, "crewmate") == 0 and evolve.read_tips(tmp_path, "crewmate") is None


class FakeBrain(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"ok": True})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeBrain.calls.append(req)
        p = Path(req["tips_dir"]) / f"{req['role']}.json"
        data = json.loads(p.read_text()) if p.exists() else {"role": req["role"], "history": [
            {"version": 0, "tips": ["初期"] * 6, "changes": "初期の6項目", "based_on": None}]}
        ver = data["history"][-1]["version"]
        tips = [f"版{ver + 1}の教訓{i}" for i in range(1, 7)]
        data["history"].append({"version": ver + 1, "tips": tips, "changes": "偽物", "based_on": ver,
                                "run": req["run_info"]})
        p.write_text(json.dumps(data, ensure_ascii=False))
        self._send({"ok": True, "from_version": ver, "to_version": ver + 1, "tips": tips, "changes": "偽物"})


@pytest.fixture
def brain():
    FakeBrain.calls = []
    srv = HTTPServer(("127.0.0.1", 0), FakeBrain)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _run(name, url, games, extra=()):
    run_batch.main(["--name", name, "--condition", "parity", "--games", str(games), "--rest-sec", "0",
                    "--evolve-role", "crewmate", "--evolve-every", "2", *extra,
                    "--", "--meeting", "brain", "--brain-url", url, "--brain-imposter-style", "minimal"])


def test_evolve_every_two_games(fake, brain):
    _run("evo", brain, 4)
    out = fake / "batch" / "evo"
    used = [json.loads((out / f"game_{i:03d}" / "tips_used.json").read_text()) for i in range(1, 5)]
    assert [u["version"] for u in used] == [0, 0, 1, 1]
    assert used[2]["tips"][0] == "版1の教訓1"
    # 試合には、クルーの tips と置き場所を付けて渡す（インポスターの指定はそのまま）
    args = json.loads((out / "game_003" / "history" / "system" / "result.json").read_text())["extra"]
    k = args.index("--brain-crew-style")
    assert args[k + 1] == "tips" and args[args.index("--brain-tips-dir") + 1] == str(out / "tips")
    assert args[args.index("--brain-imposter-style") + 1] == "minimal"
    # 2 試合ごとに書き直す。渡すのはその区切りの試合だけ
    assert [c["run_info"]["games"] for c in FakeBrain.calls] == [["game_001", "game_002"], ["game_003", "game_004"]]
    assert FakeBrain.calls[0]["n_games"] == 2 and "## game_001" in FakeBrain.calls[0]["digest"]
    log = [json.loads(x) for x in (out / "evolve_log.jsonl").read_text().splitlines()]
    assert [(d["after_game"], d["from_version"], d["to_version"], d["ok"]) for d in log] == [(2, 0, 1, True),
                                                                                           (4, 1, 2, True)]
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text().splitlines()]
    assert [r["tips_version"] for r in rows] == [0, 0, 1, 1]
    summary = (out / "summary.md").read_text()
    assert "# tips の書き直し（evo・crewmate）" in summary and "## 版 2（版 1 から）" in summary
    assert "| 0 | 2 |" in summary and "| 1 | 2 |" in summary

    # 続きから：済んだ書き直しはやり直さず、次の区切りで書き直す
    _run("evo", brain, 6)
    assert len(FakeBrain.calls) == 3 and FakeBrain.calls[-1]["run_info"]["games"] == ["game_005", "game_006"]
    used = json.loads((out / "game_005" / "tips_used.json").read_text())
    assert used["version"] == 2


def test_evolve_after_crash_before_coach(fake, brain):
    """試合のあと、書き直す前に止まっていたら、続きから回したときに書き直す"""
    _run("evo2", brain, 2)
    out = fake / "batch" / "evo2"
    (out / "evolve_log.jsonl").unlink()
    data = json.loads((out / "tips" / "crewmate.json").read_text())
    data["history"] = data["history"][:1]
    (out / "tips" / "crewmate.json").write_text(json.dumps(data))
    FakeBrain.calls = []
    _run("evo2", brain, 2)
    assert len(FakeBrain.calls) == 1 and evolve.current_version(out / "tips", "crewmate") == 1


def test_coach_failure_keeps_version(fake, monkeypatch, brain):
    monkeypatch.setattr(run_batch, "post_json", lambda *a, **k: (_ for _ in ()).throw(OSError("つながらない")))
    _run("evo3", brain, 3)
    out = fake / "batch" / "evo3"
    assert [json.loads((out / f"game_{i:03d}" / "tips_used.json").read_text())["version"] for i in (1, 2, 3)] == [0, 0, 0]
    log = [json.loads(x) for x in (out / "evolve_log.jsonl").read_text().splitlines()]
    assert log[0]["ok"] is False and "つながらない" in log[0]["error"]
    assert "版 0 のまま続ける" in (out / "batch.log").read_text()


def test_frozen_version_is_recorded(fake):
    run_batch.main(["--name", "frozen", "--condition", "parity", "--games", "1", "--rest-sec", "0",
                    "--", "--brain-crew-style", "tips", "--brain-tips-dir", "/x/tips", "--brain-tips-version", "3"])
    out = fake / "batch" / "frozen"
    used = json.loads((out / "game_001" / "tips_used.json").read_text())
    assert used == {"version": 3, "role": None, "evolving": False, "tips_dir": "/x/tips"}
    assert json.loads((out / "results.jsonl").read_text())["tips_version"] == 3


@pytest.mark.parametrize("rest, msg", [
    (["--floor", "free"], "--meeting brain"),
    (["--meeting", "brain", "--brain-crew-style", "minimal"], "--brain-crew-style"),
    (["--meeting", "brain", "--brain-tips-version", "2"], "--brain-tips-version"),
])
def test_evolve_args_checked(rest, msg, capsys):
    with pytest.raises(SystemExit):
        run_batch.parse(["--name", "x", "--condition", "parity", "--games", "1", "--evolve-role", "crewmate", "--", *rest])
    assert msg in capsys.readouterr().err


def test_summary_splits_by_tips_version(tmp_path):
    from mineland.aria import batch
    for name, v in (("a/game_001", 0), ("a/game_002", 0), ("b/game_001", 8)):
        make_game(tmp_path / name)
        (tmp_path / name / "tips_used.json").write_text(json.dumps({"version": v}))
    make_game(tmp_path / "c/game_001")
    rows = [batch.game_row(g) for g in batch.find_games([str(tmp_path / x) for x in "abc"])]
    text = batch.summarize(rows)
    assert "| parity | 1 / 1 |" in text and "| parity・tips 版 0 | 2 / 2 |" in text and "| parity・tips 版 8 | 1 / 1 |" in text
