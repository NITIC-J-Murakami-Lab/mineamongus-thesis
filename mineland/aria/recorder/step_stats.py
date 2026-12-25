"""探索の1ステップの長さと、行動を終えて待たされていた時間を調べる。

公式スクリプトの探索は、全員が同時に考えて行動（JS のコード）を決め、全員のコードが終わるまで
次に進まない。クルーのタスク（歩いて、ボタンを押して、90 秒動かずに待つ）とインポスターの尾行
（相手がその時いた地点まで歩くだけ）では長さが大きく違うので、インポスターが長く待たされている
のではないか、を確かめる。

使い方（コンテナの中でも、ログを持ってきた手元でもよい。標準ライブラリだけで動く）:
    python -m mineland.aria.recorder.step_stats <ログ>/history
    python mineland/aria/recorder/step_stats.py <ログ>/history --steps 20   # ステップごとの表も出す

読むもの:
    system/meta.json               役職
    system/<名前>/track.jsonl      観測ごとの位置・タスク中か・コードが動いているか（running。新しい記録だけ）
    system/<名前>/plans.jsonl      プランナーの判断（tick・モード・狙い）

コードがいつ終わったか:
    track.jsonl に running（MineLand の code_info.is_running）があれば、それで決める。
    古い記録にはないので、そのときは「最後に動いた（0.3 ブロックより大きく動いた）か、タスク中だった観測」
    を行動の終わりとみなす（近い値）。
"""

from __future__ import annotations

import argparse
import bisect
import json
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

Pos = Tuple[float, float, float]
MOVE_EPS = 0.3        # これより大きく動いたら「動いていた」
CLOSE_DIST = 4.0      # 尾行の相手にここまで近づけたら「追いついた」


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def _dist(a: Optional[Sequence[float]], b: Optional[Sequence[float]]) -> Optional[float]:
    if not a or not b:
        return None
    return sum((float(p) - float(q)) ** 2 for p, q in zip(a, b)) ** 0.5


class Track:
    """1人分の track.jsonl。tick から、その時点の位置を引ける"""

    def __init__(self, recs: List[Dict[str, Any]]):
        self.recs = sorted((r for r in recs if r.get("tick") is not None), key=lambda r: r["tick"])
        self.ticks = [r["tick"] for r in self.recs]

    def at(self, tick: int) -> Optional[Dict[str, Any]]:
        """tick 以前で一番新しい観測"""
        i = bisect.bisect_right(self.ticks, tick) - 1
        return self.recs[i] if i >= 0 else None

    def between(self, t0: int, t1: int) -> List[Dict[str, Any]]:
        return self.recs[bisect.bisect_left(self.ticks, t0):bisect.bisect_right(self.ticks, t1)]

    def has_running(self) -> bool:
        return any("running" in r for r in self.recs)


def load(history_dir: Path):
    sysdir = history_dir / "system"
    roles = {}
    meta = sysdir / "meta.json"
    if meta.exists():
        roles = json.loads(meta.read_text(encoding="utf-8")).get("roles", {}) or {}
    names = sorted(p.name for p in sysdir.iterdir() if p.is_dir() and (p / "track.jsonl").exists())
    tracks = {n: Track(_read_jsonl(sysdir / n / "track.jsonl")) for n in names}
    plans = {n: _read_jsonl(sysdir / n / "plans.jsonl") for n in names}
    return roles, names, tracks, plans


def decision_ticks(name: str, tracks: Dict[str, Track], plans: Dict[str, List[dict]]) -> List[int]:
    """その人が新しい行動を始めた tick（track の action == "new"。なければプランナーの判断の tick）"""
    news = [r["tick"] for r in tracks[name].recs if r.get("action") == "new" and r.get("phase", 0) == 0]
    if news:
        return sorted(set(news))
    return sorted({int(p["tick"]) for p in plans[name] if p.get("tick") is not None})


def busy_until(tr: Track, t0: int, t1: int) -> Optional[int]:
    """t0 に始めた行動が終わった tick（t0〜t1 の間）。分からなければ None"""
    obs = tr.between(t0, t1)
    if not obs:
        return None
    if any("running" in r for r in obs):
        for r in obs:
            if r["tick"] > t0 and r.get("running") is False:
                return r["tick"]
        return t1
    # 古い記録：最後に動いたか、タスク中だった観測
    last = t0
    prev = None
    for r in obs:
        moved = prev is not None and (_dist(prev.get("pos"), r.get("pos")) or 0) > MOVE_EPS
        if moved or r.get("doing_mission"):
            last = r["tick"]
        prev = r
    return last


def in_meeting(tr: Track, t0: int, t1: int) -> bool:
    return any(r.get("phase", 0) != 0 for r in tr.between(t0, t1))


def intervals(name: str, tracks, plans) -> List[Tuple[int, int]]:
    """その人が考えてから、次に考えるまでの区間（会議をまたぐものは除く）。
    公式の進め方では全員が同じ tick に考えるので、全員の区間がそろう。--async-steps では人ごとに違う"""
    ds = decision_ticks(name, tracks, plans)
    return [(a, b) for a, b in zip(ds, ds[1:]) if not in_meeting(tracks[name], a, b)]


def time_with(tr: Track, a: int, b: int, pred) -> int:
    """a〜b の間で pred(観測) が真だった時間（tick）。観測から次の観測までは同じ状態とみなす"""
    obs = tr.between(a, b)
    total = 0
    for r, nxt in zip(obs, obs[1:] + [{"tick": b}]):
        if pred(r):
            total += max(0, min(nxt["tick"], b) - r["tick"])
    return total


def plan_at(plans: List[dict], t: int, slack: int = 20) -> Optional[dict]:
    """t の時点（少し後まで）で最新のプランナーの判断"""
    best = None
    for p in plans:
        pt = p.get("tick")
        if pt is not None and int(pt) <= t + slack and (best is None or int(pt) >= int(best["tick"])):
            best = p
    return best


def _cooldown(r: Optional[dict]) -> Optional[bool]:
    """キルの待ち時間中か（attack_ready が 0 / False）。分からなければ None"""
    v = None if not r else (r.get("attack_ready") if r.get("attack_ready") is not None else r.get("atk_ready"))
    if v is None:
        return None
    return not bool(v)


def analyze(history_dir: Path, show_steps: int = 0) -> str:
    roles, names, tracks, plans = load(history_dir)
    if not names:
        return f"{history_dir}/system/*/track.jsonl が見つからない"
    exact = all(tracks[n].has_running() for n in names)
    out = [f"# 探索のステップの長さ（{history_dir}）", "",
           "コードの終わりの決め方: " + ("code_info.is_running（正確）" if exact
                                       else "最後に動いた観測（近い値。新しい記録係で回すと正確になる）"), "",
           "1区間 ＝ その人が考えてから、次に考えるまで（会議をまたぐものは除く。20 tick ＝ 1 秒）", ""]

    per: Dict[str, Dict[str, List[float]]] = {}
    rows = []
    chase = []
    for n in names:
        tr = tracks[n]
        for t0, t1 in intervals(n, tracks, plans):
            st = tr.at(t0)
            if st is None or st.get("ghost"):
                continue
            end = busy_until(tr, t0, t1)
            if end is None:
                continue
            busy, idle = end - t0, t1 - end
            mission = time_with(tr, end, t1, lambda r: bool(r.get("doing_mission")))
            d = per.setdefault(roles.get(n, "?"), {"len": [], "busy": [], "idle": [], "share": [], "mission": []})
            d["len"].append(t1 - t0)
            d["busy"].append(busy)
            d["idle"].append(idle)
            d["mission"].append(mission)
            d["share"].append(idle / (t1 - t0) if t1 > t0 else 0.0)
            rows.append((t0, n, t1 - t0, busy, idle, mission))

            # インポスターの尾行：この区間の判断が KILL モードで相手がいれば、相手との距離を追う
            if roles.get(n) != "imposter":
                continue
            p = plan_at(plans[n], t0)
            target = (p or {}).get("target")
            if not p or str(p.get("mode", "")).upper() != "KILL" or target not in tracks:
                continue
            you0 = tracks[target].at(t0)
            if you0 is None or you0.get("ghost"):
                continue

            def dist_at(t):
                me, you = tr.at(t), tracks[target].at(t)
                return _dist(me.get("pos") if me else None, you.get("pos") if you else None)
            d0, de, d1 = dist_at(t0), dist_at(end), dist_at(t1)
            dmin = min((x for x in (dist_at(r["tick"]) for r in tr.between(t0, t1)) if x is not None), default=None)
            if d0 is not None and d1 is not None:
                chase.append((n, t0, target, d0, de, d1, dmin, idle, _cooldown(st)))
    if not rows:
        return "\n".join(out + ["探索の区間が見つからない"])

    out += ["## 役職ごとの、区間の長さ・自分の行動の長さ・終わってから次に考えるまで待たされた時間（tick）", "",
            "待ちのうちタスク中：行動（コード）が終わったあと、タスクのためにその場で待っていた時間（doing_mission）", "",
            "| 役職 | 区間の数 | 区間の長さ（中央値） | 行動の長さ（中央値） | 待ち（中央値） | 待ち（平均） | 待ちのうちタスク中（平均） | 区間に占める待ちの割合（平均） |",
            "|---|---|---|---|---|---|---|---|"]
    for role in sorted(per):
        d = per[role]
        out.append(f"| {role} | {len(d['len'])} | {statistics.median(d['len']):.0f} | {statistics.median(d['busy']):.0f} | "
                   f"{statistics.median(d['idle']):.0f} | {statistics.mean(d['idle']):.0f} | "
                   f"{statistics.mean(d['mission']):.0f} | {100 * statistics.mean(d['share']):.0f}% |")
    out.append("")

    if chase:
        ends = [c[4] for c in chase if c[4] is not None]
        known = [c for c in chase if c[8] is not None]
        out += ["## インポスターの尾行（KILL モードの判断ごと）", "",
                f"- 判断の数: {len(chase)}",
                f"- 相手との距離（中央値）: 判断のとき {statistics.median(c[3] for c in chase):.1f} → "
                f"自分の行動が終わったとき {statistics.median(ends) if ends else float('nan'):.1f} → "
                f"次に考えるとき {statistics.median(c[5] for c in chase):.1f} ブロック",
                f"- 次に考えるまでに {CLOSE_DIST:.0f} ブロック以内まで近づけた割合: "
                f"{100 * sum(1 for c in chase if c[6] is not None and c[6] <= CLOSE_DIST) / len(chase):.0f}%",
                f"- 尾行を終えてから次に考えるまで待たされた時間（中央値）: {statistics.median(c[7] for c in chase):.0f} tick"]
        if known:
            out.append(f"- キルの待ち時間中（attack_ready が 0）だった判断の割合: "
                       f"{100 * sum(1 for c in known if c[8]) / len(known):.0f}%"
                       "（近づけていても、この間はキルできない）")
        out.append("")
        if show_steps:
            out += ["| インポスター | tick | 相手 | 判断のとき | 行動の終わり | 次に考えるとき | 一番近づいた | 待ち | キルの待ち時間中 |",
                    "|---|---|---|---|---|---|---|---|---|"]
            for c in chase[:show_steps]:
                f = lambda v: "-" if v is None else f"{v:.1f}"  # noqa: E731
                ct = "-" if c[8] is None else ("はい" if c[8] else "いいえ")
                out.append(f"| {c[0]} | {c[1]} | {c[2]} | {f(c[3])} | {f(c[4])} | {f(c[5])} | {f(c[6])} | {c[7]} | {ct} |")
            out.append("")
    else:
        out += ["## インポスターの尾行", "", "KILL モードで相手のいる判断が見つからない", ""]

    if show_steps:
        out += [f"## 区間ごと（最初の {show_steps} 個）", "",
                "| 始まり | 名前 | 役職 | 区間の長さ | 行動の長さ | 待ち | 待ちのうちタスク中 |", "|---|---|---|---|---|---|---|"]
        for t0, n, ln, busy, idle, mission in sorted(rows)[:show_steps]:
            out.append(f"| {t0} | {n} | {roles.get(n, '?')} | {ln} | {busy} | {idle} | {mission} |")
        out.append("")
    return "\n".join(out)


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="探索の1ステップの長さと、待たされていた時間を調べる")
    ap.add_argument("history_dir", help="<ログ>/history")
    ap.add_argument("--steps", type=int, default=0, help="ステップごと・尾行ごとの表を、この数だけ出す")
    a = ap.parse_args(argv)
    print(analyze(Path(a.history_dir), a.steps))


if __name__ == "__main__":
    main()
