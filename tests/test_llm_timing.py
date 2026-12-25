"""LLM の呼び出しの計測（mineland/aria/llm_timing.py）のテスト。langchain_core がなければ飛ばす"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("langchain_core")
from langchain_core.language_models.fake_chat_models import FakeListChatModel  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402

from mineland.aria import llm_timing  # noqa: E402


def _rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_calls_and_decisions_are_recorded(tmp_path):
    sysdir = tmp_path / "history" / "system"
    tick = {"t": 100}
    assert llm_timing.install(str(sysdir), lambda: tick["t"])
    model = FakeListChatModel(responses=["a", "b", "c"])
    with llm_timing.decision("James", 100, True) as d:
        model.invoke([HumanMessage(content=[{"type": "text", "text": "hello"},
                                            {"type": "image_url", "image_url": {"url": "data:,"}}])])
        tick["t"] = 140
        model.invoke("second")
        d["mode"] = "KILL"
    with llm_timing.decision("Steve", 150, False):
        pass  # LLM を使わず、考えもしない run() は書かない
    calls = _rows(sysdir / "llm_calls.jsonl")
    assert len(calls) == 2
    assert calls[0]["module"] == "?"  # mineland/aria の外から呼んだ
    assert calls[0]["images"] == 1 and calls[0]["chars"] == 5 and calls[0]["tick"] == 100
    decs = _rows(sysdir / "decisions.jsonl")
    assert len(decs) == 1
    assert decs[0]["agent"] == "James" and decs[0]["llm_calls"] == 2 and decs[0]["mode"] == "KILL"
    assert decs[0]["tick"] == 100 and decs[0]["tick_end"] == 140
    text = llm_timing.summarize(tmp_path / "history")
    assert "呼び出し: 2 回" in text and "LLM を使った判断: 1 回" in text
    assert "考えている間に進んだゲームの時間: 中央値 40 tick" in text
