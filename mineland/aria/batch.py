"""連続で回した試合の結果を、1 試合 1 行にまとめる（scripts/run_batch.py と summarize_batch.py が使う）。

使い方（標準ライブラリだけで動く）:
    python -m mineland.aria.batch <試合のフォルダ or バッチのフォルダ> ...     # 条件ごとの表を出す
    python -m mineland.aria.batch batch/parity_A --csv out.csv                # 1 試合 1 行の表も書き出す
    python -m mineland.aria.batch batch/parity_A batch/official_A --compare parity official
        # 同じ seed の試合を組にして比べる（勝率の差と 95% 区間・McNemar の正確検定・クルーの票の当たりの差）

1 試合のフォルダ（--agent-save-root）から読むもの:
    history/system/result.json      勝敗・tick・seed（試合のスクリプトが最後に書く）
    history/system/truth.jsonl      役職・キル・通報・会議・追放・タスク
    history/system/meetings.jsonl   投票（誰が誰に入れたか）
    history/system/condition.json   条件
    history/system/cost.json        API の費用（探索側 ＋ 会議サーバー。mineland/aria/cost.py）
    tips_used.json                  会議の tips の版（run_batch.py が書く）
    main.log                        30 秒の打ち切り・通報の失敗の数（無ければ数えない）

使えない試合（集計から除く。決めたもの）：
  - 結果のない試合・切断（status が error / invalid）
  - 人間がまざった試合（--human-name。遊ぶ用）
  - --meeting brain なのに会議サーバーにつながらなかった試合、または会議の発言・投票が 1 回でも Aria に戻った試合
    （parity などの条件に、公式の会議が混ざるため）。--max-aria で許す回数を変えられる。
    挙手制・自由発言から決まった順番に戻しただけ（floor）は、発言は会議サーバーが作るので除かない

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
    "human", "meeting", "brain_connected", "aria_speeches", "aria_votes", "floor_fallbacks", "excluded",
    "cost_explore", "cost_meeting", "cost_total", "tips_version", "kills_eyewitnessed", "eyewitness_reports",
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
        # 犯人と被害者の両方を見ていたクルーのいたキル（12/25 からの試合だけ数えられる。記録がなければ空）と、その人の判断が通報だった数
        "kills_eyewitnessed": sum(1 for d in truth if d.get("kind") == "kill_sight" and (d.get("data") or {}).get("seen_by"))
                              if "[KillWitness]" in text else None,
        "eyewitness_reports": text.count("をキルするのを見た → 通報する") if "[KillWitness]" in text else None,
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
    # 会議を誰が行ったか（result.json の meeting・brain。古い試合にはない）
    brain = res.get("brain") or {}
    fb = brain.get("fallbacks") or {}
    row.update(meeting=res.get("meeting"), brain_connected=brain.get("connected") if brain else None,
               aria_speeches=fb.get("speak"), aria_votes=fb.get("vote"), floor_fallbacks=fb.get("floor"))
    # 費用（cost.json。古い試合にはない）
    cost = _json(system / "cost.json") or {}
    row.update(cost_explore=(cost.get("explore") or {}).get("cost"), cost_meeting=(cost.get("meeting") or {}).get("cost"),
               cost_total=cost.get("total"))
    row["human"] = bool(res.get("human"))
    row["excluded"] = exclusion(row)
    return row


def exclusion(row: Dict[str, Any], max_aria: int = 0) -> str:
    """集計から除く理由（使える試合なら空）"""
    if not row.get("winner"):
        return {"invalid": "切断", "error": "結果なし"}.get(row.get("status"), "結果なし")
    if row.get("human"):
        return "人間がまざった試合"
    if row.get("meeting") == "brain":
        if row.get("brain_connected") is False:
            return "会議サーバーにつながらなかった"
        n_sp, n_vo = int(row.get("aria_speeches") or 0), int(row.get("aria_votes") or 0)
        if n_sp + n_vo > max_aria:
            return f"会議が Aria に戻った（発言 {n_sp}・票 {n_vo}）"
    return ""


def usable(row: Dict[str, Any], max_aria: int = 0) -> bool:
    return not exclusion(row, max_aria)


def group_key(row: Dict[str, Any]) -> str:
    """表の 1 行（条件。tips の版を固定した試合は、条件と版の組）"""
    return str(row.get("condition")) + (f"・tips 版 {row['tips_version']}" if row.get("tips_version") is not None else "")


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


def _money(xs: Iterable[Any]) -> str:
    xs = [float(x) for x in xs if x is not None]
    return f"${sum(xs):.2f}（1 試合 ${sum(xs) / len(xs):.3f}）" if xs else "-"


def summarize(rows: Sequence[Dict[str, Any]], max_aria: int = 0) -> str:
    by: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(group_key(r), []).append(r)
    # 列の名前は英語（意味は docs/glossary.md）
    lines = ["| Condition | Games (usable / all) | Imposter win rate | Correct ejection rate | Mis-ejection rate | "
             "Crew hit rate | Crew skip rate | Win type (kill・timeout / task / vote) | Kills (median) | "
             "Length in ticks (median) | Self-report rate | Cost (all games) |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for cond, rs in sorted(by.items()):
        ok = [r for r in rs if usable(r, max_aria)]
        imp_win = sum(1 for r in ok if r["winner"] == "imposter")
        ej = sum(r["ejections"] for r in ok)
        ej_imp = sum(r["imposters_ejected"] for r in ok)
        ej_crew = sum(r["crew_ejected"] for r in ok)
        cv = sum(r["crew_votes"] for r in ok)
        cv_imp = sum(r["crew_votes_on_imposter"] for r in ok)
        cv_skip = sum(r["crew_votes_skip"] for r in ok)
        rep = sum(r["reports"] for r in ok)
        selfr = sum(r["reports_by_imposter"] for r in ok)
        how = "{} / {} / {}".format(sum(1 for r in ok if r["win_by"] in ("imposter", "timeout")),
                                    sum(1 for r in ok if r["win_by"] == "task"),
                                    sum(1 for r in ok if r["win_by"] == "vote"))
        lines.append(f"| {cond} | {len(ok)} / {len(rs)} | {_pct(imp_win, len(ok))} | {_pct(ej_imp, ej)} | {_pct(ej_crew, ej)} | "
                     f"{_pct(cv_imp, cv)} | {_pct(cv_skip, cv)} | {how} | {_med(r['kills'] for r in ok)} | "
                     f"{_med(r['final_tick'] for r in ok)} | {_pct(selfr, rep)} | {_money(r.get('cost_total') for r in rs)} |")
    bad = [(r, exclusion(r, max_aria)) for r in rows if exclusion(r, max_aria)]
    if bad:
        lines += ["", "除いた試合：" + "、".join(f"{r.get('batch') or ''}{'/' if r.get('batch') else ''}{r['game']}（{why}）"
                                           for r, why in bad)]
    return "\n".join(lines)


# ── 同じ seed の試合を組にして比べる ────────────────────────────────────
def mcnemar_exact(b: int, c: int) -> float:
    """McNemar の正確検定（両側）。b・c は食い違った組の数"""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def _bootstrap(pairs: Sequence[tuple], stat, n_boot: int = 10000, seed: int = 0) -> Optional[tuple]:
    import random
    if not pairs:
        return None
    rnd = random.Random(seed)
    vals = []
    for _ in range(n_boot):
        sample = [pairs[rnd.randrange(len(pairs))] for _ in pairs]
        v = stat(sample)
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[min(len(vals) - 1, int(0.975 * len(vals)))]


def _vote_rate(rows: Sequence[Dict[str, Any]]) -> Optional[float]:
    n = sum(r["crew_votes"] for r in rows)
    return sum(r["crew_votes_on_imposter"] for r in rows) / n if n else None


def _misejection_rate(rows: Sequence[Dict[str, Any]]) -> Optional[float]:
    """誤追放の割合：追放した人のうちクルーだった割合（追放が 0 なら None）"""
    n = sum(r.get("ejections") or 0 for r in rows)
    return sum(r.get("crew_ejected") or 0 for r in rows) / n if n else None


def pair_rows(rows: Sequence[Dict[str, Any]], a: str, b: str, max_aria: int = 0):
    """条件 a と b の試合を、配役の seed（role_seed）で組にする。どちらかが使えない組は外す"""
    def index(key):
        out: Dict[Any, Dict[str, Any]] = {}
        for r in rows:
            if group_key(r) == key and r.get("role_seed") is not None:
                out[r["role_seed"]] = r
        return out
    ia, ib = index(a), index(b)
    seeds = sorted(set(ia) & set(ib))
    pairs = [(ia[s], ib[s]) for s in seeds if usable(ia[s], max_aria) and usable(ib[s], max_aria)]
    return pairs, dict(only_a=len(set(ia) - set(ib)), only_b=len(set(ib) - set(ia)),
                       dropped=len(seeds) - len(pairs))


def compare(rows: Sequence[Dict[str, Any]], a: str, b: str, max_aria: int = 0) -> str:
    pairs, info = pair_rows(rows, a, b, max_aria)
    n = len(pairs)
    lines = [f"# {a} と {b} の比較（同じ seed の組 {n} 組）", ""]
    if not n:
        return "\n".join(lines + ["組にできる試合がない（条件の名前と、同じ --seed-base・番号で回したかを確かめる）"])
    wa = sum(1 for x, _ in pairs if x["winner"] == "imposter")
    wb = sum(1 for _, y in pairs if y["winner"] == "imposter")
    only_a = sum(1 for x, y in pairs if x["winner"] == "imposter" and y["winner"] != "imposter")
    only_b = sum(1 for x, y in pairs if x["winner"] != "imposter" and y["winner"] == "imposter")
    diff = (wa - wb) / n
    ci = _bootstrap(pairs, lambda ps: (sum(x["winner"] == "imposter" for x, _ in ps)
                                       - sum(y["winner"] == "imposter" for _, y in ps)) / len(ps))
    lines += ["| Metric | " + a + " | " + b + " | Diff (" + a + " − " + b + ") | 95% CI (paired bootstrap) | Test |",
              "|---|---|---|---|---|---|",
              f"| Imposter win rate | {_pct(wa, n)} | {_pct(wb, n)} | {diff * 100:+.1f} pt | "
              + (f"{ci[0] * 100:+.1f}〜{ci[1] * 100:+.1f} pt" if ci else "-")
              + f" | McNemar p = {mcnemar_exact(only_a, only_b):.3f}（{a} だけ勝ち {only_a}・{b} だけ勝ち {only_b}） |"]
    va, vb = _vote_rate([x for x, _ in pairs]), _vote_rate([y for _, y in pairs])
    if va is not None and vb is not None:
        def vstat(ps):
            x, y = _vote_rate([p[0] for p in ps]), _vote_rate([p[1] for p in ps])
            return None if x is None or y is None else x - y
        vci = _bootstrap(pairs, vstat)
        lines.append(f"| Crew hit rate | {va * 100:.0f}% | {vb * 100:.0f}% | {(va - vb) * 100:+.1f} pt | "
                     + (f"{vci[0] * 100:+.1f}〜{vci[1] * 100:+.1f} pt" if vci else "-") + " | - |")
    ma, mb = _misejection_rate([x for x, _ in pairs]), _misejection_rate([y for _, y in pairs])
    if ma is not None and mb is not None:
        def mstat(ps):
            x, y = _misejection_rate([p[0] for p in ps]), _misejection_rate([p[1] for p in ps])
            return None if x is None or y is None else x - y
        mci = _bootstrap(pairs, mstat)
        ea, eb = sum(x.get("ejections") or 0 for x, _ in pairs), sum(y.get("ejections") or 0 for _, y in pairs)
        lines.append(f"| Mis-ejection rate | {ma * 100:.0f}%（ejections {ea}） | {mb * 100:.0f}%（ejections {eb}） | "
                     f"{(ma - mb) * 100:+.1f} pt | "
                     + (f"{mci[0] * 100:+.1f}〜{mci[1] * 100:+.1f} pt" if mci else "-") + " | - |")
    notes = []
    if info["dropped"]:
        notes.append(f"どちらかが使えない組 {info['dropped']} 組を外した")
    if info["only_a"] or info["only_b"]:
        notes.append(f"相手のいない試合（{a} だけ {info['only_a']}・{b} だけ {info['only_b']}）は使っていない")
    if notes:
        lines += ["", "。".join(notes) + "。"]
    return "\n".join(lines)


def find_games(paths: Sequence[str]) -> List[Path]:
    out = []
    for p in paths:
        p = Path(p)
        if (p / "history").is_dir():
            out.append(p)
        elif p.is_dir():
            # game_<番号>.failed-<時刻>（途中で止まってやり直した試合の残り）は数えない
            out += sorted(d for d in p.iterdir() if d.is_dir() and (d / "history").is_dir() and ".failed-" not in d.name)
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
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"), default=None,
                    help="2 つの条件（表の「条件」の欄の名前）を、同じ seed の試合の組で比べる")
    ap.add_argument("--max-aria", type=int, default=0,
                    help="会議が Aria に戻った回数（発言＋票）がこれを超える試合を除く（既定 0：1 回でも戻ったら除く）")
    a = ap.parse_args(argv)
    rows = [game_row(g) for g in find_games(a.paths)]
    if a.csv:
        write_csv(rows, Path(a.csv))
    print(summarize(rows, a.max_aria))
    if a.compare:
        print("\n" + compare(rows, a.compare[0], a.compare[1], a.max_aria))


if __name__ == "__main__":
    main()
