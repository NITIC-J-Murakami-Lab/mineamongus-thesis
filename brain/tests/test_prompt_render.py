"""プロンプトの窓口（brain/prompt_render.py）のテスト。一時フォルダに .poml を書いて展開する（poml が要る）。

    cd brain && python -m pytest tests/test_prompt_render.py -q
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import prompt_render as pr  # noqa: E402


def test_join_ja_keeps_spaces_next_to_ascii():
    assert pr.join_ja("一文目。 二文目。") == "一文目。二文目。"
    assert pr.join_ja("発言は speak ツールで") == "発言は speak ツールで"
    assert pr.join_ja("行える。 speak に") == "行える。speak に"       # 「。」の直後は消す
    assert pr.join_ja("確かめ、  他の") == "確かめ、他の"          # 空の要素をはさんで空白が 2 つ続いても消す
    assert pr.join_ja("クルー Noah。 /history.log は") == "クルー Noah。/history.log は"


def test_hash_changes_with_content(tmp_path):
    (tmp_path / "a.poml").write_text("<poml>A</poml>", encoding="utf-8")
    h1 = pr.prompts_hash(tmp_path)
    (tmp_path / "a.poml").write_text("<poml>B</poml>", encoding="utf-8")
    assert pr.prompts_hash(tmp_path) != h1


def test_missing_template(tmp_path):
    with pytest.raises(pr.PromptError, match="テンプレートがない"):
        pr.render("none.poml", root=tmp_path)


poml = pytest.importorskip("poml")


def write(root: Path, name: str, text: str):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_one_sentence_per_line_include_and_if(tmp_path):
    write(tmp_path, "parts/note.poml", "<poml>部品の文。</poml>")
    write(tmp_path, "meeting/a.poml", """<poml>
  <span>あなたは {{ name }}。</span>
  <span>二文目。</span>
  <span if="extra"><include src="../parts/note.poml"/></span>
  <span if="!extra && name == 'Noah'">部品なし。</span>
</poml>
""")
    assert pr.render("meeting/a.poml", {"name": "Noah", "extra": True}, root=tmp_path) == "あなたは Noah。二文目。部品の文。"
    assert pr.render("meeting/a.poml", {"name": "Noah", "extra": False}, root=tmp_path) == "あなたは Noah。二文目。部品なし。"


def test_pre_keeps_newlines_in_values(tmp_path):
    write(tmp_path, "a.poml", '<poml><span>前。</span><span whiteSpace="pre">{{ rules }}</span></poml>')
    assert pr.render("a.poml", {"rules": "一\n二"}, root=tmp_path) == "前。一\n二"


def test_undefined_variable_is_an_error(tmp_path):
    write(tmp_path, "a.poml", "<poml><span>{{ nam }}</span></poml>")
    with pytest.raises(pr.PromptError, match="nam is not defined"):
        pr.render("a.poml", {"name": "Noah"}, root=tmp_path)


def test_cache_and_rebuild_after_edit(tmp_path, monkeypatch):
    write(tmp_path, "a.poml", "<poml>{{ x }}</poml>")
    calls = []
    real = pr._run_poml
    monkeypatch.setattr(pr, "_run_poml", lambda *a: calls.append(1) or real(*a))
    assert pr.render("a.poml", {"x": "1"}, root=tmp_path) == "1"
    assert pr.render("a.poml", {"x": "1"}, root=tmp_path) == "1"
    assert len(calls) == 1                      # 同じテンプレート・同じ値は使い回す
    write(tmp_path, "a.poml", "<poml>値は{{ x }}</poml>")
    assert pr.render("a.poml", {"x": "1"}, root=tmp_path) == "値は1"
    assert len(calls) == 2                      # 書き換えたら作り直す
