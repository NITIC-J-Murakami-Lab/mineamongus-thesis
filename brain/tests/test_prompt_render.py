"""プロンプトの窓口（brain/prompt_render.py）のテスト。一時フォルダに .poml を書いて展開する（poml が要る）。

    cd brain && python -m pytest tests/test_prompt_render.py -q
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import prompt_render as pr  # noqa: E402


def test_flatten_removes_line_breaks_only():
    src = "<poml>\n  <span>一文目。</span>\n  <span>発言は speak ツールで。</span>\n</poml>\n"
    assert pr.flatten(src) == "<poml><span>一文目。</span><span>発言は speak ツールで。</span></poml>"
    pre = '<poml whiteSpace="pre">一\n二</poml>'
    assert pr.flatten(pre) == pre                    # pre のファイルはそのまま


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


def test_values_are_not_flattened(tmp_path):
    write(tmp_path, "a.poml", "<poml>\n  <span>前。</span>\n  <span>{{ x }}</span>\n</poml>")
    assert pr.render("a.poml", {"x": "Noah。 はい"}, root=tmp_path) == "前。Noah。 はい"   # 値の空白は残る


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


def test_render_fill_puts_values_as_they_are(tmp_path, monkeypatch):
    write(tmp_path, "qa/x.poml", '<poml><span>{{ name }}：</span><span if="q">「{{ q }}」</span><span if="!q">なし</span></poml>')
    monkeypatch.setattr(pr, "PROMPTS_DIR", tmp_path)
    calls, real = [], pr._run_poml
    monkeypatch.setattr(pr, "_run_poml", lambda *a: calls.append(1) or real(*a))
    assert pr.render_fill("qa/x.poml", {"name": "Noah", "q": "一\n{{ 二 }}\ue000name\ue001"}) == "Noah：「一\n{{ 二 }}\ue000name\ue001」"
    assert pr.render_fill("qa/x.poml", {"name": "James", "q": "三"}) == "James：「三」" and len(calls) == 1   # 展開は 1 回
    assert pr.render_fill("qa/x.poml", {"name": "James", "q": ""}) == "James：なし"
    write(tmp_path, "qa/x.poml", "<poml>{{ nam }}</poml>")
    with pytest.raises(pr.PromptError, match="nam is not defined"):
        pr.render_fill("qa/x.poml", {"name": "Noah"})


def test_qa_texts_fall_back_and_have_their_own_version(tmp_path, monkeypatch):
    write(tmp_path, "meeting/a.poml", "<poml>A</poml>")
    monkeypatch.setattr(pr, "PROMPTS_DIR", tmp_path)
    h, q = pr.prompts_hash(), pr.qa_hash()
    assert pr.find_template("qa/ask.poml")[0] == pr.DEFAULT_PROMPTS_DIR      # 試し版にないものは brain/prompts/
    write(tmp_path, "qa/ask.poml", "<poml>試し版の質疑</poml>")
    assert pr.render_fill("qa/ask.poml", {"no": 1}) == "試し版の質疑"
    assert pr.prompts_hash() == h and pr.qa_hash() != q                      # qa/ を変えても、ほかの文の版は変わらない


def test_templates_match_current_text():
    """brain/prompts/ のテンプレートが、どの組み合わせでも今の文面（core.py）と 1 文字も違わない"""
    pytest.importorskip("deepagents")
    assert pr.check_all() == 0
