"""インポスターの探索の記録：キルできる時間をどう使ったか。

使い方（標準ライブラリだけで動く）:
    python -m mineland.aria.recorder.imposter_stats <ログ>/history
    python mineland/aria/recorder/imposter_stats.py <ログ>/history --json

読むもの:
    system/truth.jsonl            役職・キル
    system/<名前>/track.jsonl     観測ごとの tick・phase・attack_ready・見えている人・モード
    system/patrol.jsonl           巡回の候補と選んだもの（patrol.py。あれば）

出すもの（インポスターごと。「キルできる時間」は、探索中（phase 0）・生きている・アタック可能の時間）
    ready      キルできる時間（tick）
    crew_seen  そのうち、仲間以外のプレイヤーが見えていた時間の割合
    modes      そのうちの、モードごとの割合（EXPLORE・KILL・MISSION…）
    kills      キルの数
    to_kill    アタック可能になってからキルするまでの tick（キルごと）
    to_sight   アタック可能になってから、最初に仲間以外が見えるまでの tick（アタック可能になった回ごと）
    patrol     巡回を選んだ回数（patrol.jsonl があれば）
    explore    探索のひと続き（EXPLORE が続いた間。アタック可能かは問わない）ごとの、入った部屋の数（Hallway は数えない。
               始めにいた部屋も 1）と歩いた距離。中央値で出す（map_hint の前後を比べる）
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

GAP_CAP = 40          # 観測の間が開きすぎたとき（会議の切り替わりなど）に数える長さの上限


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def roles(truth: List[Dict[str, Any]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for d in truth:
        if d.get("observer") and d.get("role"):
            out.setdefault(d["observer"], d["role"])
    return out


def explore_spread(rows: List[Dict[str, Any]]) -> List[Dict[str, float]]:
    """EXPLORE のひと続きごとの {"rooms": 入った部屋の数, "dist": 歩いた距離（xz）, "ticks": 長さ}"""
    out: List[Dict[str, float]] = []
    cur: Optional[Dict[str, Any]] = None
    for d in rows:
        on = d.get("mode") == "EXPLORE" and (d.get("phase") or 0) == 0 and d.get("pos")
        if not on:
            if cur:
                out.append({"rooms": len(cur["rooms"]), "dist": round(cur["dist"], 1),
                            "ticks": cur["last"] - cur["start"]})
            cur = None
            continue
        pos, tick, room = d["pos"], int(d.get("tick", 0)), d.get("room")
        if cur is None:
            cur = {"rooms": [], "dist": 0.0, "start": tick, "last": tick, "pos": pos}
        else:
            cur["dist"] += ((pos[0] - cur["pos"][0]) ** 2 + (pos[2] - cur["pos"][2]) ** 2) ** 0.5
            cur["pos"], cur["last"] = pos, tick
        if room and room != "Hallway" and room not in cur["rooms"]:
            cur["rooms"].append(room)
    if cur:
        out.append({"rooms": len(cur["rooms"]), "dist": round(cur["dist"], 1), "ticks": cur["last"] - cur["start"]})
    return out


def stats_for(name: str, mates: List[str], rows: List[Dict[str, Any]], kills: List[int],
              patrol: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = seen = 0
    modes: Counter = Counter()
    to_sight: List[int] = []
    run_start: Optional[int] = None       # 今のアタック可能の始まり
    sighted = False
    starts: List[int] = []
    prev: Optional[tuple] = None          # 前の観測の (tick, キルできたか, モード, クルーが見えたか)。その次の観測までを数える
    for d in rows:
        tick = int(d.get("tick", 0))
        ok = bool(d.get("attack_ready")) and (d.get("phase") or 0) == 0 and not d.get("ghost")
        crew = bool([p for p in d.get("visible") or [] if p != name and p not in mates])
        if prev is not None and prev[1]:
            dt = min(GAP_CAP, tick - prev[0])
            ready += dt
            modes[prev[2]] += dt
            if prev[3]:
                seen += dt
        if ok and run_start is None:
            run_start, sighted = tick, False
            starts.append(tick)
        elif not ok:
            run_start = None
        if ok and crew and not sighted:
            to_sight.append(tick - run_start)
            sighted = True
        prev = (tick, ok, d.get("mode") or "?", crew)
    to_kill = []
    for k in kills:
        before = [s for s in starts if s <= k]
        if before:
            to_kill.append(k - before[-1])
    mine = [p for p in patrol if p.get("who") == name]
    spread = explore_spread(rows)
    return {
        "explore_rooms": [e["rooms"] for e in spread],
        "explore_dist": [e["dist"] for e in spread],
        "ready": ready,
        "crew_seen": round(seen / ready, 3) if ready else None,
        "modes": {m: round(v / ready, 3) for m, v in modes.most_common()} if ready else {},
        "kills": len(kills),
        "to_kill": to_kill,
        "to_sight": to_sight,
        "patrol": sum(1 for p in mine if p.get("chosen")),
        "move_decisions": len(mine),
    }


def analyze(history: Path) -> Dict[str, Dict[str, Any]]:
    system = Path(history) / "system"
    truth = _read_jsonl(system / "truth.jsonl")
    rl = roles(truth)
    imps = sorted(n for n, r in rl.items() if r == "imposter")
    patrol = _read_jsonl(system / "patrol.jsonl")
    out = {}
    for n in imps:
        kills = sorted({int(d["tick"]) for d in truth if d.get("kind") == "kill" and d.get("observer") == n})
        rows = _read_jsonl(system / n / "track.jsonl")
        out[n] = stats_for(n, [m for m in imps if m != n], rows, kills, patrol)
    return out


def _med(xs: List[int]) -> str:
    return f"{statistics.median(xs):.0f}" if xs else "-"


def render(res: Dict[str, Dict[str, Any]]) -> str:
    lines = ["| インポスター | キルできる時間 | クルーが見えていた | 探索 | キル | タスクのふり | キル数 | "
             "キルまで（中央値） | 最初に見えるまで（中央値） | 巡回 | 探索 1 回の部屋数（中央値） | 探索 1 回の距離（中央値） |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for n, s in res.items():
        md = s["modes"]
        pct = lambda v: "-" if v is None else f"{v * 100:.0f}%"  # noqa: E731
        lines.append(f"| {n} | {s['ready']} | {pct(s['crew_seen'])} | {pct(md.get('EXPLORE', 0))} | "
                     f"{pct(md.get('KILL', 0))} | {pct(md.get('MISSION', 0))} | {s['kills']} | "
                     f"{_med(s['to_kill'])} ({len(s['to_kill'])}) | {_med(s['to_sight'])} ({len(s['to_sight'])}) | "
                     f"{s['patrol']}/{s['move_decisions']} | {_med(s['explore_rooms'])} ({len(s['explore_rooms'])}) | "
                     f"{_med(s['explore_dist'])} |")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("history", type=Path)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = analyze(a.history)
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else render(res))


if __name__ == "__main__":
    main()
