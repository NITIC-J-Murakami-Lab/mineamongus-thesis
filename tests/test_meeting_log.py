"""会議の発言と投票の書き出し（mineland/aria/meeting_log.py）のテスト"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import meeting_log as ml  # noqa: E402


class Mod:
    def __init__(self, res):
        self.res, self.extra = res, "元の属性"

    def run(self, *a, **k):
        return self.res


def test_speech_and_vote_are_written(tmp_path, capsys):
    state = {"tick": 100, "meeting": 1}
    a = NS(bot_name="Steve", meeting_module=Mod({"code": "x", "metadata": {"said": "James が怪しい|本当"}}),
           vote_module=Mod({"code": "y", "metadata": {"voted_for": "James", "brain": True}}))
    b = NS(bot_name="Noah", meeting_module=Mod(None), vote_module=Mod({"metadata": {}}))
    ml.install([a, b], tmp_path, lambda: state["tick"], lambda: state["meeting"])
    ml.install([a, b], tmp_path, lambda: 0, lambda: 0)          # 2回呼んでも二重に包まない
    assert a.meeting_module.run()["code"] == "x" and a.meeting_module.extra == "元の属性"
    b.meeting_module.run(); b.vote_module.run()                  # 発言なし・票なしは書かない
    state.update(tick=300)
    a.vote_module.run()
    state.update(tick=900, meeting=2)
    a.meeting_module.run()
    rows = [json.loads(l) for l in (tmp_path / "system" / "meetings.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["meeting"], r["kind"], r["who"], r["source"]) for r in rows] == [
        (1, "speak", "Steve", "aria"), (1, "vote", "Steve", "brain"), (2, "speak", "Steve", "aria")]
    md = (tmp_path / "system" / "meetings.md").read_text(encoding="utf-8")
    assert "## 会議1" in md and "## 会議2" in md and "| 1 | 100 | 発言 | Steve | James が怪しい｜本当 | aria |" in md
    assert "[MeetingLog] 会議1 発言 Steve: James が怪しい|本当（aria）" in capsys.readouterr().out


def test_meeting_no_from_recorders():
    env = NS(recorders={"A": NS(_meeting_no=1), "B": NS(_meeting_no=2)})
    assert ml.meeting_no_from(env) == 2 and ml.meeting_no_from(NS()) is None


def test_free_floor_speech_is_written(tmp_path):
    # 自由発言（--floor free）は会議モジュールを通らず BrainBridge.free_speech_code で流れる（game6・game8 で残っていなかった）
    from mineland.aria.brain_meeting import BrainBridge

    class Adapter:
        @staticmethod
        def build_chat_js(text):
            return f"bot.chat('{text}')"

    bridge = BrainBridge(client=NS(), adapter=Adapter, players=["Michael"])
    log = ml.install([], tmp_path, lambda: 2598, lambda: 1, bridge=bridge)
    agent = NS(bot_name="Michael", state_builder=None, memory=None)
    code = bridge.free_speech_code(agent, "Jason に\n20 秒ついてこられた")
    assert code == "bot.chat('Jason に 20 秒ついてこられた')"
    assert [(r["kind"], r["who"], r["text"], r["source"]) for r in log.rows] == [
        ("speak", "Michael", "Jason に 20 秒ついてこられた", "brain-free")]
    assert "| 1 | 2598 | 発言 | Michael | Jason に 20 秒ついてこられた | brain-free |" in \
        (tmp_path / "system" / "meetings.md").read_text(encoding="utf-8")


def test_free_floor_speech_survives_a_broken_log(tmp_path):
    from mineland.aria.brain_meeting import BrainBridge
    bridge = BrainBridge(client=NS(), adapter=NS(build_chat_js=lambda t: "js"), players=[])
    bridge.on_speech = lambda who, text: 1 / 0                 # 記録が壊れても発言は流す
    assert bridge.free_speech_code(NS(bot_name="A", state_builder=None, memory=None), "hi") == "js"
