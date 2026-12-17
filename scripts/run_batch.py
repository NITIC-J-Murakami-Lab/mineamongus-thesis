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
  - 1 試合ごとに費用（探索側 ＋ 会議サーバー ＋ tips の書き直し。history/system/cost.json）を足していき、
    --max-cost（ドル）に達したら止まる。数えるのはこのバッチのフォルダの試合だけ（コンテナを並べたときは、それぞれで数える）

tips を書き直しながら回す（--evolve-role。--meeting brain のときだけ）:
    python scripts/run_batch.py --name evo_crew --condition parity --games 40 --evolve-role crewmate --evolve-every 5 \
        -- <いつもの試合のオプション（--meeting brain を含む）>
  - その役職の会議のプロンプトに tips（6項目）を入れ（--brain-crew-style tips など）、tips は batch/<名前>/tips/ に置く
    （--tips-dir で変えられる。空なら版 0 ＝ brain/core.py の初期の6項目から始める）。もう一方の役職は -- の後ろの指定のまま
  - 試合の番号が --evolve-every の倍数の試合が終わるたびに、その区切り（例：6〜10 番）の試合の記録を会議サーバーの
    /coach に渡し、tips を書き直して次の版にする。次の試合からは新しい版を使う
  - 各試合がどの版で戦ったかは game_<番号>/tips_used.json と results の tips_version に残る。書き直しの記録は evolve_log.jsonl
  - 前の版で止まっても、同じコマンドで続きから回せる（済んだ書き直しはやり直さない）
  - 試合の順に版が進むので、コンテナを分けて並べて回すことはできない
  - 版ごとの成績：python -m mineland.aria.evolve batch/<名前>
  - 書き直した版を固定して比べる（評価）ときは、--evolve-role を付けずに、-- の後ろへ
    --brain-crew-style tips --brain-tips-dir <tips の場所> --brain-tips-version <版> を付ける（tips_version に残る）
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
from mineland.aria import batch, evolve  # noqa: E402

GAME_SCRIPT = ROOT / "scripts" / "amongus_2_imposter_6_crewmates_Aria.py"
RESERVED = ("--condition", "--role-seed", "--task-seed", "--agent-save-root", "--fixed-roles")
EVOLVE_RESERVED = ("--brain-tips-dir", "--brain-tips-version", "--brain-crew-style", "--brain-imposter-style")
STYLE_FLAG = {"crewmate": "--brain-crew-style", "imposter": "--brain-imposter-style"}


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
    ap.add_argument("--max-cost", type=float, default=None,
                    help="このバッチの費用（ドル）の合計がこれに達したら止める（cost.json がない古い試合は 0 として数える）")
    ap.add_argument("--evolve-role", choices=["crewmate", "imposter"], default=None,
                    help="この役職の会議の tips を、試合を重ねながら書き直していく（--meeting brain のとき）")
    ap.add_argument("--evolve-every", type=int, default=5, help="何試合ごとに tips を書き直すか")
    ap.add_argument("--tips-dir", type=str, default=None, help="書き直していく tips の置き場所（既定 batch/<名前>/tips）")
    ap.add_argument("--coach-timeout", type=float, default=900.0, help="tips の書き直し（/coach）を待つ秒数")
    a = ap.parse_args(mine)
    for r in RESERVED:
        if any(x == r or x.startswith(r + "=") for x in rest):
            ap.error(f"{r} は run_batch.py が付けるので、-- の後ろに書かない")
    if a.evolve_role:
        if a.evolve_every < 1:
            ap.error("--evolve-every は 1 以上")
        if brain_url(rest) is None:
            ap.error("--evolve-role は --meeting brain のときだけ使える（-- の後ろに --meeting brain を付ける）")
        bad = [r for r in EVOLVE_RESERVED if r != STYLE_FLAG[_other(a.evolve_role)]
               and any(x == r or x.startswith(r + "=") for x in rest)]
        if bad:
            ap.error(f"{'・'.join(bad)} は --evolve-role のとき run_batch.py が付けるので、-- の後ろに書かない")
    return a, rest


def _other(role):
    return "imposter" if role == "crewmate" else "crewmate"


def _flag_value(rest, flag):
    for k, x in enumerate(rest):
        if x == flag and k + 1 < len(rest):
            return rest[k + 1]
        if x.startswith(flag + "="):
            return x.split("=", 1)[1]
    return None


def game_tips_args(a, tips_dir):
    """--evolve-role のとき、試合のスクリプトに足すオプション"""
    if not a.evolve_role:
        return []
    return [STYLE_FLAG[a.evolve_role], "tips", "--brain-tips-dir", str(tips_dir)]


def tips_version_for(a, rest, tips_dir):
    """この試合の tips の版（書き直していくときは今の版、-- の後ろで版を固定したときはその版。どちらでもなければ None）"""
    if a.evolve_role:
        return evolve.current_version(tips_dir, a.evolve_role)
    v = _flag_value(rest, "--brain-tips-version")
    return int(v) if v is not None else None


def post_json(url, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def batch_prices(out):
    """このバッチの試合の cost.json に残っている値段（モデル → [入力, 出力]、100 万トークンあたり）"""
    prices = {}
    for g in sorted(out.glob("game_*/history/system/cost.json")):
        prices.update((batch._json(g) or {}).get("prices") or {})
    return prices


def usage_cost(usage, prices):
    total = 0.0
    for m, u in (usage or {}).items():
        p = prices.get(m) or next((v for k, v in prices.items() if m.startswith(k) or k.startswith(m)), None)
        if p:
            total += (int(u.get("input") or 0) * p[0] + int(u.get("output") or 0) * p[1]) / 1_000_000
    return total


def spent(out):
    """このバッチの費用の合計（使えなかった試合も含む ＋ tips の書き直し）"""
    games = sum(float(r.get("cost_total") or 0) for r in (batch.game_row(g) for g in batch.find_games([str(out)])))
    failed = sum(float((batch._json(p) or {}).get("total") or 0)
                 for p in out.glob("game_*.failed-*/history/system/cost.json"))
    coach = sum(float(d.get("cost") or 0) for d in batch._jsonl(out / "evolve_log.jsonl"))
    return games + failed + coach


def evolve_done(out, after_game):
    return any(d.get("after_game") == after_game and d.get("ok") for d in batch._jsonl(out / "evolve_log.jsonl"))


def maybe_evolve(a, out, runlog, url, tips_dir, i):
    """game_<i> が区切り（--evolve-every の倍数）なら、その区切りの試合の記録から tips を書き直す"""
    if not a.evolve_role or i % a.evolve_every != 0 or evolve_done(out, i):
        return
    role, ver = a.evolve_role, evolve.current_version(tips_dir, a.evolve_role)
    games = []
    for j in range(i - a.evolve_every + 1, i + 1):
        g = out / f"game_{j:03d}"
        used = batch._json(g / "tips_used.json") or {}
        if not (g / "history" / "system" / "result.json").exists() or used.get("version") != ver:
            continue
        if batch.usable(batch.game_row(g)):
            games.append(g)
    if not games:
        log(f"tips の書き直し：game_{i - a.evolve_every + 1:03d}〜{i:03d} に版 {ver} で終わった試合がないので、書き直さない",
            runlog)
        return
    names = evolve.player_names(games)
    body = dict(role=role, tips_dir=str(tips_dir), digest=evolve.digest(games), n_games=len(games), names=names,
                run_info=dict(batch=a.name, after_game=i, games=[g.name for g in games]))
    log(f"tips の書き直し（{role}・版 {ver}）：{len(games)} 試合（{games[0].name}〜{games[-1].name}）の記録を渡す", runlog)
    t0 = time.time()
    rec = dict(after_game=i, role=role, from_version=ver, games=[g.name for g in games], time=f"{datetime.now():%F %T}")
    try:
        res = post_json(url.rstrip("/") + "/coach", body, a.coach_timeout)
    except Exception as e:  # noqa: BLE001  書き直せなくても試合は続ける（同じ版のまま）
        rec.update(ok=False, error=f"{type(e).__name__}: {str(e)[:200]}")
        log(f"tips の書き直しに失敗した（{rec['error']}）。版 {ver} のまま続ける", runlog)
    else:
        rec.update(ok=bool(res.get("ok")), to_version=res.get("to_version"), changes=res.get("changes"),
                   tips=res.get("tips"), error=res.get("error"), sec=round(time.time() - t0, 1),
                   usage=res.get("usage") or {}, cost=round(usage_cost(res.get("usage"), batch_prices(out)), 6))
        if rec["ok"]:
            log(f"tips を書き直した：版 {ver} → 版 {res.get('to_version')}（{rec['sec']:g} 秒）\n"
                + "\n".join(f"  {k}. {t}" for k, t in enumerate(res.get("tips") or [], 1))
                + f"\n  変えた理由：{res.get('changes')}", runlog)
        else:
            log(f"tips は変わらなかった（{res.get('error')}）。版 {ver} のまま続ける", runlog)
    with open(out / "evolve_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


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


def run_games(a, rest, out, runlog, url, tips_dir=None):
    """試合を順に回す。Ctrl+C（KeyboardInterrupt）は、回している試合を止めてから上に投げる"""
    fails = 0
    for i in range(a.start, a.start + a.games):
        if (out / "STOP").exists():
            log("STOP があるので止める", runlog)
            break
        gdir = out / f"game_{i:03d}"
        if (gdir / "history" / "system" / "result.json").exists():
            log(f"game_{i:03d} は終わっているので飛ばす", runlog)
            maybe_evolve(a, out, runlog, url, tips_dir, i)   # 試合のあと書き直す前に止まっていたら、ここで書き直す
            continue
        if gdir.exists():
            gdir.rename(gdir.with_name(f"{gdir.name}.failed-{datetime.now():%Y%m%d-%H%M%S}"))
        if a.max_cost is not None and spent(out) >= a.max_cost:
            log(f"費用がこのバッチの上限（${a.max_cost:g}）に達したので止める（今 ${spent(out):.2f}）", runlog)
            break
        if url and not brain_ok(url):
            log(f"会議サーバー（{url}）が応えないので止める", runlog)
            break
        seed = a.seed_base + i
        cmd = [sys.executable, str(GAME_SCRIPT), *rest, *game_tips_args(a, tips_dir), "--condition", a.condition,
               "--role-seed", str(seed), "--task-seed", str(seed), "--agent-save-root", str(gdir)]
        gdir.mkdir(parents=True)
        tv = tips_version_for(a, rest, tips_dir)
        if tv is not None:
            used = dict(version=tv, role=a.evolve_role, evolving=bool(a.evolve_role),
                        tips_dir=str(tips_dir) if a.evolve_role else _flag_value(rest, "--brain-tips-dir"))
            if a.evolve_role:
                used["tips"] = (evolve.read_tips(tips_dir, a.evolve_role) or {}).get("tips")
            (gdir / "tips_used.json").write_text(json.dumps(used, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"game_{i:03d} を始める（seed {seed}" + (f"・tips 版 {tv}" if tv is not None else "") + "）", runlog)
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
        cost = f"${row['cost_total']:.3f}" if row.get("cost_total") is not None else "費用不明"
        log(f"game_{i:03d}：{row['result'] or '結果なし'}（{row['status']}）キル {row['kills']}・追放 {row['ejections']}"
            f"（うちインポスター {row['imposters_ejected']}）・{row['runner_min']} 分・{cost}（このバッチ ${spent(out):.2f}）"
            + (f"\n  ※ 集計から除く：{row['excluded']}" if row.get("excluded") else ""), runlog)
        fails = 0 if row["status"] in ("ok", "timeout") else fails + 1
        if fails >= a.max_fail:
            log(f"{fails} 試合続けてうまくいかなかったので止める（game_{i:03d}/runner_stdout.log を見る）", runlog)
            break
        maybe_evolve(a, out, runlog, url, tips_dir, i)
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
    tips_dir = None
    if a.evolve_role:
        tips_dir = Path(a.tips_dir).resolve() if a.tips_dir else out / "tips"
        tips_dir.mkdir(parents=True, exist_ok=True)
        (out / "evolve.json").write_text(json.dumps({"role": a.evolve_role, "every": a.evolve_every,
                                                     "tips_dir": str(tips_dir)}, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
        log(f"{a.evolve_role} の tips を {a.evolve_every} 試合ごとに書き直す（今の版 "
            f"{evolve.current_version(tips_dir, a.evolve_role)}、{tips_dir}）", runlog)
    old_term = signal.signal(signal.SIGTERM, _raise_interrupt)   # kill でも Ctrl+C と同じに止める
    try:
        run_games(a, rest, out, runlog, url, tips_dir)
    except KeyboardInterrupt:
        log("Ctrl+C か kill で止めた", runlog)
    finally:
        signal.signal(signal.SIGTERM, old_term)
    rows = [batch.game_row(g) for g in batch.find_games([str(out)])]
    summary = batch.summarize(rows)
    if a.evolve_role:
        summary += "\n\n" + evolve.report(out, a.evolve_role)
    (out / "summary.md").write_text(summary + "\n", encoding="utf-8")
    log("おわり\n" + summary, runlog)


if __name__ == "__main__":
    main()
