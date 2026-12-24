"""緊急会議の処理（brain/emergency.py と会議サーバー）のテスト。偽物のモデルで回す（API なし）。

    cd brain && python -m pytest tests/test_emergency.py -q      （deepagents 環境で）
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

os.environ["BRAIN_FAKE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("deepagents")
pytest.importorskip("poml")

import emergency  # noqa: E402
import meeting_server as ms  # noqa: E402

ROLES = {"Olivia": "crewmate", "Steve": "crewmate", "Jason": "imposter", "James": "imposter", "Noah": "crewmate"}
WHY = "I saw Jason standing over something red."


def add(root, name, fname, row):
    p = root / "system" / name / fname
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def meeting_start(root, tick, trigger):
    for n in ROLES:
        add(root, n, "history.jsonl", {"tick": tick, "kind": "meeting_start", "data": {"trigger": trigger}})


def call(root, name, tick, why=WHY, action="call"):
    add(root, name, "modules.jsonl", {"module": "emergency", "tick": tick, "action": action, "reasoning": why})


def start(root, **opts):
    ms.GAMES.clear()
    ms.game_start(ms.StartRequest(run_id="e", history_root=str(root), options=ms.GameOptions(floor="free", **opts),
                                  players=[ms.PlayerInfo(name=n, role=r) for n, r in ROLES.items()]))
    return ms.GAMES["e"]


def st(tick=2000, meeting=1, **kw):
    kw.setdefault("alive", [n for n in ROLES if n not in kw.get("dead", [])])
    return ms.MeetingState(run_id="e", meeting=meeting, tick=tick, **kw)


def test_find(tmp_path):
    s = tmp_path / "system"
    meeting_start(tmp_path, 2000, "emergency")
    assert emergency.find(s, list(ROLES), 2005).opener == ""      # 開いた記録がない
    call(tmp_path, "Steve", 1900, action="skip")
    call(tmp_path, "Noah", 500)                                   # 古すぎる
    call(tmp_path, "Olivia", 1700)
    em = emergency.find(s, list(ROLES), 2005)
    assert (em.opener, em.reason, em.tick) == ("Olivia", WHY, 2000)
    # 2 人が開こうとしていたら、ボタンの近くにいた人
    call(tmp_path, "Steve", 1950)
    for n, pos in (("Olivia", [90, 66, 76]), ("Steve", [126, 65, 75])):
        add(tmp_path, n, "track.jsonl", {"tick": 1995, "pos": pos})
        add(tmp_path, n, "track.jsonl", {"tick": 2000, "pos": [87, 66, 76]})   # 始まると席に移される
    assert emergency.find(s, list(ROLES), 2005).opener == "Olivia"
    # 会議サーバーへの最初の連絡は、始まってから 300 tick ほど遅れる（長いと 700）
    assert all(emergency.find(s, list(ROLES), 2000 + lag).opener == "Olivia" for lag in (201, 300, 700))
    # 終わった会議は、次の会議のものとみなさない
    add(tmp_path, "Olivia", "history.jsonl", {"tick": 5000, "kind": "meeting_end", "data": {}})
    assert emergency.find(s, list(ROLES), 9000) is None


def test_recorded_opener_wins(tmp_path):
    add(tmp_path, "Noah", "history.jsonl", {"tick": 2000, "kind": "meeting_start", "data": {"trigger": "emergency", "opener": "Steve"}})
    call(tmp_path, "Olivia", 1900)
    call(tmp_path, "Steve", 1800, why="mine")
    em = emergency.find(tmp_path / "system", list(ROLES), 2300)
    assert (em.opener, em.reason) == ("Steve", "mine")


@pytest.mark.parametrize("lag", [300, 700])
def test_real_delay_still_tells_who_opened(tmp_path, lag):
    meeting_start(tmp_path, 2000, "emergency")
    call(tmp_path, "Olivia", 1700)
    g = start(tmp_path)
    late = st(tick=2000 + lag)
    m = g.meeting_for(late)
    assert "Olivia が緊急会議を開いた" in m.header
    assert "まず Olivia に、なぜ開いたのか" in ms.system_prompt(g, "Steve", late, "speak")


def test_unknown_start_is_warned_once(tmp_path, capsys):
    g = start(tmp_path)
    for t in (2000, 2100, 2300, 2400):
        g.meeting_for(st(tick=t))
    assert capsys.readouterr().out.count("記録から分からなかった") == 1


def test_report_meeting_is_unchanged(tmp_path):
    meeting_start(tmp_path, 2000, "report")
    call(tmp_path, "Olivia", 1700)
    g = start(tmp_path)
    g.meeting_for(st())                                           # 通報者が届いていなくても緊急会議とは言わない
    assert g.meetings[0].emergency is None and "【この会議】" not in ms.system_prompt(g, "Steve", st(), "speak")


def test_late_report_cancels(tmp_path):
    meeting_start(tmp_path, 2000, "emergency")
    g = start(tmp_path)
    g.meeting_for(st())
    assert g.meetings[0].emergency
    g.meeting_for(st(tick=2010, reporter="Steve", body="Noah"))
    assert g.meetings[0].emergency is None


def test_prompts(tmp_path):
    meeting_start(tmp_path, 2000, "emergency")
    call(tmp_path, "Olivia", 1700)
    g = start(tmp_path)
    m = g.meeting_for(st())
    assert "Olivia が緊急会議を開いた" in m.header
    crew, own, imp = (ms.system_prompt(g, n, st(), "speak") for n in ("Steve", "Olivia", "Jason"))
    fact = "これは Olivia が開いた緊急会議で、死体の通報で始まったのではない。"
    assert all(fact in x and "新しく死亡が分かった人はいない" in x for x in (crew, own, imp))
    assert "まず Olivia に、なぜ開いたのか" in crew and "skip に投票する" in crew
    assert "あなたが開いたので" in own
    assert "なぜ開いたのか" not in imp and "追放せず skip" not in imp
    assert all(WHY not in x for x in (crew, own, imp))
    assert "追放せず skip" in ms.system_prompt(g, "Steve", st(), "vote")
    # 前の会議のあとに死亡者がいれば、skip は勧めない（前から死んでいる人は数えない）
    g.meeting_for(st(dead=["James"]))
    meeting_start(tmp_path, 6000, "emergency")
    s2 = st(tick=6000, meeting=2, dead=["James", "Noah"])
    g.meeting_for(s2)
    crew = ms.system_prompt(g, "Steve", s2, "speak")
    assert "新しく死亡が分かった人：Noah（" in crew and "追放せず skip" not in crew and "必ず聞く" in crew


def test_option_off(tmp_path):
    meeting_start(tmp_path, 2000, "emergency")
    call(tmp_path, "Olivia", 1700)
    g = start(tmp_path, emergency=False)
    g.meeting_for(st())
    assert g.meetings[0].header == "会議1" and "【この会議】" not in ms.system_prompt(g, "Steve", st(), "speak")


def run_free(seconds=20):
    chat, t0, done = [], time.time(), False
    while not done and time.time() - t0 < seconds:
        r = ms.free(st(tick=2000 + int((time.time() - t0) * 20), chat=[ms.ChatLine(**c) for c in chat]))
        chat += [{"speaker": x.speaker, "message": x.message} for x in r.messages]
        done = r.done or len(chat) >= 3
        time.sleep(0.05)
    return chat


def test_opener_speaks_first(tmp_path):
    meeting_start(tmp_path, 2000, "emergency")
    call(tmp_path, "Olivia", 1700)
    g = start(tmp_path)
    chat = run_free()
    assert chat[0]["speaker"] == "Olivia" and {c["speaker"] for c in chat} - {"Olivia"}
    log = {n: (g.root / "system" / "brain" / f"{n}.jsonl") for n in ROLES}
    first = json.loads(log["Olivia"].read_text(encoding="utf-8").splitlines()[0])
    assert WHY in first["prompt"]
    for n in ROLES:                                               # 理由は本人にしか渡らない
        if n != "Olivia" and log[n].exists():
            assert WHY not in log[n].read_text(encoding="utf-8")


def test_others_speak_when_the_opener_cannot(tmp_path, monkeypatch):
    meeting_start(tmp_path, 2000, "emergency")
    call(tmp_path, "Olivia", 1700)
    start(tmp_path)
    orig = ms.run_turn
    tries = []

    def broken(g, name, *a, **k):
        if name == "Olivia":
            tries.append(name)
            raise RuntimeError("つながらない")
        return orig(g, name, *a, **k)
    monkeypatch.setattr(ms, "run_turn", broken)
    chat = run_free()
    assert len(tries) >= ms.OPENER_TRIES and chat and chat[0]["speaker"] != "Olivia"
