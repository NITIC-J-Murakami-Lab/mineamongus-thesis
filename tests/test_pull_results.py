"""scripts/pull_results.sh のテスト。docker の代わりに、コンテナの中の /root/MineLand を手元のフォルダに見立てた偽物を使う"""

import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "pull_results.sh"
FAKE_DOCKER = """#!/usr/bin/env bash
[ "$2" = down ] && exit 1
case "$1" in
  exec) shift 2; exec "$@" ;;
  cp) src="${2#*:}"; cp -r "$src" "$3" ;;
esac
"""


def setup(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(FAKE_DOCKER)
    (bin_ / "docker").chmod(0o755)
    remote = tmp_path / "remote"
    b = remote / "batch" / "parity_A"
    for g in ("game_001", "game_002", "game_001.failed-20261217-000000"):
        (b / g / "history" / "system").mkdir(parents=True)
        (b / g / "main.log").write_text(g)
    (b / "results.jsonl").write_text(json.dumps({"game": "game_001", "status": "ok"}, ensure_ascii=False) + "\n")
    (b / "batch.log").write_text("log1")
    (b / "tips").mkdir()
    (b / "tips" / "crewmate.json").write_text("{}")
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", BACKUP_DIR=str(tmp_path / "backup"),
               REMOTE_ROOT=str(remote))
    return b, env


def run(env, *containers):
    return subprocess.run(["bash", str(SCRIPT), *containers], env=env, capture_output=True, text=True, timeout=60)


def test_pulls_only_finished_games(tmp_path):
    b, env = setup(tmp_path)
    r = run(env)
    out = tmp_path / "backup" / "mineamongus2" / "parity_A"
    assert "新しく取った試合 1" in r.stdout, r.stdout + r.stderr
    assert (out / "game_001" / "main.log").read_text() == "game_001" and (out / "game_001" / ".pulled").exists()
    assert not (out / "game_002").exists()                       # results.jsonl にまだない＝回している途中
    assert not list(out.glob("*.failed-*"))
    assert (out / "batch.log").read_text() == "log1" and (out / "tips" / "crewmate.json").exists()

    # 2 回目：取った試合は取り直さず、終わった試合と小さいファイルだけ取る
    (out / "game_001" / "main.log").write_text("手元のまま")
    with open(b / "results.jsonl", "a") as f:
        f.write(json.dumps({"game": "game_002", "status": "ok"}) + "\n")
    (b / "batch.log").write_text("log2")
    r = run(env)
    assert "新しく取った試合 1" in r.stdout
    assert (out / "game_001" / "main.log").read_text() == "手元のまま"
    assert (out / "game_002" / ".pulled").exists() and (out / "batch.log").read_text() == "log2"
    assert not (out / "tips" / "tips").exists()                  # tips を入れ子にしない


def test_unreachable_container_is_reported(tmp_path):
    _, env = setup(tmp_path)
    r = run(env, "down", "mineamongus2")
    assert "[down] コンテナに入れない" in r.stdout and "[mineamongus2] 新しく取った試合 1" in r.stdout


def test_container_without_batch_folder(tmp_path):
    _, env = setup(tmp_path)
    env["REMOTE_ROOT"] = str(tmp_path / "nothing")
    r = run(env)
    assert "新しく取った試合 0" in r.stdout and "入れない" not in r.stdout
