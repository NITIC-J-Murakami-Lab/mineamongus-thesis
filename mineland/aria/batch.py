"""連続で回した試合の結果を、1 試合 1 行にまとめる（scripts/run_batch.py と summarize_batch.py が使う）。

使い方（標準ライブラリだけで動く）:
    python -m mineland.aria.batch <試合のフォルダ or バッチのフォルダ> ...     # 条件ごとの表を出す
    python -m mineland.aria.batch batch/parity_A --csv out.csv                # 1 試合 1 行の表も書き出す

1 試合のフォルダ（--agent-save-root）から読むもの:
    history/system/result.json      勝敗・tick・seed（試合のスクリプトが最後に書く）
    history/system/truth.jsonl      役職・キル・通報・会議・追放・タスク
    history/system/meetings.jsonl   投票（誰が誰に入れたか）
    history/system/condition.json   条件
    main.log                        30 秒の打ち切り・通報の失敗の数（無ければ数えない）

評価の主な指標（決めたもの）：インポスターの勝率、投票の正しさ。
  投票の正しさ = 追放のうちインポスターだった割合（eject_acc）と、生きているクルーの票のうちインポスターに入った割合
  （crew_vote_acc。スキップも分母に入れる）
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

WITNESS_WINDOW = 10          # tick。記録係の truth.md（finalize の既定）と同じ

RESULT_KIND = {
    "IMPOSTER WIN": ("imposter", "imposter"),
    "CREWMATE MISSION WIN": ("crew", "task"),
    "CREWMATE WIN": ("crew", "vote"),
    "TIMEOUT IMPOSTER WIN": ("imposter", "timeout"),
    "INVALID (DISCONNECT)": (None, "invalid"),
}

COLUMNS = [
    "game", "condition", "status", "result", "winner", "win_by", "role_seed", "task_seed", "imposters",
    "final_tick", "wall_min", "kills", "kills_witnessed", "meetings", "reports", "emergencies",
    "reports_by_imposter", "self_reports", "report_delay_med", "bodies_unreported",
    "ejections", "imposters_ejected", "crew_ejected", "skips",
    "crew_votes", "crew_votes_on_imposter", "crew_votes_skip",
    "tasks_done", "tasks_total", "explore_rooms_med", "quick_return", "js_timeouts", "report_fails",
]


def _jsonl(path: Path) -> List[Dict[str, Any]]:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def _json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _result_from_log(log: Path) -> Optional[str]:
    if not log.exists():
        return None
    m = re.findall(r"RESULT:\s*([A-Z ()]+?)\s*$", log.read_text(encoding="utf-8", errors="replace"), re.M)
    return m[-1].strip() if m else None


def _roles(truth: List[Dict[str, Any]]) -> Dict[str, str]:
    roles = {}
    for d in truth:
        if d.get("observer") and d.get("observer") != "(system)" and d.get("role"):
            roles[d["observer"]] = d["role"]
    return roles


def _explore(history: Path) -> Dict[str, Any]:
    """インポスターの探索の広さ（imposter_stats と同じ数え方）。すぐ戻る＝戻ったとき間に挟んだ部屋が 1 つだけ"""
    try:
        from mineland.aria.recorder.imposter_stats import analyze
        res = analyze(history)
    except Exception:
        return {"explore_rooms_med": None, "quick_return": None}
    rooms = [r for s in res.values() for r, d in zip(s.get("explore_rooms", []), s.get("explore_dist", [])) if d > 0]
    back: List[int] = []
    system = history / "system"
    for name in res:
        seq: List[str] = []
        for d in _jsonl(system / name / "track.jsonl"):
            if (d.get("phase") or 0) != 0 or not d.get("room") or d["room"] == "Hallway":
                continue
            if not seq or seq[-1] != d["room"]:
                seq.append(d["room"])
        for i, rm in enumerate(seq):
            prev = [j for j in range(i) if seq[j] == rm]
            if prev:
                back.append(len(set(seq[prev[-1] + 1:i])))
    return {"explore_rooms_med": statistics.median(rooms) if rooms else None,
            "quick_return": round(sum(1 for b in back if b == 1) / len(back), 3) if back else None}


def game_row(game_dir: Path) -> Dict[str, Any]:
    """1 試合のフォルダ → 1 行"""
    game_dir = Path(game_dir)
    system = game_dir / "history" / "system"
    res = _json(system / "result.json") or {}
    result = res.get("result") or _result_from_log(game_dir / "main.log")
    winner, win_by = RESULT_KIND.get(result or "", (None, None))
    status = "ok" if winner else ("invalid" if win_by == "invalid" else "error")
    if win_by == "timeout":
        status = "timeout"
    truth = _jsonl(system / "truth.jsonl")
    roles = _roles(truth)
    imps = [n for n, r in roles.items() if r == "imposter"] or list(res.get("imposters") or [])
    cond = (_json(system / "condition.json") or {}).get("condition") or res.get("condition")

    kills = {}
    for d in truth:
        if d.get("kind") == "kill":
            v = (d.get("data") or {}).get("victim")
            kills[(d.get("tick"), v)] = {"killer": d.get("observer"), "tick": d.get("tick"), "victim": v,
                                        "witnessed": bool((d.get("data") or {}).get("witnesses_seen"))}
    by_victim = {k["victim"]: k for k in kills.values()}
    # 目撃：キルの前後に犯人か被害者が見えていたクルー（truth.md の「目撃者（track から）」と同じ判定。仲間のインポスターは除く）
    try:
        from mineland.aria.recorder.store import witnesses
        tracks = {n: _jsonl(system / n / "track.jsonl") for n in roles}
        for k in kills.values():
            seers = witnesses(tracks, k["killer"] or "不明", k["victim"], int(k["tick"] or 0), WITNESS_WINDOW)
            dead = {x["victim"] for x in kills.values() if (x["tick"] or 0) < (k["tick"] or 0)}
            k["witnessed"] = any(roles.get(n) == "crewmate" and n not in dead for n in seers)
    except Exception:
        pass
    reports = [d.get("data") or {} for d in truth if d.get("kind") == "report" and d.get("observer") == "(system)"]
    meetings: Dict[int, Dict[str, Any]] = {}
    for d in truth:
        if d.get("kind") == "meeting_start":
            data = d.get("data") or {}
            meetings.setdefault(int(data.get("meeting") or 0), data)
    votes_res: Dict[int, Dict[str, Any]] = {}
    for d in truth:
        if d.get("kind") == "vote_result":
            data = d.get("data") or {}
            votes_res.setdefault(int(data.get("meeting") or len(votes_res) + 1), data)
    ejected = [v for v in votes_res.values() if v.get("ejected")]

    delays, reported = [], set()
    for r in reports:
        k = by_victim.get(r.get("victim"))
        reported.add(r.get("victim"))
        if k and r.get("tick") is not None and k["tick"] is not None:
            delays.append(int(r["tick"]) - int(k["tick"]))
    self_rep = sum(1 for r in reports if by_victim.get(r.get("victim"), {}).get("killer") == r.get("reporter"))

    # 投票：クルーの票（meetings.jsonl の vote。投票した時点で生きていた人だけが投票できる）
    crew_votes = on_imp = skip = 0
    for d in _jsonl(system / "meetings.jsonl"):
        if d.get("kind") != "vote" or roles.get(d.get("who")) != "crewmate":
            continue
        crew_votes += 1
        tgt = str(d.get("text") or "").strip()
        if tgt.lower() in ("skip", "", "none"):
            skip += 1
        elif roles.get(tgt) == "imposter":
            on_imp += 1

    tasks = next((d.get("data") or {} for d in truth if d.get("kind") == "crew_tasks"), {}).get("tasks") or {}
    tasks_total = sum(len(v) for v in tasks.values()) if tasks else None
    log = game_dir / "main.log"
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    row = {
        "game": game_dir.name, "condition": cond, "status": status, "result": result, "winner": winner,
        "win_by": win_by, "role_seed": res.get("role_seed"), "task_seed": res.get("task_seed"),
        "imposters": "・".join(imps),
        "final_tick": res.get("final_tick") or max((int(d.get("tick") or 0) for d in truth), default=None),
        "wall_min": round(res["wall_sec"] / 60, 1) if res.get("wall_sec") else None,
        "kills": len(kills), "kills_witnessed": sum(1 for k in kills.values() if k["witnessed"]),
        "meetings": len(meetings), "reports": len(reports),
        "emergencies": sum(1 for m in meetings.values() if m.get("trigger") not in ("report", None)),
        "reports_by_imposter": sum(1 for r in reports if roles.get(r.get("reporter")) == "imposter"),
        "self_reports": self_rep,
        "report_delay_med": statistics.median(delays) if delays else None,
        "bodies_unreported": sum(1 for k in kills.values() if k["victim"] not in reported),
        "ejections": len(ejected),
        "imposters_ejected": sum(1 for v in ejected if v.get("ejected_role") == "imposter"),
        "crew_ejected": sum(1 for v in ejected if v.get("ejected_role") not in ("imposter", None)),
        "skips": sum(1 for v in votes_res.values() if not v.get("ejected")),
        "crew_votes": crew_votes, "crew_votes_on_imposter": on_imp, "crew_votes_skip": skip,
        "tasks_done": sum(1 for d in truth if d.get("kind") == "mission_done"), "tasks_total": tasks_total,
        "js_timeouts": text.count("[JSTimeout]"),
        "report_fails": len(re.findall(r"\[Report\] \w+: .*(?:失敗|ではない|ない)", text)),
    }
    row.update(_explore(game_dir / "history"))
    # 会議の tips の版（run_batch.py が書く tips_used.json。tips を使っていない試合は None）
    row["tips_version"] = (_json(game_dir / "tips_used.json") or {}).get("version")
    return row


# ── まとめ ────────────────────────────────────────────────────────────

def wilson(k: int, n: int, z: float = 1.96) -> Optional[tuple]:
    """割合の 95% の幅（Wilson）"""
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, c - h), min(1.0, c + h))


def _pct(k: int, n: int) -> str:
    if n <= 0:
        return "-"
    lo, hi = wilson(k, n)
    return f"{k / n * 100:.0f}%（{lo * 100:.0f}〜{hi * 100:.0f}%、{k}/{n}）"


def _med(xs: Iterable[Any]) -> str:
    xs = [x for x in xs if x is not None]
    return f"{statistics.median(xs):g}" if xs else "-"


def summarize(rows: Sequence[Dict[str, Any]]) -> str:
    by: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        key = str(r.get("condition")) + (f"・tips 版 {r['tips_version']}" if r.get("tips_version") is not None else "")
        by.setdefault(key, []).append(r)
    lines = ["| 条件 | 試合（使えた / 全部） | インポスターの勝率 | 追放のうちインポスター | クルーの票のうちインポスター | "
             "クルーの票のスキップ | 勝ち方（キル・時間切れ / タスク / 追放） | キル（中央値） | 長さ tick（中央値） | 自分で通報 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for cond, rs in sorted(by.items()):
        ok = [r for r in rs if r.get("winner")]
        imp_win = sum(1 for r in ok if r["winner"] == "imposter")
        ej = sum(r["ejections"] for r in ok)
        ej_imp = sum(r["imposters_ejected"] for r in ok)
        cv = sum(r["crew_votes"] for r in ok)
        cv_imp = sum(r["crew_votes_on_imposter"] for r in ok)
        cv_skip = sum(r["crew_votes_skip"] for r in ok)
        rep = sum(r["reports"] for r in ok)
        selfr = sum(r["reports_by_imposter"] for r in ok)
        how = "{} / {} / {}".format(sum(1 for r in ok if r["win_by"] in ("imposter", "timeout")),
                                    sum(1 for r in ok if r["win_by"] == "task"),
                                    sum(1 for r in ok if r["win_by"] == "vote"))
        lines.append(f"| {cond} | {len(ok)} / {len(rs)} | {_pct(imp_win, len(ok))} | {_pct(ej_imp, ej)} | "
                     f"{_pct(cv_imp, cv)} | {_pct(cv_skip, cv)} | {how} | {_med(r['kills'] for r in ok)} | "
                     f"{_med(r['final_tick'] for r in ok)} | {_pct(selfr, rep)} |")
    return "\n".join(lines)


def find_games(paths: Sequence[str]) -> List[Path]:
    out = []
    for p in paths:
        p = Path(p)
        if (p / "history").is_dir():
            out.append(p)
        elif p.is_dir():
            out += sorted(d for d in p.iterdir() if d.is_dir() and (d / "history").is_dir())
    return out


def write_csv(rows: Sequence[Dict[str, Any]], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="連続で回した試合を条件ごとにまとめる")
    ap.add_argument("paths", nargs="+", help="試合のフォルダか、試合のフォルダが並んだバッチのフォルダ")
    ap.add_argument("--csv", type=str, default=None, help="1 試合 1 行の表をここに書き出す")
    a = ap.parse_args(argv)
    rows = [game_row(g) for g in find_games(a.paths)]
    if a.csv:
        write_csv(rows, Path(a.csv))
    print(summarize(rows))


if __name__ == "__main__":
    main()
