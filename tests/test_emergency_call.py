"""緊急会議を開く判断（mineland/aria/emergency_call.py）のテスト"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import emergency_call as ec, trust_store as ts  # noqa: E402

OFFICIAL = """You can call an EMERGENCY MEETING.
- You suspect someone strongly based on what you've seen

Do NOT call a meeting if:
- You have no evidence or observations to share
- A meeting was called recently (waste of time)
Look at the RGB screenshot and your observations.
"""


class Memory:
    def __init__(self):
        self.entries = []

    def get_context(self, name):
        return "[Player Beliefs]"

    def add_module_entry(self, module, entry):
        self.entries.append((module, entry))


class Emergency:
    """公式の判断の代わり：渡された文を覚え、answer のとおりに開く"""

    def __init__(self):
        self.seen, self.answer = [], False

    def run(self, game_state, state_builder, memory, verbose=False):
        self.seen.append(memory.get_context("emergency"))
        memory.add_module_entry("emergency", {"tick": game_state.tick, "action": "call" if self.answer else "skip"})
        return {"code": "press"} if self.answer else None


@pytest.fixture
def world(tmp_path):
    em, sv = Emergency(), NS(obs=None)
    sv.get_last_observation = lambda: sv.obs
    steve = NS(bot_name="Steve", role="crewmate", emergency_module=em, surveillance_module=sv)
    jason = NS(bot_name="Jason", role="imposter", emergency_module=Emergency(), surveillance_module=NS())
    mod = NS(_VLM_SYSTEM_CREWMATE=OFFICIAL)
    assert ec.install([steve, jason], tmp_path, mod) == ["Steve"]
    d = tmp_path / "agents" / "Steve"
    d.mkdir(parents=True)
    (d / ts.MEETINGS_FILE).write_text("会議1（tick 900 開始。Noah が James の死体を通報）\n会議1 #1 Jason：古い話\n会議1 結果：誰も追放されなかった\n\n"
                                      "会議2（tick 2000 開始。Noah が Ethan の死体を通報）\n会議2 #1 Jason：ずっと Admin にいた\n"
                                      "会議2 結果：誰も追放されなかった\n", encoding="utf-8")
    (d / ts.HISTORY_FILE).write_text("".join(f"{i} [Storage] 移動：{i} 行目\n" for i in range(50)), encoding="utf-8")
    return NS(root=tmp_path, em=em, sv=sv, mod=mod, mem=Memory(), sb=NS(_meeting_count=2), agent=steve)


def scan_end(w, tick):
    """見張りが終わったときの公式の流れ（目に留まったものがあれば判断する）"""
    if w.agent.surveillance_module.get_last_observation():
        return w.agent.emergency_module.run(NS(tick=tick), w.sb, w.mem)
    return None


def trust(w, tick, when, reason="", **t):
    ts.record(w.root, "Steve", tick, when, t, {k: reason for k in t} if reason else {})


def test_prompt(world):
    text = world.mod._VLM_SYSTEM_CREWMATE
    assert "still unsolved" in text and "called recently" not in text and "only repeat" in text
    assert "Look at the RGB screenshot and your observations." in text      # 公式がこの文を置き換えることがある
    assert ec.patch_prompt(world.mod, enable=False) and world.mod._VLM_SYSTEM_CREWMATE == OFFICIAL
    assert not ec.patch_prompt(NS(_VLM_SYSTEM_CREWMATE="別の文"))


def test_context(world):
    trust(world, 2100, "vote", "話が合わない", Jason=45, Noah=60)
    world.sv.obs = "Jason near a wall"
    scan_end(world, 2500)
    seen = world.em.seen[0]
    assert seen.startswith("[Player Beliefs]") and "Jason: 45 (話が合わない)" in seen
    assert "ずっと Admin にいた" in seen and "古い話" not in seen and "会議2 結果" in seen
    assert "49 行目" in seen and " 19 行目" not in seen
    assert world.mem.entries == [("emergency", {"tick": 2500, "action": "skip", "trigger": "scan"})]


def test_trust_drop_makes_them_think_once(world):
    trust(world, 2100, "vote", Jason=50, Noah=60)
    assert scan_end(world, 2200) is None and not world.em.seen            # 何も目に留まらず、信頼度も変わらない
    trust(world, 2300, "explore", Jason=38, Noah=60)
    scan_end(world, 2310)
    assert not world.em.seen                                              # 下がり方が小さい
    trust(world, 2900, "explore", "Admin にいなかった", Jason=25, Noah=60)  # 少しずつでも、会議のあとから 25 下がった
    scan_end(world, 2910)
    assert len(world.em.seen) == 1 and "Jason 50 -> 25 (Admin にいなかった)" in world.em.seen[0]
    assert world.mem.entries[-1][1]["trigger"] == "trust"
    scan_end(world, 3000)
    assert len(world.em.seen) == 1                                        # 同じきっかけでは 1 回だけ
    trust(world, 3500, "explore", "まただ", Jason=5, Noah=60)
    scan_end(world, 3510)
    assert len(world.em.seen) == 2


def test_once_per_game(world):
    world.sv.obs, world.em.answer = "blood", True
    assert scan_end(world, 2500)
    assert scan_end(world, 2600) is None                                  # 歩いている間
    assert scan_end(world, 2500 + ec.RETRY_TICKS)                         # 会議が始まらなかったので、もう一度
    world.sb._meeting_count = 3
    assert scan_end(world, 9000) is None and len(world.em.seen) == 2      # 開けたので、もう考えない


def test_missing_files(tmp_path):
    assert ec.build_context(tmp_path / "nobody") == ""
