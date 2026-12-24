"""会議のデモ（brain/replay_meeting.py）のテスト。小さな試合のフォルダを作り、偽物のモデルで会議 2 を回す（API なし）。

    cd brain && python -m pytest tests/test_replay_meeting.py -q      （deepagents 環境で。poml が要る）
"""

import json
import os
import shutil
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


def test_replay_qa_with_fake_model(game, tmp_path):
    out = tmp_path / "qa"
    assert rm.main([str(game), "--meeting", "2", "--fake", "--floor", "qa", "--out", str(out)]) == 0
    (mdir,) = list(out.iterdir())
    rec = json.loads((mdir / "rep1" / "replay.json").read_text(encoding="utf-8"))
    assert rec["options"]["floor"] == "qa" and "総括が終わった" in rec["end_reason"]
    assert len(rec["speeches"]) == rec["qa"]["speeches"] >= 6 and rec["qa"]["plan_kept"] == 3
    assert "宣言どおりの票 3/3" in (mdir / "summary.md").read_text(encoding="utf-8")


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
    assert "| Actual |" in summary and "| Replay 1 |" in summary
    # 元の試合のフォルダは書き換えない
    assert not (game / "history" / "agents" / "James" / "meetings.log").exists()


def test_classify_speech():
    names = ["James", "Noah", "Ethan", "Olivia"]
    c = rm.classify_speech
    assert c("Olivia", "Noah の経路は不自然です", names) == {"suspect": True, "ask": False, "declare": []}
    assert c("Olivia", "Noah の説明は私の記録と矛盾しない", names)["suspect"] is False          # 打ち消し
    assert c("Olivia", "Ethan、そこからどこへ向かったか説明できますか？", names)["ask"] is True
    assert c("Olivia", "食い違いが気になる。私は James に投票します", names)["declare"] == ["James"]
    assert c("Olivia", "現時点の投票意向は James です", names)["declare"] == ["James"]
    assert c("Olivia", "Noah に入れる。いや Ethan に投票する", names)["declare"] == ["Noah", "Ethan"]
    assert c("Olivia", "私（Olivia）に投票しないで", names)["declare"] == []                 # 自分の名前は除く


def test_declare_metrics():
    roles = {"A": "crewmate", "B": "crewmate", "C": "crewmate", "X": "imposter", "Y": "imposter"}
    speeches = [("X", "A に投票します"), ("A", "X が怪しい。X に投票する"), ("B", "C に投票する"), ("B", "やっぱり X に入れる"),
                ("C", "Y、説明してください")]
    m = rm.metrics(speeches, {"A": "X", "B": "X", "C": "Y", "X": "A", "Y": "A"}, "X", roles,
                   {"alive": list(roles)})
    assert m["first_declare"] == "X→A" and m["first_declare_by"] == "imposter" and m["first_declare_on_imposter"] is False
    assert m["crew_declarers"] == 2 and m["crew_declare_hits"] == 2      # B は最後に X と言い直した
    assert m["crew_ask_speeches"] == 1 and m["imposter_declare_speeches"] == 1
    assert m["crew_suspect_speeches"] == 3 and m["crew_silent"] == 0


def test_suspect_speech_needs_a_word_and_another_name():
    names = ["Ethan", "Noah", "Olivia"]
    assert rm.suspect_speech("Olivia", "Ethan が怪しいと思う", names)
    assert rm.suspect_speech("Olivia", "今回は Noah に投票します", names)
    assert not rm.suspect_speech("Olivia", "6555 頃に Communications で Ethan を見た", names)   # 目撃の報告だけ
    assert not rm.suspect_speech("Olivia", "私が怪しく見えるかもしれない", names)               # ほかの人の名前がない


def test_compare_prompt_versions(game, tmp_path):
    """--prompts に並べると、版ごとのフォルダと compare.md ができる。版の文面が実際に切り替わる"""
    import prompt_render
    alt = tmp_path / "alt"
    shutil.copytree(prompt_render.DEFAULT_PROMPTS_DIR, alt, ignore=shutil.ignore_patterns("*.md"))
    out = tmp_path / "replay"
    try:
        assert rm.main([str(game), "--meeting", "1", "--fake", "--free-time", "2", "--repeat", "2",
                        "--prompts", "now", str(alt), "--out", str(out)]) == 0
    finally:
        prompt_render.set_prompts_dir(prompt_render.DEFAULT_PROMPTS_DIR)
    (mdir,) = list(out.iterdir())
    assert {p.name for p in mdir.iterdir()} == {"now", "alt", "compare.md"}
    for v in ("now", "alt"):
        assert (mdir / v / "summary.md").is_file()
        assert sorted(p.name for p in (mdir / v).glob("rep*")) == ["rep1", "rep2"]
    rec = json.loads((mdir / "alt" / "rep1" / "replay.json").read_text(encoding="utf-8"))
    assert rec["prompts"]["dir"] == str(alt)
    compare = (mdir / "compare.md").read_text(encoding="utf-8")
    assert "| now | 2 |" in compare and "| alt | 2 |" in compare
    # 数え直し（会議は回さない）。replay.json の metrics と compare.md が書き直される
    (mdir / "compare.md").unlink()
    assert rm.main([str(game), "--recount", str(mdir)]) == 0
    assert "| now | 2 |" in (mdir / "compare.md").read_text(encoding="utf-8")
    assert "crew_declarers" in json.loads((mdir / "now" / "rep1" / "replay.json").read_text(encoding="utf-8"))["metrics"]


def test_is_broken_from_vote_errors():
    err = {"target": "skip", "reason": "", "error": "OpenAIConnectionError: Connection error."}
    ok = {"target": "Jason", "reason": "", "error": None}
    assert rm.is_broken({"votes": {"A": err, "B": err, "C": ok}})          # 前の版の replay.json（broken なし）
    assert not rm.is_broken({"votes": {"A": err, "B": ok, "C": ok}})       # 1 人だけのエラーは数える
    assert not rm.is_broken({"votes": {"A": err, "B": err}, "broken": False})
    assert rm.resume_args(["g", "--meeting", "2", "--out", "x", "--resume", "old"], Path("new")) == \
        ["g", "--meeting", "2", "--resume", "new"]


def test_stops_after_two_broken_runs_and_resumes(game, tmp_path, monkeypatch):
    """接続エラーの回が 2 回続いたら止まり、--resume で続きから回す。接続エラーの回は数えずに回し直す"""
    import meeting_server as ms
    real_vote = ms.vote

    def broken_vote(st):
        return ms.VoteResponse(vote="skip", reason="", error="OpenAIConnectionError: Connection error.")
    out = tmp_path / "replay"
    args = [str(game), "--meeting", "2", "--fake", "--free-time", "1", "--repeat", "3", "--out", str(out)]
    monkeypatch.setattr(ms, "vote", broken_vote)
    assert rm.main(args) == 3
    (mdir,) = list(out.iterdir())
    assert sorted(p.name for p in mdir.glob("rep*")) == ["rep1", "rep2"]
    rec = json.loads((mdir / "rep2" / "replay.json").read_text(encoding="utf-8"))
    assert rec["broken"] is True and rec["vote_errors"] == 3
    assert "接続エラーで数えなかった回：rep1・rep2" in (mdir / "summary.md").read_text(encoding="utf-8")

    monkeypatch.setattr(ms, "vote", real_vote)
    assert rm.main(rm.resume_args(args, mdir)) == 0
    assert list(out.iterdir()) == [mdir]                       # 新しいフォルダは作らない
    for i in (1, 2, 3):
        assert json.loads((mdir / f"rep{i}" / "replay.json").read_text(encoding="utf-8"))["broken"] is False
    summary = (mdir / "summary.md").read_text(encoding="utf-8")
    assert "接続エラー" not in summary and "| Replay 3 |" in summary


def test_crew_tips_reach_only_the_crew(game, tmp_path):
    """--crew-style tips：クルーだけに tips の版が渡る。インポスターは minimal のまま"""
    import core
    import meeting_server as ms
    seen = {}
    real = core.crew_prompt

    def spy(name, style="minimal", tips_text="", *args, **kw):
        seen[name] = (style, tips_text)
        return real(name, style, tips_text, *args, **kw)
    out = tmp_path / "replay"
    try:
        core.crew_prompt = spy
        assert rm.main([str(game), "--meeting", "2", "--fake", "--free-time", "1", "--out", str(out),
                        "--crew-style", "tips", "--tips-version", "0"]) == 0
    finally:
        core.crew_prompt = real
    (mdir,) = list(out.iterdir())
    opts = json.loads((mdir / "rep1" / "replay.json").read_text(encoding="utf-8"))["game_options"]
    assert (opts["crew_style"], opts["imposter_style"], opts["tips_version"]) == ("tips", "minimal", 0)
    assert seen and all(st == "tips" and core.DEFAULT_TIPS["crewmate"][0] in tx for st, tx in seen.values())
    assert set(seen) <= {p for p, r in ROLES.items() if r == "crewmate"}


def run_tips(game, out, *args):
    """デモを 1 回回し、(名前 → system に入った tips の版の文, replay.json, summary.md) を返す"""
    import core
    seen, reals = {}, (core.crew_prompt, core.imposter_prompt)

    def crew(name, style="minimal", tips_text="", *a, **k):
        seen[name] = tips_text if style == "tips" else ""
        return reals[0](name, style, tips_text, *a, **k)

    def imp(name, mate, style="minimal", tips_text="", *a, **k):
        seen[name] = tips_text if style == "tips" else ""
        return reals[1](name, mate, style, tips_text, *a, **k)
    try:
        core.crew_prompt, core.imposter_prompt = crew, imp
        assert rm.main([str(game), "--meeting", "2", "--fake", "--free-time", "1", "--out", str(out), *args]) == 0
    finally:
        core.crew_prompt, core.imposter_prompt = reals
    (mdir,) = list(out.iterdir())
    return (seen, json.loads((mdir / "rep1" / "replay.json").read_text(encoding="utf-8")),
            (mdir / "summary.md").read_text(encoding="utf-8"))


def test_imposter_tips_with_its_own_version(game, tmp_path):
    import core
    v = {h["version"]: h["tips"] for h in json.loads((rm.BRAIN / "tips" / "imposter.json").read_text(encoding="utf-8"))["history"]}
    seen, rec, md = run_tips(game, tmp_path / "both", "--crew-style", "tips", "--tips-version", "0",
                             "--imposter-style", "tips", "--imposter-tips-version", "10")
    assert core.DEFAULT_TIPS["crewmate"][0] in seen["James"]
    assert all(v[10][0] in seen[p] and core.DEFAULT_TIPS["crewmate"][0] not in seen[p] for p in ("Jason", "Olivia"))
    assert "tips：クルー 版 0・インポスター 版 10" in md and rec["game_options"]["imposter_tips_version"] == 10


def test_imposter_tips_only(game, tmp_path):
    import core
    seen, _, md = run_tips(game, tmp_path / "imp", "--imposter-style", "tips", "--tips-version", "0")
    assert seen["James"] == "" and all(core.DEFAULT_TIPS["imposter"][0] in seen[p] for p in ("Jason", "Olivia"))
    assert "tips：クルー なし・インポスター 版 0" in md


def test_unknown_tips_version_stops_before_running(game, tmp_path):
    with pytest.raises(SystemExit, match="版 99 がない"):
        rm.main([str(game), "--meeting", "2", "--fake", "--out", str(tmp_path / "x"), "--imposter-style", "tips",
                 "--imposter-tips-version", "99"])
    assert not (tmp_path / "x").exists()
