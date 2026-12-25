"""版ごとの言い換え（wording.json）と、当事者として書いた v7 系のプロンプトのテスト（API なし）。

    cd brain && python -m pytest tests/test_wording.py -q      （deepagents 環境で。poml が要る）
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest

os.environ["BRAIN_FAKE"] = "1"
BRAIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRAIN))
pytest.importorskip("deepagents")
pytest.importorskip("poml")

import core  # noqa: E402
import emergency  # noqa: E402
import meeting_server as ms  # noqa: E402
import prompt_render as pr  # noqa: E402
import replay_meeting as rm  # noqa: E402
from langchain_core.utils.function_calling import convert_to_openai_tool  # noqa: E402

ROLES = {"Olivia": "crewmate", "Steve": "crewmate", "Noah": "crewmate", "Jason": "imposter", "James": "imposter"}
TRY = BRAIN / "prompts_try"
FRAME = re.compile(r"ゲーム|プレイヤー|Among Us|遊ん|クルー")


@pytest.fixture(autouse=True)
def restore():
    old = pr.PROMPTS_DIR
    yield
    pr.set_prompts_dir(old)
    ms.GAMES.clear()


def everything(version: str, who: str, tmp: Path, floor: str = "qa") -> dict:
    """その版で who に渡る文（system・話したい度・会議の始めの信頼度・ツールの説明・記録）"""
    pr.set_prompts_dir(TRY / version)
    root = tmp / version
    ms.GAMES.clear()
    ms.game_start(ms.StartRequest(run_id="w", history_root=str(root), options=ms.GameOptions(
        floor=floor, crew_style="tips", tips_version=0), players=[ms.PlayerInfo(name=n, role=r) for n, r in ROLES.items()]))
    g = ms.GAMES["w"]
    st = ms.MeetingState(run_id="w", meeting=1, tick=2000, alive=[n for n in ROLES if n != "Steve"], dead=["Steve"])
    m = g.meeting_for(st)
    m.emergency = emergency.Emergency(2000, "Olivia", "怪しい人を見た")
    d = g.agent_dir(who)
    (d / "history.log").write_text("ゲームが始まった。Cafeteria にいた\n", encoding="utf-8")
    role, mate = ROLES[who], g.teammate(who) if ROLES[who] == "imposter" else ""
    others = [n for n in st.alive if n != who]
    sit = g.emergency_text("", st, guide=False)
    ctx = core.TrustCtx(root=g.root, owner=who, targets=others)
    tools = core.reword_tools(role, [core.make_vote(who, st.alive, g.book, trust=ctx), core.make_qa_speak(who, g.book, "ask", others, trust=ctx),
                                     core.make_speak(who, g.book, st.alive, trust=ctx), core.make_speak(who, g.book)])
    return {"speak": ms.system_prompt(g, who, st, "speak"), "vote": ms.system_prompt(g, who, st, "vote"),
            "bid": "\n".join(core.bid_messages(who, role, [], 0, None, mate, situation=sit)),
            "trust": "\n".join(core.trust_start_messages(who, role, mate, "", {}, others, sit)),
            "tools": json.dumps([convert_to_openai_tool(t) for t in tools], ensure_ascii=False),
            "records": ms.records_text(g, who, m)}


@pytest.mark.parametrize("who", ["Olivia", "Jason"])
def test_v7_has_no_game_frame(who, tmp_path):
    for k, text in everything("v7", who, tmp_path).items():
        assert not FRAME.search(text), (k, FRAME.search(text).group(0), text)


def test_v7_vote_turn_swaps_the_rule(tmp_path):
    x = everything("v7", "Jason", tmp_path)
    assert "今は投票の時間で" in x["vote"] and "speak ツールで各ターン" not in x["vote"]
    assert "船はあなたたちのものになる" in x["speak"] and "本能" in x["speak"]


def test_mixed_versions_change_one_role_only(tmp_path):
    """v7_crew のインポスターと v7_imp のクルーは v6 と 1 文字も違わない。変えた側は v7 と同じ"""
    for who, same_v6, same_v7 in (("Jason", "v7_crew", "v7_imp"), ("Olivia", "v7_imp", "v7_crew")):
        for a, b in ((same_v6, "v6"), (same_v7, "v7")):
            assert everything(a, who, tmp_path / "a") == everything(b, who, tmp_path / "b")


def test_no_wording_file_changes_nothing():
    pr.set_prompts_dir(TRY / "v6")
    assert pr.reword("crewmate", "ゲームのプレイヤー") == "ゲームのプレイヤー"


def test_feeling_speeches():
    m = rm.metrics([("Olivia", "怖いよ、次は私かも"), ("Noah", "Admin にいた"), ("Jason", "疑われて悲しい")], {}, None, ROLES, {})
    assert m["crew_feeling_speeches"] == 1 and m["imposter_feeling_speeches"] == 1
