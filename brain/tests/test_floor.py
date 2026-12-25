"""挙手制の会議の部品（core.py の FloorRules・bid_messages・parse_bid・ask_bid・choose_speaker・speak の指名）"""

import random
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402

R = core.FloorRules()


def test_parse_bid():
    assert core.parse_bid('{"want": 7, "reason": "反論したい"}') == (7.0, "反論したい")
    assert core.parse_bid('```json\n{"want": 12, "reason": "x"}\n```') == (10.0, "x")   # 0〜10 に収める
    assert core.parse_bid("8 くらい")[0] == 8.0
    assert core.parse_bid("わからない")[0] is None


def test_nominee_gets_bonus_and_last_speaker_penalty():
    who, scores = core.choose_speaker({"Steve": 6, "James": 5, "Olivia": 7}, {}, "Olivia", "James", R, random.Random(0))
    assert scores == {"Steve": 6.0, "James": 8.0, "Olivia": 4.0}
    assert who == "James"


def test_quiet_room_ends_discussion_and_caps():
    assert core.choose_speaker({"Steve": 2, "James": 1}, {}, None, None, R, random.Random(0))[0] is None
    # 指名で quiet を超えれば話す
    assert core.choose_speaker({"Steve": 1, "James": 1}, {}, None, "Steve", R, random.Random(0))[0] == "Steve"
    # 上限に達した人と、手を挙げられなかった人（None）は選ばない
    who, scores = core.choose_speaker({"Steve": 9, "James": None, "Ethan": 4}, {"Steve": R.max_per_player},
                                      None, None, R, random.Random(0))
    assert who == "Ethan" and set(scores) == {"Ethan"}


def test_ties_are_broken_by_rng():
    picks = {core.choose_speaker({"A": 5, "B": 5}, {}, None, None, R, random.Random(i))[0] for i in range(20)}
    assert picks == {"A", "B"}


def test_bid_messages_mention_nomination_and_mate():
    system, user = core.bid_messages("James", "imposter", ["Steve：James は Admin にいた"], 1, "Steve", "Olivia", "・Steve：疑い 0.7")
    assert "相方のインポスターは Olivia" in system and '"want"' in system
    assert "Steve があなたを指名" in user and "1 回話した" in user and "疑い 0.7" in user


def test_ask_bid_survives_model_errors():
    ok = NS(invoke=lambda msgs: NS(content='{"want": 4, "reason": "様子見"}'))
    assert core.ask_bid(ok, "s", "u")[:2] == (4.0, "様子見")

    def boom(msgs):
        raise RuntimeError("down")
    want, reason, _ = core.ask_bid(NS(invoke=boom), "s", "u")
    assert want is None and "RuntimeError" in reason


def test_speak_with_nomination():
    book = core.TurnBook()
    speak = core.make_speak("Steve", book, ["Steve", "James", "Olivia"])
    assert "自分は指名できない" in speak.invoke({"text": "やあ", "nominate": "Steve"})
    assert "指名できない" in speak.invoke({"text": "やあ", "nominate": "Noah"})
    assert "James を指名した" in speak.invoke({"text": "James、どこにいた？", "nominate": "James"})
    assert book.spoken["Steve"] == "James、どこにいた？" and book.nominated["Steve"] == "James"
    # 発言順の会議（nominees なし）では nominate はない
    plain = core.make_speak("James", core.TurnBook())
    assert "nominate" not in plain.args
