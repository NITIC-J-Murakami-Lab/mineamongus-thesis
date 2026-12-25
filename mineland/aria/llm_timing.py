"""LLM の呼び出しの回数と時間を測る（計画の 0）。

langchain の BaseChatModel.generate を横から包み、1回の呼び出しごとに
  誰が（Aria の set_current_agent の名前）・どのモジュールで（呼び出し元のファイル名）・何秒かかったか・
  そのときの tick・入力の文字数と画像の数・トークン数
を <ログ>/history/system/llm_calls.jsonl に1行ずつ書く。

さらに、スクリプトが decision(名前, tick, thinks) で AriaAgent.run() を囲むと、1回の判断（run() 1回）ごとに
「何秒かかり、その中で LLM を何回呼んだか」を system/decisions.jsonl に書く。

集計:
    python -m mineland.aria.llm_timing <ログ>/history

公式の実装（mineland/aria/llm.py など）は書き換えない。install() を呼ばなければ何もしない。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

_local = threading.local()      # 今の判断（decision）の呼び出しの数え
_write_lock = threading.Lock()
_state: Dict[str, Any] = {"dir": None, "tick": None, "installed": False}

# 呼び出し元のファイル名 → モジュールの名前。ここにないファイルはファイル名をそのまま使う
_SKIP_FILES = ("llm_timing.py", "/langchain", "/openai/", "/httpx", "/concurrent/", "/threading.py",
               "/contextlib.py", "/pydantic", "/tenacity")


def _agent() -> str:
    try:
        from mineland.aria.llm import get_current_agent
        return get_current_agent() or "?"
    except Exception:
        return "?"


def _module_of_stack() -> str:
    """呼び出し元のうち、mineland/aria の中で一番近いファイルの名前（例: kill_module、planner）"""
    f = sys._getframe(2)
    while f is not None:
        fn = f.f_code.co_filename.replace("\\", "/")
        if "/mineland/aria/" in fn and not any(s in fn for s in _SKIP_FILES) and not fn.endswith("/llm.py"):
            return Path(fn).stem
        f = f.f_back
    return "?"


def _input_size(messages: Any) -> tuple:
    """(文字数, 画像の数)。generate の messages は「メッセージの並び」の並び"""
    chars = images = 0
    try:
        for batch in messages or []:
            for m in batch or []:
                content = getattr(m, "content", m)
                if isinstance(content, str):
                    chars += len(content)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") in ("image_url", "image"):
                            images += 1
                        elif isinstance(part, dict):
                            chars += len(str(part.get("text", "")))
                        else:
                            chars += len(str(part))
    except Exception:
        pass
    return chars, images


def _tokens(result: Any) -> tuple:
    try:
        usage = (getattr(result, "llm_output", None) or {}).get("token_usage") or {}
        return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    except Exception:
        return 0, 0


def _model_name(model: Any) -> str:
    return str(getattr(model, "model_name", None) or getattr(model, "model", None) or type(model).__name__)


def _write(name: str, rec: dict) -> None:
    d = _state["dir"]
    if d is None:
        return
    line = json.dumps(rec, ensure_ascii=False)
    with _write_lock:
        with open(Path(d) / name, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def _now_tick() -> Optional[int]:
    fn = _state["tick"]
    try:
        return int(fn()) if fn else None
    except Exception:
        return None


def install(system_dir: str, tick_fn: Optional[Callable[[], Any]] = None) -> bool:
    """計測を始める。system_dir（<ログ>/history/system）に書く。tick_fn は今の tick を返す関数。"""
    Path(system_dir).mkdir(parents=True, exist_ok=True)
    _state["dir"], _state["tick"] = str(system_dir), tick_fn
    if _state["installed"]:
        return True
    try:
        from langchain_core.language_models.chat_models import BaseChatModel
    except Exception:
        return False
    orig = BaseChatModel.generate

    def generate(self, messages, *args, **kwargs):
        t0, tick0 = time.time(), _now_tick()
        agent, module = _agent(), _module_of_stack()
        chars, images = _input_size(messages)
        ok, result = False, None
        try:
            result = orig(self, messages, *args, **kwargs)
            ok = True
            return result
        finally:
            sec = time.time() - t0
            pin, pout = _tokens(result) if ok else (0, 0)
            cur = getattr(_local, "decision", None)
            if cur is not None:
                cur["calls"] += 1
                cur["llm_sec"] += sec
                cur["modules"].append(module)
            _write("llm_calls.jsonl", {
                "agent": agent, "module": module, "model": _model_name(self), "tick": tick0,
                "tick_end": _now_tick(), "wall": round(t0, 3), "sec": round(sec, 3), "ok": ok,
                "chars": chars, "images": images, "prompt_tokens": pin, "completion_tokens": pout})

    generate._llm_timing = True  # type: ignore[attr-defined]
    BaseChatModel.generate = generate
    _state["installed"] = True
    return True


@contextmanager
def decision(agent: str, tick: Any, thinks: bool, mode: str = "") -> Iterator[dict]:
    """AriaAgent.run() 1回を囲む。終わったら decisions.jsonl に1行書く（LLM を呼ばなかった run() は書かない）。"""
    cur = {"calls": 0, "llm_sec": 0.0, "modules": []}
    prev = getattr(_local, "decision", None)
    _local.decision = cur
    t0 = time.time()
    try:
        yield cur
    finally:
        _local.decision = prev
        sec = time.time() - t0
        if _state["dir"] is not None and (cur["calls"] or thinks):
            _write("decisions.jsonl", {
                "agent": agent, "tick": tick, "tick_end": _now_tick(), "wall": round(t0, 3),
                "sec": round(sec, 3), "llm_calls": cur["calls"], "llm_sec": round(cur["llm_sec"], 3),
                "modules": cur["modules"], "thinks": bool(thinks), "mode": mode or cur.get("mode", "")})


# ── 集計 ─────────────────────────────────────────────────────────────

def _load(path: Path) -> List[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def _q(xs: List[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else float("nan")


def summarize(history_dir: Path) -> str:
    sysdir = Path(history_dir) / "system"
    calls, decs = _load(sysdir / "llm_calls.jsonl"), _load(sysdir / "decisions.jsonl")
    if not calls:
        return f"{sysdir}/llm_calls.jsonl が見つからない（--llm-timing を付けて回す）"
    out = [f"# LLM の呼び出し（{history_dir}）", ""]
    walls = [c["wall"] for c in calls]
    span = max(walls) - min(walls) if len(walls) > 1 else 0
    out += [f"- 呼び出し: {len(calls)} 回、合計 {sum(c['sec'] for c in calls):.0f} 秒（試合の実時間 {span:.0f} 秒の間）",
            f"- 失敗: {sum(1 for c in calls if not c.get('ok', True))} 回", ""]

    by_mod: Dict[str, List[dict]] = defaultdict(list)
    for c in calls:
        by_mod[c.get("module", "?")].append(c)
    out += ["## モジュールごと", "",
            "| モジュール | 回数 | 秒（中央値） | 秒（90%） | 合計の秒 | 入力の文字数（中央値） | 画像つき | 入力トークン（中央値） | 出力トークン（中央値） |",
            "|---|---|---|---|---|---|---|---|---|"]
    for m, cs in sorted(by_mod.items(), key=lambda kv: -sum(c["sec"] for c in kv[1])):
        secs = [c["sec"] for c in cs]
        out.append(f"| {m} | {len(cs)} | {statistics.median(secs):.2f} | {_q(secs, 0.9):.2f} | {sum(secs):.0f} | "
                   f"{statistics.median(c.get('chars', 0) for c in cs):.0f} | "
                   f"{100 * sum(1 for c in cs if c.get('images')) / len(cs):.0f}% | "
                   f"{statistics.median(c.get('prompt_tokens', 0) for c in cs):.0f} | "
                   f"{statistics.median(c.get('completion_tokens', 0) for c in cs):.0f} |")
    out.append("")

    think = [d for d in decs if d.get("llm_calls")]
    if think:
        out += ["## 1回の判断（AriaAgent.run() 1回）", "",
                f"- LLM を使った判断: {len(think)} 回",
                f"- かかった秒: 中央値 {statistics.median(d['sec'] for d in think):.2f}、"
                f"90% {_q([d['sec'] for d in think], 0.9):.2f}、最大 {max(d['sec'] for d in think):.2f}",
                f"- 1回の判断の LLM の回数: 中央値 {statistics.median(d['llm_calls'] for d in think):.0f}、"
                f"最大 {max(d['llm_calls'] for d in think)}",
                ""]
        ticks = [d["tick_end"] - d["tick"] for d in think
                 if isinstance(d.get("tick"), (int, float)) and isinstance(d.get("tick_end"), (int, float))]
        if ticks:
            out.append(f"- 考えている間に進んだゲームの時間: 中央値 {statistics.median(ticks):.0f} tick、"
                       f"90% {_q(ticks, 0.9):.0f} tick（20 tick ＝ 1 秒）")
            out.append("")
        combos: Dict[str, List[float]] = defaultdict(list)
        for d in think:
            combos[" → ".join(d.get("modules") or [])].append(d["sec"])
        out += ["### 判断の中の LLM の呼び出しの並び（多い順）", "",
                "| 呼び出しの並び | 回数 | 秒（中央値） |", "|---|---|---|"]
        for k, v in sorted(combos.items(), key=lambda kv: -len(kv[1]))[:12]:
            out.append(f"| {k or '-'} | {len(v)} | {statistics.median(v):.2f} |")
        out.append("")
        by_agent: Dict[str, List[float]] = defaultdict(list)
        for d in think:
            by_agent[d["agent"]].append(d["sec"])
        out += ["### 人ごと", "", "| 名前 | 判断の数 | 秒（中央値） |", "|---|---|---|"]
        for a, v in sorted(by_agent.items()):
            out.append(f"| {a} | {len(v)} | {statistics.median(v):.2f} |")
        out.append("")
    return "\n".join(out)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="LLM の呼び出しの回数と時間を集計する")
    ap.add_argument("history_dir", help="<ログ>/history")
    args = ap.parse_args(argv)
    print(summarize(Path(args.history_dir)))


if __name__ == "__main__":
    main()
