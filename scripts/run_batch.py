"""試合を続けて回し、1 試合ごとに結果を 1 行ずつ残す。

コンテナの中で、MineLand のフォルダから動かす（裏で回すときは nohup を付ける）:
    cd /root/MineLand && nohup python scripts/run_batch.py --name parity_A --condition parity --games 50 \\
        --seed-base 1000 -- <いつもの試合のオプション> > batch_parity_A.log 2>&1 &

  - i 試合目（1 から）は、役職のくじとタスクの割り当ての seed を seed-base + i にする。条件をまたいで同じ seed-base を使えば、
    同じ配役・同じタスクで条件だけが違う試合になる（対応のある比較）
  - 並べて回すときは、コンテナごとに番号の範囲を分ける（例：コンテナ A は --start 1 --games 50、B は --start 51 --games 50）
  - 試合は batch/<名前>/game_<番号>/ に残す（--agent-save-root）。結果は batch/<名前>/results.csv と results.jsonl
  - 結果の残っている試合は飛ばす（止まっても、同じコマンドで続きから回せる）。途中で止まった試合のフォルダは
    game_<番号>.failed-<時刻> に名前を変えて残し、やり直す
  - batch/<名前>/STOP を置くと、今の試合が終わったところで止まる。Ctrl+C（や kill）はすぐ止まり、今の試合も止める
    （その試合は、次に同じコマンドを打つとやり直す）
  - 結果を書いたあと --grace-sec 秒（既定 120）たっても試合のプロセスが残っていたら、止めて次へ進む
  - 試合が続けて --max-fail 回うまくいかなかったら止まる（API キーが切れたまま空回りしないように）
  - --meeting brain のときは、試合の前に会議サーバー（/health）が応えるかを確かめる
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mineland.aria import batch  # noqa: E402

GAME_SCRIPT = ROOT / "scripts" / "amongus_2_imposter_6_crewmates_Aria.py"
RESERVED = ("--condition", "--role-seed", "--task-seed", "--agent-save-root", "--fixed-roles")


def parse(argv):
    if "--" in argv:
        k = argv.index("--")
        mine, rest = argv[:k], argv[k + 1:]
    else:
        mine, rest = argv, []
    ap = argparse.ArgumentParser(description="試合を続けて回す（-- の後ろは試合のスクリプトにそのまま渡す）")
    ap.add_argument("--name", required=True, help="バッチの名前（batch/<名前>/ に残す）")
    ap.add_argument("--condition", required=True, choices=["official", "fixed", "parity", "full"])
    ap.add_argument("--games", type=int, required=True, help="回す試合の数")
    ap.add_argument("--start", type=int, default=1, help="最初の試合の番号（並べて回すときに範囲を分ける）")
    ap.add_argument("--seed-base", type=int, default=1000, help="i 試合目の seed は seed-base + i")
    ap.add_argument("--out-root", type=str, default="batch")
    ap.add_argument("--timeout-min", type=float, default=50.0, help="1 試合の時間の上限（分）。超えたら止める")
    ap.add_argument("--grace-sec", type=float, default=120.0,
                    help="結果（result.json）が出てから、試合のプロセスが終わるのを待つ秒数。超えたら止める")
    ap.add_argument("--max-fail", type=int, default=3, help="続けてこの回数うまくいかなかったら止める")
    ap.add_argument("--rest-sec", type=float, default=10.0, help="試合と試合の間に待つ秒数")
    a = ap.parse_args(mine)
    for r in RESERVED:
        if any(x == r or x.startswith(r + "=") for x in rest):
            ap.error(f"{r} は run_batch.py が付けるので、-- の後ろに書かない")
    return a, rest


def brain_url(rest):
    if "--meeting" not in rest or rest[rest.index("--meeting") + 1:rest.index("--meeting") + 2] != ["brain"]:
        return None
    if "--brain-url" in rest:
        return rest[rest.index("--brain-url") + 1]
    return "http://127.0.0.1:8765"


def brain_ok(url, tries=6, wait=10.0):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        if i + 1 < tries:
            time.sleep(wait)
    return False


def kill_tree(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=30)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def wait_game(proc, result_path, timeout_sec, grace_sec, poll=2.0):
    """試合が終わるのを待つ。"done"（自分で終わった）・"timeout"（時間の上限）・"linger"（結果を書いたのに
    grace_sec 秒たっても終わらない）のどれかを返す。"done" 以外は止めてから返す"""
    t0 = time.time()
    seen = None
    while True:
        try:
            proc.wait(timeout=poll)
            return "done"
        except subprocess.TimeoutExpired:
            pass
        now = time.time()
        if seen is None and result_path.exists():
            seen = now
        if seen is not None and now - seen >= grace_sec:
            kill_tree(proc)
            return "linger"
        if now - t0 >= timeout_sec:
            kill_tree(proc)
            return "timeout"


def log(msg, path):
    line = f"[Batch {datetime.now():%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_games(a, rest, out, runlog, url):
    """試合を順に回す。Ctrl+C（KeyboardInterrupt）は、回している試合を止めてから上に投げる"""
    fails = 0
    for i in range(a.start, a.start + a.games):
        if (out / "STOP").exists():
            log("STOP があるので止める", runlog)
            break
        gdir = out / f"game_{i:03d}"
        if (gdir / "history" / "system" / "result.json").exists():
            log(f"game_{i:03d} は終わっているので飛ばす", runlog)
            continue
        if gdir.exists():
            gdir.rename(gdir.with_name(f"{gdir.name}.failed-{datetime.now():%Y%m%d-%H%M%S}"))
        if url and not brain_ok(url):
            log(f"会議サーバー（{url}）が応えないので止める", runlog)
            break
        seed = a.seed_base + i
        cmd = [sys.executable, str(GAME_SCRIPT), *rest, "--condition", a.condition,
               "--role-seed", str(seed), "--task-seed", str(seed), "--agent-save-root", str(gdir)]
        gdir.mkdir(parents=True)
        log(f"game_{i:03d} を始める（seed {seed}）", runlog)
        t0 = time.time()
        with open(gdir / "runner_stdout.log", "w", encoding="utf-8") as so:
            proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=so, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                why = wait_game(proc, gdir / "history" / "system" / "result.json", a.timeout_min * 60, a.grace_sec)
            except KeyboardInterrupt:
                kill_tree(proc)
                log(f"game_{i:03d}：Ctrl+C か kill で止められたので、試合も止めた（同じコマンドで、この試合からやり直せる）",
                    runlog)
                raise
            if why == "timeout":
                log(f"game_{i:03d}：{a.timeout_min:g} 分を超えたので止めた", runlog)
            elif why == "linger":
                log(f"game_{i:03d}：結果が出てから {a.grace_sec:g} 秒たっても終わらないので止めた", runlog)
        row = batch.game_row(gdir)
        row["batch"], row["seed"], row["runner_min"] = a.name, seed, round((time.time() - t0) / 60, 1)
        with open(out / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows = [batch.game_row(g) for g in batch.find_games([str(out)])]
        batch.write_csv(rows, out / "results.csv")
        log(f"game_{i:03d}：{row['result'] or '結果なし'}（{row['status']}）キル {row['kills']}・追放 {row['ejections']}"
            f"（うちインポスター {row['imposters_ejected']}）・{row['runner_min']} 分", runlog)
        fails = 0 if row["status"] in ("ok", "timeout") else fails + 1
        if fails >= a.max_fail:
            log(f"{fails} 試合続けてうまくいかなかったので止める（game_{i:03d}/runner_stdout.log を見る）", runlog)
            break
        time.sleep(a.rest_sec)


def main(argv=None):
    a, rest = parse(sys.argv[1:] if argv is None else argv)
    out = (ROOT / a.out_root / a.name).resolve()
    out.mkdir(parents=True, exist_ok=True)
    runlog = out / "batch.log"
    url = brain_url(rest)
    (out / "command.json").write_text(json.dumps({"argv": sys.argv, "condition": a.condition,
                                                   "seed_base": a.seed_base, "game_args": rest},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"{a.name}：{a.condition} を {a.games} 試合（{a.start}〜{a.start + a.games - 1} 番、seed {a.seed_base}+番号）", runlog)
    old_term = signal.signal(signal.SIGTERM, _raise_interrupt)   # kill でも Ctrl+C と同じに止める
    try:
        run_games(a, rest, out, runlog, url)
    except KeyboardInterrupt:
        log("Ctrl+C か kill で止めた", runlog)
    finally:
        signal.signal(signal.SIGTERM, old_term)
    rows = [batch.game_row(g) for g in batch.find_games([str(out)])]
    summary = batch.summarize(rows)
    (out / "summary.md").write_text(summary + "\n", encoding="utf-8")
    log("おわり\n" + summary, runlog)


if __name__ == "__main__":
    main()
