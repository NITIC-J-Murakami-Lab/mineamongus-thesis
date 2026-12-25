"""会議のプロンプト（brain/prompts/ の .poml）を展開する窓口。

  from prompt_render import render
  text = render("meeting/crewmate.poml", {"name": "Noah", "trust": True, ...})

- 展開は POML（pip install poml。中で Node.js が動き、1 回 0.7 秒ほどかかる）に任せる。
  同じテンプレート・同じ値なら、前に展開した結果を使い回す（テンプレートを書き換えたら自動で作り直す）。
- 返すのは文章だけ。system にするか user にするかは呼ぶ側が決める。
- POML に渡す前に、.poml の元の文から改行と行頭・行末の空白を消す（flatten）。
  これで 1 文 1 行で書いても「一文目。 二文目。」のような空白が入らない。空白は書いたところにだけ出る。
  値（{{ rules }} など）の中身には触らない。改行を書いたとおりに残したいファイルは <poml whiteSpace="pre"> にする。
- 変数の渡し忘れや書き間違いは PromptError で止まる。

試しに展開して、決めてある文面（tests/prompts_golden.json）と見比べる（書き方は brain/prompts/README.md）：
  python brain/prompt_render.py parts/speak_rule.poml
  python brain/prompt_render.py meeting/crewmate.poml --trust --map
  python brain/prompt_render.py --check          # 書いてあるテンプレートを全部の組み合わせで比べる
  python brain/prompt_render.py --update-golden  # 文面をわざと変えたあと、決めてある文面を書き直す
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

import os  # noqa: E402

DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
# 使うプロンプトのフォルダ。環境変数 BRAIN_PROMPTS_DIR か set_prompts_dir() で差し替えられる（比べる実験用）
PROMPTS_DIR = Path(os.environ.get("BRAIN_PROMPTS_DIR") or DEFAULT_PROMPTS_DIR).resolve()


def set_prompts_dir(path) -> Path:
    """これから展開するプロンプトのフォルダを差し替える（replay_meeting.py --prompts）"""
    global PROMPTS_DIR
    p = Path(path).resolve()
    if not p.is_dir():
        raise PromptError(f"プロンプトのフォルダがない: {p}")
    PROMPTS_DIR = p
    return p


def prompts_dir() -> Path:
    return PROMPTS_DIR
PROMPT_SUFFIXES = (".poml", ".txt", ".json")   # 版のハッシュに数えるファイル


class PromptError(RuntimeError):
    """テンプレートがない・展開できない"""


# ──────────────────────────────────────────────
# 展開
# ──────────────────────────────────────────────
_PRE_ROOT = re.compile(r'<poml\b[^>]*whiteSpace\s*=\s*"pre"')


def flatten(src: str) -> str:
    """.poml の元の文から改行と行頭・行末の空白を消す。<poml whiteSpace="pre"> のファイルはそのまま"""
    if _PRE_ROOT.search(src):
        return src
    return "".join(line.strip() for line in src.splitlines())


WORDING_FILE = "wording.json"


def reword(role: str, text: str) -> str:
    """今のプロンプトのフォルダに wording.json があれば、その役割の言い換え（[前, 後] の並び）を上から順にかける。
    ルールの文・緊急会議の文・ツールの説明のように、コードの中にある文の言い方を版ごとに変えるため。
    ファイルがない版（now・v1〜v6）と、書いていない役割は、そのまま返す。会議の発言には使わない（本人の言葉を変えないため）"""
    p = PROMPTS_DIR / WORDING_FILE
    if not p.is_file():
        return text
    for a, b in json.loads(p.read_text(encoding="utf-8")).get(role, []):
        text = text.replace(a, b)
    return text


QA_DIR = "qa"      # 質疑型の会議の文（qa/*.poml）。版は別に数える（qa_hash）


def _hash(files: list) -> str:
    h = hashlib.sha1()
    for name, p in files:
        h.update(name.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def prompts_hash(root: Optional[Path] = None, *, qa: bool = False) -> str:
    """プロンプトのフォルダ全体の版（中身が 1 文字でも変われば変わる）。試合の記録に残す。
    質疑型の文（qa/）は数えない（質疑型を使わない会議の版が変わらないように。そちらは qa_hash）。qa=True なら数える"""
    root = Path(root or PROMPTS_DIR)
    return _hash([(p.relative_to(root).as_posix(), p) for p in sorted(root.rglob("*"))
                  if p.is_file() and p.suffix in PROMPT_SUFFIXES
                  and (qa or p.relative_to(root).parts[0] != QA_DIR)])


def find_template(name: str) -> tuple[Path, Path]:
    """(フォルダ, ファイル)。今のプロンプトのフォルダになければ brain/prompts/ のものを使う
    （qa/ がない試し版でも質疑型の会議ができるように）"""
    for root in (PROMPTS_DIR, DEFAULT_PROMPTS_DIR):
        if (root / name).is_file():
            return root, root / name
    raise PromptError(f"テンプレートがない: {PROMPTS_DIR / name}（{DEFAULT_PROMPTS_DIR} にもない）")


def qa_hash() -> str:
    """質疑型の会議で実際に使う文の版（試し版にあるものはそちら、ないものは brain/prompts/qa/）"""
    names = {p.name for root in (PROMPTS_DIR, DEFAULT_PROMPTS_DIR) for p in (root / QA_DIR).glob("*.poml")}
    return _hash([(n, find_template(f"{QA_DIR}/{n}")[1]) for n in sorted(names)])


def render_fill(name: str, context: Optional[dict] = None) -> str:
    """値が毎回変わるテンプレート用。値の代わりに目印を入れて 1 回だけ展開し、目印をあとから値に置き換える
    （展開は 1 回 0.7 秒ほどかかるので、名前や質問の文が変わるたびに展開し直さないため）。
    値の中の改行や {{ }} はそのまま残る。テンプレートの中の if では、値が空かどうかだけを見られる"""
    ctx = dict(context or {})
    marks = {k: (v if isinstance(v, bool) or v in ("", None) else f"\ue000{k}\ue001") for k, v in ctx.items()}
    text = render(name, marks, root=find_template(name)[0])
    return re.sub("\ue000(\\w+)\ue001", lambda m: str(ctx[m.group(1)]), text)


_cache: dict = {}
_lock = threading.Lock()


_mirrors: dict = {}


def _mirror(root: Path, version: str) -> Path:
    """flatten をかけたプロンプトのフォルダの写し（include の道のりがそのまま使えるように、フォルダごと写す）"""
    key = (str(root.resolve()), version)
    with _lock:
        if key not in _mirrors:
            d = tempfile.TemporaryDirectory(prefix="prompts_")
            for p in root.rglob("*"):
                if p.is_file():
                    q = Path(d.name) / p.relative_to(root)
                    q.parent.mkdir(parents=True, exist_ok=True)
                    if p.suffix == ".poml":
                        q.write_text(flatten(p.read_text(encoding="utf-8")), encoding="utf-8")
                    else:
                        q.write_bytes(p.read_bytes())
            _mirrors[key] = d
        return Path(_mirrors[key].name)


def render(name: str, context: Optional[dict] = None, *, root: Optional[Path] = None, cache: bool = True) -> str:
    """root/name の .poml を context の値で展開した文章（root を省くと、今のプロンプトのフォルダ）"""
    root = Path(root or PROMPTS_DIR)
    path = root / name
    if not path.is_file():
        raise PromptError(f"テンプレートがない: {path}")
    ctx = dict(context or {})
    version = prompts_hash(root, qa=True)
    key = (str(root.resolve()), name, version,
           json.dumps(ctx, sort_keys=True, ensure_ascii=False, default=str))
    if cache:
        with _lock:
            if key in _cache:
                return _cache[key]
    text = _run_poml(_mirror(root, version) / name, ctx, name)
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
# 試し展開：決めてある文面（tests/prompts_golden.json）と見比べる
#   golden は、POML に移す前の core.py の文面を、組み合わせごとに書き出したもの。
#   文面をわざと変えたときは --update-golden で書き直す（git の差分に、どの組み合わせの文面が変わったかが出る）
# ──────────────────────────────────────────────
GOLDEN = Path(__file__).resolve().parent / "tests" / "prompts_golden.json"
PLAYERS = ["Steve", "Jason", "Ethan", "Noah", "Michael", "James", "Olivia", "Martin"]
ROLES = {p: ("imposter" if p in ("Michael", "Olivia") else "crewmate") for p in PLAYERS}


def _core():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import core  # noqa: PLC0415  deepagents が要る
    except ImportError as e:
        raise PromptError(f"見本の値（tips・試合の状況の文）を作るには core.py を読み込む必要がある"
                          f"（deepagents の環境で動かす）：{e}") from e
    return core


def _system_ctx(core, opts: dict, role: str) -> dict:
    ctx = {"name": "Michael" if role == "imposter" else "Noah", "style": opts["style"],
           "tips": core.render_tips(role, core.DEFAULT_TIPS[role]) if opts["style"] == "tips" else "",
           "use_map": opts["use_map"], "trust": opts["trust"],
           "rules": core.game_state_text(PLAYERS, ROLES, ["James"], {"Steve": "クルー"}) if opts["rules"] else ""}
    if role == "imposter":
        ctx["mate"] = "Olivia"
    return ctx


def _call_ctx(core, opts: dict) -> dict:
    imp = opts["role"] == "imposter"
    return {"name": "Michael" if imp else "Noah", "role": opts["role"], "mate": "Olivia" if imp else "",
            "free": opts["free"], "last_call": opts["last_call"], "trust_rule": core.trust_store.TRUST_RULE}


def _qa_ctx(name: str) -> Callable:
    def make(core, opts: dict) -> dict:
        import qa_floor  # noqa: PLC0415
        vals = {"no": 2, "name": "Noah", "imposter": opts["role"] == "imposter", "body": "James" if opts["body"] else "", "cycle": 2, "cycles": 3, "slots": 3,
                "left": 4, "asker": "Olivia", "question": "Noah、James を最後に見たのはいつ？", "topics": "／".join(qa_floor.TOPICS),
                "targets": "Jason, Ethan, Olivia",
                "questions": "・Jason → Noah（目撃）「誰を見た？」：回答あり\n・Olivia → Ethan（居場所・移動）「どこにいた？」：回答あり"
                if opts["questions"] else ""}
        return {k: vals[k] for k in qa_floor.TEMPLATES[name]}
    return make


SYSTEM_AXES = ("style", "use_map", "trust", "rules")
# テンプレート → (core と組み合わせから見本の値を作る関数, 組み合わせを変える項目)
PREVIEWS: dict[str, tuple[Callable, tuple]] = {
    **{f"parts/{n}.poml": (lambda core, opts: {}, ()) for n in (
        "speak_rule", "vote_rule", "vote_anytime_rule", "free_rule", "floor_rule", "debrief_rule", "map_note",
        "trust_note")},
    "meeting/crewmate.poml": (lambda core, opts: _system_ctx(core, opts, "crewmate"), SYSTEM_AXES),
    "meeting/imposter.poml": (lambda core, opts: _system_ctx(core, opts, "imposter"), SYSTEM_AXES),
    "meeting/bid.poml": (lambda core, opts: {k: v for k, v in _call_ctx(core, opts).items() if k != "trust_rule"},
                         ("role", "free", "last_call")),
    "meeting/trust_start.poml": (lambda core, opts: {k: v for k, v in _call_ctx(core, opts).items()
                                                     if k not in ("free", "last_call")}, ("role",)),
    **{f"qa/{n}.poml": (_qa_ctx(n), axes) for n, axes in (
        ("rule", ()), ("opening", ()), ("testimony", ("body",)), ("ask", ("questions",)), ("answer", ()),
        ("summary", ()), ("bid", ()), ("bid_state", ("questions",)))},
}
AXIS_VALUES = {"style": ("minimal", "tips"), "use_map": (False, True), "trust": (False, True), "rules": (False, True),
               "role": ("crewmate", "imposter"), "free": (False, True), "last_call": (False, True),
               "body": (False, True), "questions": (False, True)}
DEFAULT_OPTS = {"style": "minimal", "use_map": False, "trust": False, "rules": False, "role": "crewmate",
                "free": True, "last_call": False, "body": True, "questions": True}


def _entry(name: str):
    """PREVIEWS の登録。meeting/crewmate_structured.poml のような別の版は、元（meeting/crewmate.poml）の見本の値を使う"""
    if name in PREVIEWS:
        return PREVIEWS[name]
    base = re.sub(r"_[^/_]+\.poml$", ".poml", name)
    return PREVIEWS.get(base)


def golden_key(name: str, axes: tuple, opts: dict) -> str:
    return name + "|" + ",".join(f"{a}={opts[a]}" for a in axes)


def load_golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else {}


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
    """1 つ展開して表示する。決めてある文面と同じなら True"""
    entry = _entry(name)
    ctx = entry[0](_core(), opts) if entry else {}
    ctx.update(extra)
    got = render_fill(name, ctx) if name.startswith(QA_DIR + "/") else render(name, ctx, cache=False)
    print(f"── 渡した値：{json.dumps({k: (v if len(str(v)) < 40 else str(v)[:40] + '…') for k, v in ctx.items()}, ensure_ascii=False)}")
    print("── POML の出力（␣ は半角空白、⏎ は改行）")
    print(show(got))
    want = load_golden().get(golden_key(name, entry[1], opts)) if (entry and compare and name in PREVIEWS) else None
    if want is None:
        if compare and name not in PREVIEWS:
            print("（決めてある文面がないので、比べない）")
        return True
    if got == want:
        print("── 決めてある文面と 1 文字も違わない ✓")
        return True
    print("── 決めてある文面との違い")
    print("\n".join(diff_lines(want, got)))
    return False


def _all_renders():
    """(名前, 組み合わせ, golden のキー, 出力 or PromptError) を全部"""
    core = _core()
    for name, (fn, axes) in PREVIEWS.items():
        if not (PROMPTS_DIR / name).is_file():
            yield name, None, None, None
            continue
        for combo in itertools.product(*(AXIS_VALUES[a] for a in axes)):
            opts = {**DEFAULT_OPTS, **dict(zip(axes, combo))}
            try:
                got = (render_fill if name.startswith(QA_DIR + "/") else render)(name, fn(core, opts))
            except PromptError as e:
                got = e
            yield name, opts, golden_key(name, axes, opts), got


def check_all() -> int:
    if not GOLDEN.exists():
        print(f"決めてある文面のファイルがない：{GOLDEN}（コンテナなら scripts/deploy.sh で入る。"
              f"--update-golden で作ると、今のテンプレートの出力をそのまま正解にしてしまうので使わない）")
        return 1
    gold = load_golden()
    bad = 0
    rows: dict = {}
    for name, opts, key, got in _all_renders():
        r = rows.setdefault(name, {"n": 0, "ok": 0, "first": None, "missing": opts is None})
        if opts is None:
            continue
        r["n"] += 1
        if isinstance(got, PromptError):
            r["first"] = r["first"] or (opts, [f"  {got}"])
        elif key not in gold:
            r["first"] = r["first"] or (opts, ["  決めてある文面がない（--update-golden で書く）"])
        elif got == gold[key]:
            r["ok"] += 1
        elif r["first"] is None:
            r["first"] = (opts, diff_lines(gold[key], got)[:3])
    for name, r in rows.items():
        if r["missing"]:
            print(f"  -    {name}（まだない）")
            continue
        print(f"  {'✓' if r['ok'] == r['n'] else '✗'} {r['ok']:2d}/{r['n']:<2d} {name}")
        if r["first"]:
            print(f"       最初のずれ {r['first'][0]}")
            print("\n".join("     " + x for x in r["first"][1]))
            bad += 1
    return bad


def update_golden() -> int:
    """今のテンプレートの出力で golden を書き直す（文面をわざと変えたとき）"""
    gold = load_golden()
    changed = 0
    for name, opts, key, got in _all_renders():
        if opts is None:
            continue
        if isinstance(got, PromptError):
            print(f"エラー：{got}")
            return 1
        if gold.get(key) != got:
            gold[key] = got
            changed += 1
    GOLDEN.write_text(json.dumps(gold, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{GOLDEN} を書き直した（変わった組み合わせ {changed} 件）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="brain/prompts/ の .poml を試しに展開して、今の文面と見比べる")
    ap.add_argument("name", nargs="?", help="brain/prompts/ からの道のり（例 parts/speak_rule.poml）")
    ap.add_argument("--check", action="store_true", help="書いてあるテンプレートを全部の組み合わせで決めてある文面と比べる")
    ap.add_argument("--update-golden", action="store_true", help="今のテンプレートの出力で決めてある文面を書き直す")
    ap.add_argument("--tips", action="store_true", help="style を tips にする（本番は minimal）")
    ap.add_argument("--map", action="store_true", help="use_map を true にする")
    ap.add_argument("--trust", action="store_true", help="trust を true にする（本番は true）")
    ap.add_argument("--rules", action="store_true", help="rules に試合の状況の文を入れる")
    ap.add_argument("--imposter", action="store_true", help="bid・trust_start をインポスターで展開する")
    ap.add_argument("--raise-hand", action="store_true", help="bid を挙手制で展開する（本番は自由発言）")
    ap.add_argument("--last-call", action="store_true", help="bid を最後の確認で展開する")
    ap.add_argument("--set", action="append", default=[], metavar="変数=値", help="値を足す・上書きする（何回でも）")
    ap.add_argument("--no-compare", action="store_true", help="決めてある文面と比べない（見るだけ）")
    a = ap.parse_args(argv)
    try:
        if a.check:
            return 1 if check_all() else 0
        if a.update_golden:
            return update_golden()
        if not a.name:
            ap.print_help()
            return 2
        opts = {**DEFAULT_OPTS, "style": "tips" if a.tips else "minimal", "use_map": a.map, "trust": a.trust,
                "rules": a.rules, "role": "imposter" if a.imposter else "crewmate", "free": not a.raise_hand,
                "last_call": a.last_call}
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
