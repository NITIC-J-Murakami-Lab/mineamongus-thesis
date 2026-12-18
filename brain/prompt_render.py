"""会議のプロンプト（brain/prompts/ の .poml）を展開する窓口。

  from prompt_render import render
  text = render("meeting/crewmate.poml", {"name": "Noah", "trust": True, ...})

- 展開は POML（pip install poml。中で Node.js が動き、1 回 0.7 秒ほどかかる）に任せる。
  同じテンプレート・同じ値なら、前に展開した結果を使い回す（テンプレートを書き換えたら自動で作り直す）。
- 返すのは文章だけ。system にするか user にするかは呼ぶ側が決める。
- POML は改行を半角の空白に変える。両側が日本語の文字の空白は消す（join_ja）。
  これで .poml を 1 文 1 行で書いても、「一文目。 二文目。」のように空白が入らない。
- 変数の渡し忘れや書き間違いは PromptError で止まる。

試しに展開して、今の文面（core.py）と見比べる（書き方は brain/prompts/README.md）：
  python brain/prompt_render.py parts/speak_rule.poml
  python brain/prompt_render.py meeting/crewmate.poml --trust --map
  python brain/prompt_render.py --check          # 書いてあるテンプレートを全部の組み合わせで比べる
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import itertools
import json
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Optional

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
PROMPT_SUFFIXES = (".poml", ".txt", ".json")   # 版のハッシュに数えるファイル


class PromptError(RuntimeError):
    """テンプレートがない・展開できない"""


# ──────────────────────────────────────────────
# 展開
# ──────────────────────────────────────────────
_JA = r"\u3000-\u303f\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff\uff00-\uffef"   # 全角記号・かな・漢字・全角英数
_JA_PUNCT = "。、！？）」』】：；"
_JA_SPACE = re.compile(rf"(?<=[{_JA}]) +(?=[{_JA}])|(?<=[{_JA_PUNCT}]) +")


def join_ja(text: str) -> str:
    """POML が改行から作った半角空白のうち、両側が日本語の文字のものと、「。」「、」などの直後のものを消す。
    「発言は speak ツール」のような英単語の前後の空白は残る"""
    return _JA_SPACE.sub("", text)


def prompts_hash(root: Path = PROMPTS_DIR) -> str:
    """プロンプトのフォルダ全体の版（中身が 1 文字でも変われば変わる）。試合の記録に残す"""
    h = hashlib.sha1()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file() and p.suffix in PROMPT_SUFFIXES:
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:12]


_cache: dict = {}
_lock = threading.Lock()


def render(name: str, context: Optional[dict] = None, *, root: Path = PROMPTS_DIR, cache: bool = True,
           ja: bool = True) -> str:
    """root/name の .poml を context の値で展開した文章"""
    root = Path(root)
    path = root / name
    if not path.is_file():
        raise PromptError(f"テンプレートがない: {path}")
    ctx = dict(context or {})
    key = (str(root.resolve()), name, prompts_hash(root), ja,
           json.dumps(ctx, sort_keys=True, ensure_ascii=False, default=str))
    if cache:
        with _lock:
            if key in _cache:
                return _cache[key]
    text = _run_poml(path, ctx, name)
    if ja:
        text = join_ja(text)
    if cache:
        with _lock:
            _cache[key] = text
    return text


def _run_poml(path: Path, ctx: dict, name: str) -> str:
    try:
        from poml.cli import run
    except ImportError as e:
        raise PromptError("poml が入っていない（pip install poml）") from e
    with tempfile.TemporaryDirectory() as d:
        ctx_file, out_file = Path(d, "context.json"), Path(d, "out.json")
        ctx_file.write_text(json.dumps(ctx, ensure_ascii=False, default=str), encoding="utf-8")
        p = run("-f", str(path.resolve()), "-o", str(out_file), "--context-file", str(ctx_file), "--chat", "false",
                capture_output=True, text=True, encoding="utf-8")
        if p.returncode != 0 or not out_file.exists():
            raise PromptError(f"{name} を展開できない：{_short_error(p.stderr)}")
        data = json.loads(out_file.read_text(encoding="utf-8"))
    msgs = data.get("messages", "") if isinstance(data, dict) else data
    if isinstance(msgs, str):
        return msgs
    # chat=false なら文字列のはず。念のため、メッセージの並びが来たら本文をつなぐ
    parts = []
    for m in msgs if isinstance(msgs, list) else [msgs]:
        c = m.get("content", "") if isinstance(m, dict) else m
        parts.append(c if isinstance(c, str) else "".join(x for x in c if isinstance(x, str)))
    return "\n\n".join(parts)


def _short_error(stderr: str) -> str:
    """Node のエラーの長い出力から、原因の 1 行（例「ReadError: nam is not defined」）を取り出す"""
    for line in (stderr or "").splitlines():
        m = re.match(r"\s*(\w*Error): (.+)", line)
        if m:
            return f"{m.group(1)}: {m.group(2)}"
    lines = [x for x in (stderr or "").splitlines() if x.strip()]
    return lines[-1] if lines else "（エラーの出力なし）"


# ──────────────────────────────────────────────
# 試し展開：今の文面（core.py）と見比べる
# ──────────────────────────────────────────────
PLAYERS = ["Steve", "Jason", "Ethan", "Noah", "Michael", "James", "Olivia", "Martin"]
ROLES = {p: ("imposter" if p in ("Michael", "Olivia") else "crewmate") for p in PLAYERS}


def _core():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import core  # noqa: PLC0415  deepagents が要る
    except ImportError as e:
        raise PromptError(f"今の文面と比べるには core.py を読み込む必要がある（deepagents の環境で動かす）：{e}") from e
    return core


def _rules_text(core) -> str:
    return core.game_state_text(PLAYERS, ROLES, ["James"], {"Steve": "クルー"})


def _system_ctx(core, opts: dict, role: str) -> dict:
    ctx = {"name": "Michael" if role == "imposter" else "Noah", "style": opts["style"],
           "tips": core.render_tips(role, core.DEFAULT_TIPS[role]) if opts["style"] == "tips" else "",
           "use_map": opts["use_map"], "rules": _rules_text(core) if opts["rules"] else "", "trust": opts["trust"]}
    if role == "imposter":
        ctx["mate"] = "Olivia"
    return ctx


def _crew(core, opts):
    ctx = _system_ctx(core, opts, "crewmate")
    return ctx, core.crew_prompt(ctx["name"], ctx["style"], ctx["tips"], ctx["use_map"], ctx["rules"], trust=ctx["trust"])


def _imposter(core, opts):
    ctx = _system_ctx(core, opts, "imposter")
    return ctx, core.imposter_prompt(ctx["name"], ctx["mate"], ctx["style"], ctx["tips"], ctx["use_map"], ctx["rules"],
                                     trust=ctx["trust"])


def _const(attr: str) -> Callable:
    return lambda core, opts: ({}, getattr(core, attr))


# テンプレート → (core を受け取り (渡す値, 今の文面) を返す関数, 組み合わせを変える項目)
SYSTEM_AXES = ("style", "use_map", "trust", "rules")
PREVIEWS: dict[str, tuple[Callable, tuple]] = {
    "parts/speak_rule.poml": (_const("SPEAK_RULE"), ()),
    "parts/vote_rule.poml": (_const("VOTE_RULE"), ()),
    "parts/vote_anytime_rule.poml": (_const("VOTE_ANYTIME_RULE"), ()),
    "parts/free_rule.poml": (_const("FREE_RULE"), ()),
    "parts/floor_rule.poml": (_const("FLOOR_RULE"), ()),
    "parts/debrief_rule.poml": (_const("DEBRIEF_RULE"), ()),
    "parts/map_note.poml": (_const("MAP_NOTE"), ()),
    "parts/trust_note.poml": (_const("TRUST_NOTE"), ()),
    "meeting/crewmate.poml": (_crew, SYSTEM_AXES),
    "meeting/imposter.poml": (_imposter, SYSTEM_AXES),
}
AXIS_VALUES = {"style": ("minimal", "tips"), "use_map": (False, True), "trust": (False, True), "rules": (False, True)}


def show(s: str) -> str:
    """空白と改行を見えるようにする（␣ が半角空白、⏎ が改行）"""
    return s.replace(" ", "␣").replace("\n", "⏎\n")


def diff_lines(want: str, got: str, width: int = 12) -> list[str]:
    """ずれている所だけを「位置 N：今「…」 → POML「…」」の形で並べる"""
    out = []
    sm = difflib.SequenceMatcher(None, want, got, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        before = want[max(0, i1 - width):i1]
        out.append(f"  位置 {i1}（…{show(before)}）：今「{show(want[i1:i2])}」 → POML「{show(got[j1:j2])}」")
    return out


def _parse_value(v: str) -> Any:
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v)
    except ValueError:
        return v


def preview(name: str, opts: dict, extra: dict, compare: bool) -> bool:
    """1 つ展開して表示する。今の文面と同じなら True"""
    want = None
    ctx: dict = {}
    if name in PREVIEWS and compare:
        core = _core()
        ctx, want = PREVIEWS[name][0](core, opts)
    ctx.update(extra)
    got = render(name, ctx, cache=False)
    print(f"── 渡した値：{json.dumps({k: (v if len(str(v)) < 40 else str(v)[:40] + '…') for k, v in ctx.items()}, ensure_ascii=False)}")
    print("── POML の出力（␣ は半角空白、⏎ は改行）")
    print(show(got))
    if want is None:
        if name not in PREVIEWS:
            print("（比べる相手が PREVIEWS に登録されていない）")
        return True
    if got == want:
        print("── 今の文面と 1 文字も違わない ✓")
        return True
    print("── 今の文面との違い")
    print("\n".join(diff_lines(want, got)))
    return False


def check_all() -> int:
    core = _core()
    bad = 0
    for name, (fn, axes) in PREVIEWS.items():
        if not (PROMPTS_DIR / name).is_file():
            print(f"  -    {name}（まだない）")
            continue
        combos = list(itertools.product(*(AXIS_VALUES[a] for a in axes)))
        ok, first = 0, None
        for combo in combos:
            opts = {"style": "minimal", "use_map": False, "trust": False, "rules": False, **dict(zip(axes, combo))}
            ctx, want = fn(core, opts)
            try:
                got = render(name, ctx)
            except PromptError as e:
                got = None
                first = first or (opts, [f"  {e}"])
                continue
            if got == want:
                ok += 1
            elif first is None:
                first = (opts, diff_lines(want, got)[:3])
        mark = "✓" if ok == len(combos) else "✗"
        print(f"  {mark} {ok:2d}/{len(combos):<2d} {name}")
        if first:
            print(f"       最初のずれ {first[0]}")
            print("\n".join("     " + x for x in first[1]))
            bad += 1
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="brain/prompts/ の .poml を試しに展開して、今の文面と見比べる")
    ap.add_argument("name", nargs="?", help="brain/prompts/ からの道のり（例 parts/speak_rule.poml）")
    ap.add_argument("--check", action="store_true", help="書いてあるテンプレートを全部の組み合わせで今の文面と比べる")
    ap.add_argument("--tips", action="store_true", help="style を tips にする（本番は minimal）")
    ap.add_argument("--map", action="store_true", help="use_map を true にする")
    ap.add_argument("--trust", action="store_true", help="trust を true にする（本番は true）")
    ap.add_argument("--rules", action="store_true", help="rules に試合の状況の文を入れる")
    ap.add_argument("--set", action="append", default=[], metavar="変数=値", help="値を足す・上書きする（何回でも）")
    ap.add_argument("--no-compare", action="store_true", help="今の文面と比べない（core.py を読まない）")
    a = ap.parse_args(argv)
    try:
        if a.check:
            return 1 if check_all() else 0
        if not a.name:
            ap.print_help()
            return 2
        opts = {"style": "tips" if a.tips else "minimal", "use_map": a.map, "trust": a.trust, "rules": a.rules}
        extra = {}
        for kv in a.set:
            k, _, v = kv.partition("=")
            extra[k] = _parse_value(v)
        return 0 if preview(a.name, opts, extra, not a.no_compare) else 1
    except PromptError as e:
        print(f"エラー：{e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
