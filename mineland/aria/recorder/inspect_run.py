"""試合の記録から、キル・死体・会議の周りの元の値を抜き出して表示する（調査用）。

    python -m mineland.aria.recorder.inspect_run <run_dir>/history

表示するもの:
  1. ゴーストになった瞬間（＝キルされた瞬間）の前後で、インポスターの
     attack_ready・モード・kill モジュールの狙い・被害者との距離
  2. 「死体」を見つけたとき、その armor_stand の座標と、近くにいたゴースト（記録されていれば）
  3. 観測に入っていたイベントのうち、通報・会議・投票・死亡に関係しそうな文
  4. サーバーの出力のうち、通報・投票・勝利・死亡に関係しそうな行
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

from .rooms import distance

KEYWORDS = re.compile(r"report|meeting|vote|eject|was an? |skip|dead|win|kill|body", re.I)


def load(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main(root: str, window: int = 100) -> None:
    root_p = Path(root)
    sysd = root_p / "system"
    meta = json.loads((sysd / "meta.json").read_text(encoding="utf-8"))
    roles: Dict[str, str] = meta["roles"]
    imposters = [n for n, r in roles.items() if r == "imposter"]
    tracks = {n: load(sysd / n / "track.jsonl") for n in roles}
    truth = load(sysd / "truth.jsonl")

    print("=" * 70)
    print("1. キルされた瞬間（ゴーストになった最初の観測）の前後")
    print("=" * 70)
    for victim, tr in tracks.items():
        dead = next((r for r in tr if r.get("ghost")), None)
        if not dead:
            continue
        t0 = dead["tick"]
        vpos = next((r["pos"] for r in reversed(tr) if r["tick"] < t0 and r.get("pos")), dead.get("pos"))
        print(f"\n■ {victim}（{roles[victim]}）が tick {t0} にゴーストになった。直前の位置 {vpos}")
        for k in truth:
            d = k["data"]
            if d.get("victim") != victim:
                continue
            if k["kind"] in ("kill", "kill_unresolved") and abs(k["tick"] - t0) <= 5:
                killer = k["observer"] if k["kind"] == "kill" else "決められなかった"
                print(f"  記録係の判定: 犯人 {killer}  決め手 {d.get('evidence')}  距離 {d.get('dist')}  "
                      f"候補 {d.get('candidates', '')}")
            elif k["kind"] == "kill_shared" and abs(k["tick"] - t0) <= 5:
                print(f"  {k['observer']} の記録: 2人で襲った（とどめ不明）")
            elif k["kind"] == "kill_resolved":
                print(f"  tick {k['tick']} にキルの待ち時間から確定: 犯人 {d.get('killer')}（{d.get('evidence')}）")
            elif k["kind"] == "kill_cooldown_unresolved":
                print(f"  tick {k['tick']} にキルの待ち時間からも決められなかった（{d.get('hits')}）")
        for imp in imposters:
            print(f"  ── {imp}")
            for r in tracks[imp]:
                if abs(r["tick"] - t0) > window:
                    continue
                d = round(distance(r["pos"], vpos), 1) if r.get("pos") and vpos else None
                sees = "見えている" if victim in r.get("visible", []) else (
                    "観測にはいる" if victim in r.get("players", {}) else "-")
                print(f"     tick {r['tick']:>6}  attack_ready={r.get('attack_ready')!s:5} "
                      f"raw={r.get('raw', {})}  mode={r.get('mode')}  kill_target={r.get('kill_target')}  "
                      f"被害者まで {d}  被害者が{sees}  死体{len(r.get('corpses') or [])}")

    print()
    print("=" * 70)
    print("2. 「死体」を見つけた記録と、その時のゴーストの位置")
    print("=" * 70)
    ghosts_at = {}
    for n, tr in tracks.items():
        for r in tr:
            if r.get("ghost") and r.get("pos"):
                ghosts_at.setdefault(r["tick"], []).append((n, r["pos"]))
    for rec in truth:
        if rec["kind"] != "corpse":
            continue
        cp = rec["data"].get("pos")
        near = []
        for t in range(rec["tick"] - 20, rec["tick"] + 21):
            for n, gp in ghosts_at.get(t, []):
                if cp:
                    near.append((t, n, round(distance(cp, gp), 1)))
        print(f"\n■ tick {rec['tick']} {rec['observer']}：{rec['text']}  座標 {cp}")
        if near:
            best = sorted(near, key=lambda x: x[2])[:3]
            for t, n, d in best:
                print(f"    tick {t} にゴーストの {n} がこの座標から {d} ブロック")
        else:
            print("    前後 20 tick にゴーストの記録はない")

    print()
    print("=" * 70)
    print("3. 観測に入っていたイベント（通報・会議・投票・死亡に関係しそうなもの）")
    print("=" * 70)
    seen = set()
    for n in roles:
        for rec in load(sysd / n / "events.jsonl"):
            ev = rec.get("event") or {}
            msg = ev.get("message", "") if isinstance(ev, dict) else str(ev)
            key = (rec["tick"], msg)
            if msg and KEYWORDS.search(msg) and key not in seen:
                seen.add(key)
                print(f"  tick {rec['tick']:>6} [{n}] type={ev.get('type') if isinstance(ev, dict) else '?'}  {msg}")

    print()
    print("=" * 70)
    print("4. サーバーの出力（通報・投票・勝利・死亡に関係しそうな行）")
    print("=" * 70)
    for rec in load(sysd / "server_log.jsonl"):
        if KEYWORDS.search(rec["line"]):
            print(f"  tick {rec['tick']:>6}  {rec['line']}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1])
