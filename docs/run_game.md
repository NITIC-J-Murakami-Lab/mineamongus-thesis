# 試合を回す手順

PowerShell で実行する。2 回目以降は ③〜⑥ だけでよい（コードが変わったときは ①② も）。

## ① 手元のリポジトリを最新にする

リポジトリのフォルダで実行する。

```powershell
git pull origin claude/gracious-edison-xauiq1
```

`git log --oneline -1` で最新のコミットになっているか確かめられる。

## ② Docker にコピーする

これまで変えたファイルを全部入れる。同じものを入れ直しても問題ない。

```powershell
foreach ($f in @("mineland/aria/human_view.py", "mineland/aria/report_fix.py", "mineland/aria/crew_watch.py", "mineland/aria/js_watch.py", "mineland/aria/mission_progress.py", "mineland/aria/conditions.py", "mineland/aria/crew_tasks.py", "mineland/aria/roles.py", "mineland/aria/map_hint.py", "mineland/aria/room_memory.py", "mineland/aria/fake_task.py", "mineland/aria/brain_meeting.py", "mineland/aria/meeting_log.py", "mineland/aria/datapack_fixes.py", "mineland/aria/surveillance_fix.py", "mineland/aria/kill_site.py", "mineland/aria/patrol.py", "mineland/aria/hunt.py", "mineland/aria/batch.py", "mineland/aria/shutdown.py", "mineland/aria/evolve.py", "brain/core.py", "brain/meeting_server.py", "mineland/aria/recorder/store.py", "mineland/aria/recorder/imposter_stats.py", "mineland/aria/recorder/README.md", "mineland/sim/mineflayer/observation_utils.js", "scripts/amongus_2_imposter_6_crewmates_Aria.py", "scripts/run_batch.py")) { docker cp $f "mineamongus2:/root/MineLand/$f" }
```

入ったかを確かめる（`3` と出れば OK）。

```powershell
docker exec mineamongus2 bash -c 'grep -c -e js_watch.install -e crew_watch.install -e mission_progress.install /root/MineLand/scripts/amongus_2_imposter_6_crewmates_Aria.py'
```

新しいファイルを足したときは、この一覧と `scripts/deploy.sh` の一覧にも足す。
`brain/` のファイルも入れ替わるので、会議サーバー（③）を立てているときは立て直す。

Linux（Proxmox の VM など）では、リポジトリのフォルダで `git pull && bash scripts/deploy.sh` だけでよい。
コンテナを並べるときは `bash scripts/deploy.sh mineamongus2 mineamongus3` のように全部の名前を書く。中身が同じかも確かめる。

## ③ 会議サーバーを立てる（ターミナル 1）

コンテナに入る。

```powershell
docker exec -it mineamongus2 bash
```

中で deepagents の環境に切り替える。

```bash
conda activate deepagents
```

会議サーバーを起動する。API キーはサーバーが `.env` から自分で読むので、ここで渡さない。

```bash
cd /root/MineLand/brain && python meeting_server.py --port 8765 --env-file ../scripts/.env
```

## ④ 試合を回す（ターミナル 2）

もう一つ PowerShell を開いて、コンテナに入る。

```powershell
docker exec -it mineamongus2 bash
```

中で試合を始める（いつもの環境のままでよい）。

```bash
cd /root/MineLand && python scripts/amongus_2_imposter_6_crewmates_Aria.py --no-parallel --verbose --model gpt-6-luna \
  --state-mode privileged --module-policy vlm --vlm-kill-fallback -1 \
  --memory-mode semantic --memory-belief-update llm --reflection-mode meeting \
  --planning-mode reactive --planning-policy llm --prompt-style minimal \
  --skill-memory --skill-memory-sources self,observed \
  --imposter-memory-mode semantic --imposter-memory-belief-update llm --imposter-reflection-mode meeting \
  --imposter-planning-mode reactive --imposter-planning-policy llm --imposter-prompt-style minimal \
  --imposter-skill-memory --imposter-skill-memory-sources self,observed \
  --condition parity --meeting brain --floor free --realtime \
  --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000
```

起動時に `[Roles]`・`[Watch]`・`[Progress]`・`[MapHint]`・`[RoomMemory]`・`[JSTimeout]` の行が出ていれば、最新の版で動いている。
`[Roles]` に「警告」が出たら、データパックの役職の行が想定と違うので、試合を止めて知らせる。

### 実験の条件（`--condition`）

| `--condition` | 中身 | 実験での役割 |
|---|---|---|
| `official` | 公式のまま | 比較の基準 |
| `fixed` | ① 不具合の修正だけ | 不具合が試合をどう歪めていたか |
| `parity` | ① + ② 人間と同じ条件（既定） | 本筋 |
| `full` | ① + ② + ③ 戦略の追加 | おまけ・人間との対戦用 |

- 起動時に `[Condition]` で、どの変更が入っているか（入 / －）が一覧で出る。`history/system/condition.json` にも残る。
- `--human-view` や `--kill-style` などをコマンドではっきり付けると、条件より優先される（`[Condition]` の行に「条件と違う値にした」と出る）。条件どおりに回すときは付けない。
- `--condition` とは別に、公式の `--preset`（Aria のエージェントの設定。既定 `steve`）がある。こちらは触らない。
- observation_utils.js の直し（見え方の判定）も条件で切り替わる。向き・死体の高さ・raycast の例外は ①、近くの死体は向きを問わないのは ②。`official` では公式のまま。起動時の `[Sight]` の行で確かめられる。

### 役職（どの条件でも同じ。④）

- 既定で、試合ごとに 8 人から 2 人をくじでインポスターにする。名前・色・スロットは変えない。起動時の `[Roles]` に配役と seed が出る。
- `--role-seed 123` で同じ配役を再現できる。`--fixed-roles` で論文どおり（James と Olivia がインポスター）。

- 本番の値：タスク `--mission-ticks 1200`（60 秒。公式は 1800）、キルの CT `--kill-cooldown 1800`（90 秒。公式は 3600）。
  データパック・インポスターの personal message・タスクの指示・記録係の 4 か所に、game_timing がまとめて合わせる。
- `--max-ticks 40000`（約 33 分）を超えたら打ち切る。打ち切りが多いようなら、試合が長すぎるので設定を見直す。
- 通報などを急いで確かめるだけのテストなら、`600` / `600` の短い値でもよい（インポスターが強くなりすぎるので、結果には使わない）。

## ⑤ 試合が終わったらログを取る（PowerShell、コンテナの外）

ログを受け取りたいフォルダで、3 行を順に実行する。試合が終わってから、次の試合を始める前に取る（一番新しい試合のフォルダを取るため）。

前回の分を消す（初回なら何も起きない）。

```powershell
Remove-Item -Recurse -Force .\last_game, .\last_game.zip -ErrorAction SilentlyContinue
```

一番新しい試合のログフォルダを `last_game` にコピーする。

```powershell
$d = (docker exec mineamongus2 bash -c 'ls -td /root/MineLand/logs/*/*/*/ | head -1').Trim(); docker cp "mineamongus2:$($d)." .\last_game
```

zip にまとめる。

```powershell
Compress-Archive -Path .\last_game\* -DestinationPath .\last_game.zip -Force
```

## ⑥ zip を送る

`main.log` と `history` フォルダが入っていればよい。解凍したときに「パスに `\` が入っている」という警告が出ることがあるが、害はない。

## ⑦ 続けて回す（本番）

`scripts/run_batch.py` が試合を続けて回す。1 試合ずつ、配役とタスクの seed を `seed-base + 番号` にする。
条件をまたいで同じ `--seed-base` と番号を使うと、同じ配役・同じタスクで条件だけが違う試合になる（対応のある比較）。

コンテナの中で、会議サーバーを立ててから実行する。`--` の後ろは ④ のオプションから `--condition` を除いたもの。

```bash
cd /root/MineLand && nohup python scripts/run_batch.py --name parity_A --condition parity --games 50 --seed-base 1000 -- \
  --no-parallel --verbose --model gpt-6-luna ...（④ と同じ） --meeting brain --floor free --realtime \
  --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000 > batch_parity_A.log 2>&1 &
```

- 試合は `batch/<名前>/game_001/` などに残る（`main.log`・`history` もこの中）。結果は `results.csv`・`results.jsonl`・`summary.md`、進み具合は `batch.log`。
- 止めたいとき：`touch batch/parity_A/STOP`（今の試合が終わったら止まる）。消してから同じコマンドを打てば続きから回る。終わった試合は飛ばす。
- すぐ止めたいときは Ctrl+C（裏で回しているなら `kill <run_batch.py の PID>`）。今の試合も一緒に止まり、次に同じコマンドを打つとその試合からやり直す。
- 結果を書いたあと 2 分（`--grace-sec`）たっても試合のプロセスが残っていたら、止めて次へ進む（試合のスクリプト自体も、最後の片付けを 60 秒で打ち切る）。
- 1 つのコンテナで同時に 2 試合は回せない（試合ごとにデータパックを書き換えるため）。並べるときはコンテナを分け、番号の範囲を分ける。
  例：コンテナ A は `--start 1 --games 50`、B は `--start 51 --games 50`（どちらも同じ `--name` と `--seed-base`）。
- 本番の数：parity 100、official 50、fixed 50。official と fixed は parity と同じ番号（1〜50）を使う。
- 1 試合が `--timeout-min`（既定 50 分）を超えたら止めて次へ進む。続けて `--max-fail`（既定 3）回失敗したら、バッチごと止まる。

まとめ直すとき（いくつかのフォルダをまとめて、条件ごとの表にする）：

```bash
cd /root/MineLand && python -m mineland.aria.batch batch/parity_A batch/official_A --csv all.csv
```

条件ごとに、インポスターの勝率（95% の幅つき）・追放の正しさ・クルーの投票の正しさ・スキップ・勝ち方などが出る。

## ⑧ tips を書き直しながら回す（別の実験：自己強化）

試合を重ねるごとに、会議のプロンプトに入れる tips（6項目の心得）を LLM のコーチが書き直していく。
本筋（⑦）とは別の実験。おすすめの設定は、クルーだけを鍛え、インポスターは固定（tips なし）、5 試合ごとに書き直す。

```bash
cd /root/MineLand && nohup python scripts/run_batch.py --name evo_crew --condition parity --games 40 --seed-base 5000 \
  --evolve-role crewmate --evolve-every 5 -- \
  --no-parallel --verbose --model gpt-6-luna ...（④ と同じ） --meeting brain --floor free --realtime \
  --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000 > batch_evo_crew.log 2>&1 &
```

- 流れ：5 試合を版 0 で回す → その 5 試合の記録（結果・正解の役職とキル・会議の発言と投票・投票の結果）を会議サーバーの
  `/coach` に渡す → コーチが 6 項目を書き直して版 1 にする → 次の 5 試合は版 1 … をくり返す。
- 版 0 は `brain/core.py` の初期の6項目。tips は `batch/evo_crew/tips/crewmate.json` に版ごとに残る（変えた理由つき）。
  `brain/tips` の版から始めたいときは、そのファイルを `batch/evo_crew/tips/` に先にコピーしておく。
- クルーの tips（`--brain-crew-style tips` と置き場所）は run_batch.py が付けるので、`--` の後ろに書かない。
  インポスターは `--` の後ろの指定のまま（書かなければ tips なし）。
- コーチのモデルは、直前の試合と同じもの（会議サーバーが覚えている）。1 回 2〜3 万トークンほど。
- 書き直しに失敗したら、同じ版のまま続ける（`batch.log` に出る）。止まっても同じコマンドで続きから回せる。
- 版の順に進むので、コンテナを並べて回すことはできない（評価のほうは並べてよい）。
- 各試合の版は `game_<番号>/tips_used.json` と results の `tips_version`、書き直しの記録は `evolve_log.jsonl`、
  コーチの中身（プロンプトとツールの呼び出し）は `tips/coach/crewmate_v<版>/turn.json`。

版ごとの成績（インポスターの勝率・クルーの票の当たり）と、各版の 6 項目・変えた理由：

```bash
cd /root/MineLand && python -m mineland.aria.evolve batch/evo_crew
```

**評価（版を固定して比べる）**：学習中の成績は版ごとの試合数が少なく、運に左右されるので、最後に版 0 と最後の版を、
同じ seed の別の試合で比べる（学習とは別の `--seed-base`）。`--evolve-role` は付けず、`--` の後ろで版を固定する。

```bash
cd /root/MineLand && python scripts/run_batch.py --name eval_v0 --condition parity --games 30 --seed-base 9000 -- \
  ...（④ と同じ） --brain-crew-style tips --brain-tips-dir /root/MineLand/batch/evo_crew/tips --brain-tips-version 0
cd /root/MineLand && python scripts/run_batch.py --name eval_v8 --condition parity --games 30 --seed-base 9000 -- \
  ...（④ と同じ） --brain-crew-style tips --brain-tips-dir /root/MineLand/batch/evo_crew/tips --brain-tips-version 8
cd /root/MineLand && python -m mineland.aria.batch batch/eval_v0 batch/eval_v8
```

評価は版が決まっているので、コンテナを分けて並べてよい（`--start` で番号を分ける）。

## メモ：PowerShell からコンテナにコマンドを送るとき

- `docker exec mineamongus2 bash -c '...'` の `...` の中には二重引用符（`"`）を入れない。
- `docker cp` は `foreach ($f in @(...)) { docker cp $f "mineamongus2:/root/MineLand/$f" }` の形で書く。
