"""1 試合の API の費用（探索側 ＋ 会議サーバー）を history/system/cost.json に残す。

  - 探索側：Aria の LLM 呼び出し（mineland/aria/llm.py のトークンの記録。main.log の TOKEN USAGE SUMMARY と同じ数）
  - 会議サーバー：brain/meeting_server.py が試合ごとに書く history/system/brain/usage.json（モデルごとの入力・出力トークン）
  - 値段は mineland/aria/llm.py の MODEL_CONFIGS（100 万トークンあたりの入力・出力の値段）。分からないモデルは 0 として
    unknown_models に名前を残す

cost.json の形:
    {"explore": {"models": {モデル: {"input", "output", "calls", "cost"}}, "cost"},
     "meeting": {...同じ形...}, "total": 合計（ドル）, "prices": {モデル: [入力, 出力]}, "unknown_models": [...]}
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

Price = Optional[Tuple[float, float]]


def model_price(model: str) -> Price:
    """100 万トークンあたりの（入力, 出力）の値段。分からなければ None"""
    try:
        from mineland.aria.llm import _find_model_config
    except Exception:  # noqa: BLE001  langchain の入っていない環境（集計だけのとき）
        return None
    cfg = _find_model_config(model)
    if cfg is None or cfg.input_price_per_1m is None or cfg.output_price_per_1m is None:
        return None
    return float(cfg.input_price_per_1m), float(cfg.output_price_per_1m)


def usage_cost(usage: Dict[str, Dict[str, int]], price: Callable[[str], Price] = model_price) -> Dict:
    models, total, unknown, prices = {}, 0.0, [], {}
    for m, u in sorted((usage or {}).items()):
        inp, out = int(u.get("input") or 0), int(u.get("output") or 0)
        p = price(m)
        if p is None:
            unknown.append(m)
            c = 0.0
        else:
            prices[m] = list(p)
            c = (inp * p[0] + out * p[1]) / 1_000_000
        total += c
        models[m] = {"input": inp, "output": out, "calls": int(u.get("calls") or 0), "cost": round(c, 6)}
    return {"models": models, "cost": round(total, 6), "unknown": unknown, "prices": prices}


def explore_usage() -> Dict[str, Dict[str, int]]:
    from mineland.aria.llm import get_token_tracker
    return get_token_tracker().get_usage()


def write_game_cost(history_dir, explore: Optional[Dict] = None, price: Callable[[str], Price] = model_price) -> Dict:
    system = Path(history_dir) / "system"
    ex = usage_cost(explore_usage() if explore is None else explore, price)
    usage_path = system / "brain" / "usage.json"
    meet_usage = json.loads(usage_path.read_text(encoding="utf-8")) if usage_path.exists() else {}
    me = usage_cost(meet_usage, price)
    out = {"explore": {"models": ex["models"], "cost": ex["cost"]},
           "meeting": {"models": me["models"], "cost": me["cost"]},
           "total": round(ex["cost"] + me["cost"], 6),
           "prices": {**ex["prices"], **me["prices"]},
           "unknown_models": sorted(set(ex["unknown"] + me["unknown"]))}
    system.mkdir(parents=True, exist_ok=True)
    (system / "cost.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
