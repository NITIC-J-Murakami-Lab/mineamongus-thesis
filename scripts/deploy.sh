#!/usr/bin/env bash
# 変えたファイルをコンテナに入れる（Linux の VM 用。手順は docs/run_game.md ①。Windows では付録 B の PowerShell を使う）。
#   bash scripts/deploy.sh                       # mineamongus2 に入れる
#   bash scripts/deploy.sh mineamongus2 mineamongus3   # 並べて回すコンテナ全部に入れる
set -euo pipefail
cd "$(dirname "$0")/.."

FILES=(
  mineland/aria/human_view.py mineland/aria/report_fix.py mineland/aria/crew_watch.py
  mineland/aria/js_watch.py mineland/aria/mission_progress.py mineland/aria/conditions.py
  mineland/aria/crew_tasks.py mineland/aria/roles.py mineland/aria/map_hint.py
  mineland/aria/room_memory.py mineland/aria/kill_memory.py mineland/aria/flee_fix.py mineland/aria/kill_witness.py mineland/aria/async_steps.py mineland/aria/fake_task.py mineland/aria/brain_meeting.py
  mineland/aria/meeting_log.py mineland/aria/datapack_fixes.py mineland/aria/surveillance_fix.py
  mineland/aria/kill_site.py mineland/aria/patrol.py mineland/aria/hunt.py mineland/aria/batch.py mineland/aria/shutdown.py
  mineland/aria/evolve.py mineland/aria/cost.py mineland/aria/human_play.py brain/core.py brain/meeting_server.py
  mineland/aria/recorder/store.py mineland/aria/recorder/imposter_stats.py mineland/aria/recorder/README.md
  mineland/aria/recorder/recorder.py mineland/aria/recorder/env_wrapper.py mineland/aria/recorder/__init__.py
  mineland/aria/trust.py mineland/aria/trust_store.py mineland/aria/emergency_call.py brain/try_meeting2.py
  mineland/sim/mineflayer/observation_utils.js
  scripts/amongus_2_imposter_6_crewmates_Aria.py scripts/run_batch.py
  brain/prompt_render.py brain/tests/prompts_golden.json brain/replay_meeting.py brain/lies.py brain/llm_labels.py brain/emergency.py brain/qa_floor.py
)
# 会議のプロンプト（brain/prompts/ の .poml など）は、git にあるものを全部入れる
# 試し版（brain/prompts_try/）も同じ
while IFS= read -r f; do FILES+=("$f"); done < <(git ls-files brain/prompts brain/prompts_try)
# tips（brain/tips/*.json）。コンテナの中のものと違うときは、上書きする前に <名前>.bak-<日時> に残す
TIPS=()
while IFS= read -r f; do TIPS+=("$f"); FILES+=("$f"); done < <(git ls-files 'brain/tips/*.json')
# 入れる先のフォルダ（コンテナの中に先に作っておく）
DIRS=()
while IFS= read -r d; do DIRS+=("/root/MineLand/$d"); done < <(printf '%s\n' "${FILES[@]}" | xargs -n1 dirname | sort -u)

CONTAINERS=("$@")
[ ${#CONTAINERS[@]} -eq 0 ] && CONTAINERS=(mineamongus2)

for c in "${CONTAINERS[@]}"; do
  docker exec "$c" mkdir -p "${DIRS[@]}"
  for f in "${TIPS[@]}"; do
    here=$(sha1sum "$f" | cut -d' ' -f1)
    there=$(docker exec "$c" sha1sum "/root/MineLand/$f" 2>/dev/null | cut -d' ' -f1 || true)
    if [ -n "$there" ] && [ "$here" != "$there" ]; then
      bak="$f.bak-$(date +%Y%m%d-%H%M%S)"
      docker exec "$c" cp "/root/MineLand/$f" "/root/MineLand/$bak"
      echo "[$c] 前の tips を残した: $bak"
    fi
  done
  for f in "${FILES[@]}"; do
    docker cp "$f" "$c:/root/MineLand/$f"
  done
  bad=0
  for f in "${FILES[@]}"; do
    here=$(sha1sum "$f" | cut -d' ' -f1)
    there=$(docker exec "$c" sha1sum "/root/MineLand/$f" | cut -d' ' -f1)
    if [ "$here" != "$there" ]; then echo "[$c] 違う: $f"; bad=1; fi
  done
  if [ $bad -eq 0 ]; then echo "[$c] ${#FILES[@]} 個入った（$(git rev-parse --short HEAD)）"; else exit 1; fi
done
echo "brain/ を入れ替えたので、会議サーバーを立て直す（ターミナル 1 で Ctrl+C して、もう一度起動する）"
