#!/usr/bin/env bash
# コンテナの中の試合の結果（/root/MineLand/batch/）を VM に逃がす（Linux の VM 用。手順は docs/run_game.md ⑥）。
#   bash scripts/pull_results.sh                          # mineamongus2 の結果を ~/games/backup/mineamongus2/ に
#   bash scripts/pull_results.sh mineamongus2 mineamongus3
#   BACKUP_DIR=/mnt/data/backup bash scripts/pull_results.sh   # 置き場所を変える
#
# - 終わった試合（results.jsonl に行がある game_<番号>）だけを、まだ取っていなければ取る（回している途中の試合は取らない）。
#   取った試合には .pulled の印を付け、次からは取らない
# - batch.log・results.*・summary.md・command.json・evolve*・tips/ は小さいので毎回取り直す
# - game_<番号>.failed-<時刻>（途中で止まった試合の残り）は取らない
# - 何度実行してもよい。cron で 30 分ごとに回しておく（docs/run_game.md ⑥）
# - API キー（scripts/.env）は batch/ の外にあるので、運ばれない
set -uo pipefail

DEST="${BACKUP_DIR:-$HOME/games/backup}"
REMOTE="${REMOTE_ROOT:-/root/MineLand}/batch"
SMALL=(batch.log results.csv results.jsonl summary.md command.json evolve.json evolve_log.jsonl)

CONTAINERS=("$@")
[ ${#CONTAINERS[@]} -eq 0 ] && CONTAINERS=(mineamongus2)

stamp() { date '+%m-%d %H:%M:%S'; }

for c in "${CONTAINERS[@]}"; do
  batches=$(docker exec "$c" bash -c "ls -1 '$REMOTE' 2>/dev/null || true") || { echo "[$(stamp)] [$c] コンテナに入れない（止まっている？）"; continue; }
  new=0
  for b in $batches; do
    src="$REMOTE/$b"
    out="$DEST/$c/$b"
    docker exec "$c" test -d "$src" || continue
    mkdir -p "$out"
    for f in "${SMALL[@]}"; do
      if docker exec "$c" test -f "$src/$f"; then docker cp "$c:$src/$f" "$out/$f" >/dev/null; fi
    done
    if docker exec "$c" test -d "$src/tips"; then
      rm -rf "$out/tips" && docker cp "$c:$src/tips" "$out/tips" >/dev/null
    fi
    [ -f "$out/results.jsonl" ] || continue
    for g in $(docker exec "$c" bash -c "cd '$src' && ls -1d game_[0-9]* 2>/dev/null | grep -v '\.failed-'"); do
      [ -f "$out/$g/.pulled" ] && continue
      grep -q "\"game\": \"$g\"" "$out/results.jsonl" || continue   # まだ終わっていない
      rm -rf "$out/$g"
      if docker cp "$c:$src/$g" "$out/$g" >/dev/null; then
        touch "$out/$g/.pulled"
        new=$((new + 1))
      else
        echo "[$(stamp)] [$c] $b/$g を取れなかった"
        rm -rf "$out/$g"
      fi
    done
  done
  echo "[$(stamp)] [$c] 新しく取った試合 $new（$DEST/$c）"
done
