# 試合を回す手順（Proxmox の VM）

試合は Proxmox の VM（Ubuntu 24.04、ユーザー `nayuta`）の中の Docker コンテナ `mineamongus2` で回す。
VM には SSH で入り、tmux の中で作業する（SSH が切れても試合は止まらない）。

| どこ | 何がある |
|---|---|
| VM の `~/mineamongus-thesis` | このリポジトリ（deploy key で clone 済み）。`git pull` で最新にし、`scripts/deploy.sh` でコンテナに入れる |
| コンテナ `mineamongus2` の `/root/MineLand` | 試合を動かす MineLand。会議サーバー（`brain/`）・試合のスクリプト・`batch/`（結果）・`logs/` もここ |
| コンテナの `/root/MineLand/scripts/.env` | API キー。**イメージにも入っているので、イメージや tar を GitHub やクラウドに上げない** |

ふだんの流れは ①〜④（1 試合だけ試す）か、①〜③ と ⑥（続けて回す）。

## ① 最新にする（コードが変わったとき）

VM で、リポジトリのフォルダから実行する。

```bash
cd ~/mineamongus-thesis && git pull && bash scripts/deploy.sh
```

最後に `[mineamongus2] 103 個入った（<コミット>）` と出れば OK（`brain/prompts/`・`brain/prompts_try/` のファイルが増えると数も増える）。1 つでも中身が違えば `違う: <ファイル>` と出て止まる。

- `brain/core.py` と `brain/meeting_server.py` も入れ替わるので、会議サーバー（③）を立てているときは、Ctrl+C して立て直す。
- 試合やバッチを回している最中には入れない（回している試合のファイルが途中で変わる）。終わってから入れる。
- コンテナを並べているときは `bash scripts/deploy.sh mineamongus2 mineamongus3` のように全部の名前を書く。
- 新しいファイルを足したときは、`scripts/deploy.sh` の `FILES` に足す。

## ② tmux を開く

```bash
tmux new -s mine
```

2 つのウィンドウを使う。ウィンドウ 1 に会議サーバー（③）、ウィンドウ 2 に試合（④・⑥）。

| 操作 | キー |
|---|---|
| ウィンドウを作る | `Ctrl+b` → `c` |
| ウィンドウを切り替える | `Ctrl+b` → `0` / `1`（番号）、`Ctrl+b` → `n`（次） |
| 抜ける（中の作業は続く） | `Ctrl+b` → `d` |
| 戻る（SSH を入り直したあとも） | `tmux attach -t mine` |
| 上にさかのぼってログを読む | `Ctrl+b` → `[`（矢印・PageUp で動かし、`q` で戻る） |

どちらのウィンドウでも、まずコンテナに入る。

```bash
docker exec -it mineamongus2 bash
```

## ③ 会議サーバーを立てる（ウィンドウ 1）

コンテナの中で deepagents の環境に切り替える。

```bash
conda activate deepagents
```

初めてのときだけ、会議のプロンプトを展開する POML を入れる（Node.js ごと入るので 300MB ほど）。

```bash
pip install poml
```

会議サーバーを起動する。API キーはサーバーが `.env` から自分で読むので、ここで渡さない。

```bash
cd /root/MineLand/brain && python meeting_server.py --port 8765 --env-file ../scripts/.env
```

`../scripts/.env を読みました（API キー: OPENAI_API_KEY …）` と出て、待ち受けになれば OK。
このウィンドウはそのまま置いておく（試合の会議の発言・投票、tips の書き直しの様子がここに出る）。

## ④ 1 試合だけ回す（ウィンドウ 2・確認用）

コンテナの中（いつもの環境のまま。deepagents にはしない）で始める。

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

- 起動時に `[Roles]`・`[Watch]`・`[Progress]`・`[MapHint]`・`[RoomMemory]`・`[JSTimeout]` の行が出ていれば、最新の版で動いている。
  `[Roles]` に「警告」が出たら、データパックの役職の行が想定と違うので、試合を止めて知らせる。
- 終わると最後に `Finished (closed). Logs: …` と出る。片付け（MineLand を閉じる処理）が 60 秒で終わらなかったときは
  `Finished (timeout)` になるが、結果はもう書いてあるので問題ない。
- その少し前に `[Cost] 探索 $… ＋ 会議サーバー $… ＝ $…` と、1 試合の費用が出る（`history/system/cost.json` にも残る）。
- ログは `/root/MineLand/logs/<日付>/<時刻>/<…>/` にできる（取り方は ⑤）。

### 実験の条件（`--condition`）

| `--condition` | 中身 | 実験での役割 |
|---|---|---|
| `official` | 公式のまま | 比較の基準 |
| `fixed` | ① 不具合の修正だけ | 不具合が試合をどう歪めていたか |
| `parity` | ① + ② 人間と同じ条件（既定） | 本筋 |
| `full` | ① + ② + ③ 戦略の追加 | おまけ・人間との対戦用 |

- 起動時に `[Condition]` で、どの変更が入っているか（入 / －）が一覧で出る。`history/system/condition.json` にも残る。
- parity では、キルを 1 つの JS で行う（`--kill-style hunt`。12/21 から。公式の VLM のキルは `--realtime` だと振り向いている間に相手を見失う）。公式のキルに戻すときは `--kill-style vlm`。
- `--human-view` や `--kill-style` などをコマンドではっきり付けると、条件より優先される（`[Condition]` の行に「条件と違う値にした」と出る）。条件どおりに回すときは付けない。
- `--condition` とは別に、公式の `--preset`（Aria のエージェントの設定。既定 `steve`）がある。こちらは触らない。
- observation_utils.js の直し（見え方の判定）も条件で切り替わる。向き・死体の高さ・raycast の例外は ①、近くの死体は向きを問わないのは ②。`official` では公式のまま。起動時の `[Sight]` の行で確かめられる。

### 役職とタイミング（どの条件でも同じ）

- 既定で、試合ごとに 8 人から 2 人をくじでインポスターにする。名前・色・スロットは変えない。起動時の `[Roles]` に配役と seed が出る。
- `--role-seed 123` で同じ配役を再現できる。`--fixed-roles` で論文どおり（James と Olivia がインポスター）。
- 本番の値：タスク `--mission-ticks 1200`（60 秒。公式は 1800）、キルの CT `--kill-cooldown 1800`（90 秒。公式は 3600）。
  データパック・インポスターの personal message・タスクの指示・Recorder の 4 か所に、game_timing がまとめて合わせる。
- `--max-ticks 40000`（約 33 分）を超えたら打ち切る。打ち切りが多いようなら、試合が長すぎるので設定を見直す。
- 通報などを急いで確かめるだけのテストなら、`600` / `600` の短い値でもよい（インポスターが強くなりすぎるので、結果には使わない）。

## ⑤ ログを取って送る

コンテナ → VM → 手元の PC の順に運ぶ。ログには API キーは入っていない（`.env` は運ばない）。

**VM で**（コンテナの外。tmux の新しいウィンドウか、別の SSH で）。初回だけ zip を入れる。

```bash
sudo apt install -y zip
```

1 試合だけ回したとき（④）は、一番新しい試合のフォルダを取る。

```bash
mkdir -p ~/games && d=$(docker exec mineamongus2 bash -c 'ls -td /root/MineLand/logs/*/*/*/ | head -1') && docker cp "mineamongus2:${d}." ~/games/last_game && cd ~/games && rm -f last_game.zip && zip -qr last_game.zip last_game && rm -rf last_game && ls -lh last_game.zip
```

バッチ（⑥）なら、バッチのフォルダごと取る（例：`vm_test`）。

```bash
mkdir -p ~/games && docker cp mineamongus2:/root/MineLand/batch/vm_test ~/games/vm_test && cd ~/games && zip -qr vm_test.zip vm_test && ls -lh vm_test.zip
```

**手元の PC で**（PowerShell）。`<VM の IP>` は VM に SSH するときと同じもの。

```powershell
scp nayuta@<VM の IP>:~/games/vm_test.zip .
```

zip には `main.log` と `history` フォルダ（バッチなら `game_<番号>/` ごと、`batch.log`・`results.csv`・`summary.md` も）が入っていればよい。

## ⑥ 続けて回す（本番・ウィンドウ 2）

`scripts/run_batch.py` が試合を続けて回す。1 試合ずつ、配役とタスクの seed を `seed-base + 番号` にする。
条件をまたいで同じ `--seed-base` と番号を使うと、同じ配役・同じタスクで条件だけが違う試合になる（対応のある比較）。

会議サーバー（③）を立ててから、ウィンドウ 2 のコンテナの中で実行する。`--` の後ろは ④ のオプションから `--condition` を除いたもの。
tmux の中なので `nohup` や `&` は付けずにそのまま回す（Ctrl+C で止められるように）。

```bash
cd /root/MineLand && python scripts/run_batch.py --name parity_A --condition parity --games 50 --seed-base 1000 --max-cost 35 -- \
  --no-parallel --verbose --model gpt-6-luna \
  --state-mode privileged --module-policy vlm --vlm-kill-fallback -1 \
  --memory-mode semantic --memory-belief-update llm --reflection-mode meeting \
  --planning-mode reactive --planning-policy llm --prompt-style minimal \
  --skill-memory --skill-memory-sources self,observed \
  --imposter-memory-mode semantic --imposter-memory-belief-update llm --imposter-reflection-mode meeting \
  --imposter-planning-mode reactive --imposter-planning-policy llm --imposter-prompt-style minimal \
  --imposter-skill-memory --imposter-skill-memory-sources self,observed \
  --meeting brain --floor free --realtime \
  --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000
```

- 画面には 1 試合ごとの結果だけが出る。試合の中身は `batch/<名前>/game_<番号>/runner_stdout.log` と `main.log`。
- 試合は `batch/<名前>/game_001/` などに残る（`main.log`・`history` もこの中）。結果は `results.csv`・`results.jsonl`・`summary.md`、進み具合は `batch.log`。
- 本番の数：parity 100、official 50、fixed 50。official と fixed は parity と同じ番号（1〜50）を使う。
- 1 試合が `--timeout-min`（既定 50 分）を超えたら止めて次へ進む。続けて `--max-fail`（既定 3）回失敗したら、バッチごと止まる。
- 結果を書いたあと 2 分（`--grace-sec`）たっても試合のプロセスが残っていたら、止めて次へ進む。
- 費用：1 試合ごとに `batch.log` に「その試合の費用（このバッチの合計）」が出る（探索側 ＋ 会議サーバー ＋ tips の書き直し）。
  `--max-cost`（ドル）に達したら、次の試合を始めずに止まる。上限はバッチのフォルダごと（コンテナを並べたら、それぞれに付ける）。
  目安：1 試合 $0.4〜0.6 なので、50 試合なら `--max-cost 35` くらい。上げて同じコマンドを打てば続きから回る。

### 使えない試合（集計から除く。本番の前に決めた基準）

- 結果のない試合・切断。
- `--meeting brain` なのに会議サーバーにつながらなかった試合と、会議の発言・投票が **1 回でも** Aria に戻った試合
  （parity などの条件に、公式の会議が混ざるため）。Bid floor・Free floor から決まった順番に戻っただけなら、発言は
  会議サーバーが作るので除かない。
- 除いた試合は、`batch.log` に「※ 集計から除く：…」と出て、表の下に「除いた試合：…」として並ぶ。
  除いた分は、同じ番号でやり直すか、番号を足して補う。
- 基準を緩めて比べたいときは `--max-aria 2`（発言＋票が 2 回までは除かない）のように付ける（論文には既定の結果を使う）。

### 止める・続きから回す

- 今の試合が終わったら止める：コンテナの中で `touch /root/MineLand/batch/parity_A/STOP`。
  消してから同じコマンドを打てば続きから回る（終わった試合は飛ばす）。
- すぐ止める：ウィンドウ 2 で Ctrl+C。今の試合も一緒に止まり、次に同じコマンドを打つとその試合からやり直す。
- VM やコンテナが再起動したとき：コンテナは自動で立ち上がる（`--restart unless-stopped`）が、会議サーバーとバッチは
  立ち上がらない。② ③ をやり直し、同じ run_batch のコマンドを打てば続きから回る。

### 結果を VM に逃がす（cron で自動）

結果はコンテナの中にしかないので、コンテナが壊れると消える。VM の cron で 30 分ごとに `~/games/backup/` に写しておく。
終わった試合だけを、まだ取っていなければ取る（1 試合 20 MB ほど。200 試合で 4 GB くらい）。

まず手で 1 回動かして確かめる（VM で、コンテナの外）。

```bash
bash ~/mineamongus-thesis/scripts/pull_results.sh mineamongus2
```

`新しく取った試合 <数>（/home/nayuta/games/backup/mineamongus2）` と出れば OK。cron に登録する。

```bash
crontab -e
```

開いたファイルの最後に 1 行足して保存する（コンテナを並べたら、名前を全部書く）。

```
*/30 * * * * bash $HOME/mineamongus-thesis/scripts/pull_results.sh mineamongus2 >> $HOME/games/backup.log 2>&1
```

- 動いているかは `tail ~/games/backup.log` で見る。
- `docker` が `sudo` なしで使えるユーザーで登録する（`sudo` が要るなら `sudo usermod -aG docker nayuta` のあと入り直す）。
- ⑤ でバッチを送るときは、`~/games/backup/mineamongus2/<名前>` を zip にしてもよい。

### 様子を見る（VM で、コンテナの外）

```bash
docker exec mineamongus2 tail -n 20 /root/MineLand/batch/parity_A/batch.log
```

```bash
docker stats --no-stream
```

バッチを止めたあとに試合のプロセスが残っていないか（何も出なければ OK。残っていたら `docker exec mineamongus2 kill <PID>`）：

```bash
docker exec mineamongus2 bash -c 'ps aux | grep -E "amongus_2|node|java" | grep -v grep'
```

### まとめ直す

いくつかのフォルダをまとめて、条件ごとの表にする（コンテナの中で）。

```bash
cd /root/MineLand && python -m mineland.aria.batch batch/parity_A batch/official_A --csv all.csv
```

条件ごとに、インポスターの勝率（95% の幅つき）・追放の正しさ・誤追放（追放した人のうちクルーだった割合）・クルーの投票の正しさ・
スキップ・勝ち方・費用などが出る。
tips の版を固定した試合（⑧）は、条件と版の組ごとに分かれる。

**条件どうしを比べる（本番の比較）**：同じ seed（同じ配役・タスク）の試合を組にして比べる。名前は表の「条件」の欄のとおり。

```bash
cd /root/MineLand && python -m mineland.aria.batch batch/parity_A batch/official_A --compare parity official
```

- インポスターの勝率の差（点）と、その 95% 区間（組ごとのブートストラップ）、McNemar の正確検定の p 値が出る。
  検定に効くのは「片方だけインポスターが勝った組」の数（表に出る）。
- クルーの票のうちインポスターに入った割合の差と、その 95% 区間も出る。
- 誤追放（追放した人のうちクルーだった割合）の差と、その 95% 区間も出る（どちらかの追放が 0 回なら出ない）。
- どちらかが使えない組と、相手のいない試合は除く（何組除いたかが出る）。

## ⑦ コンテナを並べて回す

1 つのコンテナで同時に 2 試合は回せない（試合ごとにデータパックを書き換えるため）。並べるときはコンテナを増やす。
VM の CPU・メモリに余裕があるか（⑥ の `docker stats`）を見てから決める。

同じイメージから 2 つ目を作る（ポートだけずらす）。

```bash
docker run -dit --name mineamongus3 --restart unless-stopped -p 25566:25565 mineamongus:snap
```

両方に最新のファイルを入れる。

```bash
cd ~/mineamongus-thesis && bash scripts/deploy.sh mineamongus2 mineamongus3
```

- 会議サーバーはコンテナごとに立てる（試合は自分のコンテナの中の `127.0.0.1:8765` に聞きに行く）。
  tmux のウィンドウを 2 つ足し、`docker exec -it mineamongus3 bash` で入って ③ と ⑥ を同じように行う。
- 番号の範囲を分ける。どちらも同じ `--name` と `--seed-base` にする。
  例：mineamongus2 は `--start 1 --games 50`、mineamongus3 は `--start 51 --games 50`。
- 結果は別々のコンテナにできるので、⑤ で両方の `batch/<名前>` を取り、`python -m mineland.aria.batch` に両方を渡してまとめる。

## ⑧ tips を書き直しながら回す（別の実験：自己強化）

試合を重ねるごとに、会議のプロンプトに入れる tips（6項目の心得）を LLM のコーチが書き直していく。
本筋（⑥）とは別の実験。おすすめの設定は、クルーだけを鍛え、インポスターは固定（tips なし）、5 試合ごとに書き直す。

会議サーバー（③）が新しい版（`/coach` がある版）で立っていること。① のあとに立て直していなければ、立て直す。
ウィンドウ 2 のコンテナの中で実行する。

```bash
cd /root/MineLand && python scripts/run_batch.py --name evo_crew --condition parity --games 40 --seed-base 5000 --max-cost 30 \
  --evolve-role crewmate --evolve-every 5 -- \
  --no-parallel --verbose --model gpt-6-luna ...（⑥ と同じ） --meeting brain --floor free --realtime \
  --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000
```

- 流れ：5 試合を版 0 で回す → その 5 試合の記録（結果・正解の役職とキル・会議の発言と投票・投票の結果）を会議サーバーの
  `/coach` に渡す → コーチが 6 項目を書き直して版 1 にする → 次の 5 試合は版 1 … をくり返す。
  書き直した 6 項目と理由は、ウィンドウ 1（会議サーバー）と `batch.log` に出る。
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
  ...（⑥ と同じ） --brain-crew-style tips --brain-tips-dir /root/MineLand/batch/evo_crew/tips --brain-tips-version 0
```

```bash
cd /root/MineLand && python scripts/run_batch.py --name eval_v8 --condition parity --games 30 --seed-base 9000 -- \
  ...（⑥ と同じ） --brain-crew-style tips --brain-tips-dir /root/MineLand/batch/evo_crew/tips --brain-tips-version 8
```

```bash
cd /root/MineLand && python -m mineland.aria.batch batch/eval_v0 batch/eval_v8 --compare "parity・tips 版 0" "parity・tips 版 8"
```

評価は版が決まっているので、コンテナを分けて並べてよい（⑦。`--start` で番号を分ける）。
別のコンテナで評価するときは、`batch/evo_crew/tips` をそのコンテナにもコピーしておく
（VM で `docker cp mineamongus2:/root/MineLand/batch/evo_crew/tips /tmp/tips && docker exec mineamongus3 mkdir -p /root/MineLand/batch/evo_crew && docker cp /tmp/tips mineamongus3:/root/MineLand/batch/evo_crew/tips`）。

## ⑨ 人間がまざって遊ぶ（実験には使わない）

8 人のうち 1 つの枠（既定 Steve。色・スロット・立ち位置・投票の番号はそのまま）を、あなたの Minecraft のアカウント名に
差し替えて、ほかの 7 人だけボットにする。人間がまざった試合は、集計（⑥）から自動で除く。

**用意**：Minecraft Java 版のランチャーで、バージョン **1.19** の起動構成を作っておく。サーバーは online-mode=false。

1. 会議サーバー（③）を立てる。
2. ウィンドウ 2 のコンテナの中で試合を始める（`<アカウント名>` は自分の Minecraft の名前。リポジトリには残らない）。

   ```bash
   cd /root/MineLand && python scripts/amongus_2_imposter_6_crewmates_Aria.py --no-parallel --verbose --model gpt-6-luna \
     ...（④ と同じ） --condition parity --meeting brain --floor free --realtime \
     --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000 \
     --human-name <アカウント名> --human-role crewmate
   ```

3. `[Human] Minecraft Java 版 1.19 で <VM の IP>:25565 に … で入ってください` と、役職・タスクが出て止まる。
   Minecraft で「マルチプレイ → `<VM の IP>:25565`」に入り、入ったらウィンドウ 2 で Enter を押す。試合が始まる。
4. 始まると、ゲームの中にも役職・相方・タスクの番号と部屋が（自分だけに）出る。
   `[Human] 人間の画面：…左手の地図（印 5 個）・いまいる部屋・ミッションの通知 21 行を人間以外へ・Tab の一覧 20 行を隠した`
   と出ていれば、下の画面になる（「警告」が出たら、その行を見る）。

**画面**（人間にだけ。ボットが受け取るものは変えない）

- 右のサイドバー：自分のタスク（`□12番:部屋`）。終わると `✔` に変わる。右の数字はタスクの番号。
  インポスターは「偽装用タスク」と相方の名前。データパックが出す全員の状態（atk_ready・doing_mission など）は見えない。
- 上のバー：クルーだけ、自分のタスクの進み具合（`タスク 2/5`）。インポスターは出ない。
- 左手の地図：船の全体（1 枚）。自分のタスク（インポスターは偽タスク）の場所に赤い ×、自分は矢印。持った瞬間に
  ゲームが周りを描く。F で持ち替えても、次の tick で地図は左手に、投票のアイテムはホットバーに戻る。
  × は終わっても消えない（終わったかはサイドバーの ✔ で見る）。ほかのプレイヤーは地図に出ない。
- ホットバーの上：いまいる部屋（`いま：Cafeteria`。部屋の境界はボットと同じ判定）。
- Tab の一覧にミッションの完了は出ない。「誰がミッションを終えた・やめた」のチャットも人間には届かない。
- ほかのプレイヤーの名前タグは出ない（壁の向こうの居場所が分からない）。

| オプション | 中身 |
|---|---|
| `--human-name` | Minecraft のアカウント名（英数字と `_` の 3〜16 文字。ボットの名前とは別にする） |
| `--human-slot` | 使う枠（既定 `Steve`）。`James`・`Olivia` なども選べる |
| `--human-role` | `random`（くじのまま。既定）・`crewmate`・`imposter`。くじと違えば、反対の役職の誰かと入れ替える |
| `--human-wait-sec` | Enter を待たずに、この秒数だけ待ってから始める |

**遊び方**

- タスク：その場所のボタンを押し、終わるまでその場で動かずに待つ（ボットと同じ）。
- インポスター：近くのクルーを左クリックで攻撃してキル（ボットと同じ。CT あり）。偽タスクの場所も出るので、やるふりに使う。
- 会議：チャット（T キー）で話す。ボットにも会議サーバーにも届き、ボットは人間の発言にも答える。
  会議サーバーは人間の代わりには話さない・投票しない。
- 投票：ホットバーのアイテム（番号 1〜8 が各プレイヤー、スキップは別のスロット）を選んで右クリック。
- `--realtime` を付けると、ボットが考えている間も止まらずに進む（付けないとボットの番を待つので遅く感じる）。

**しくみと注意**

- データパックの関数のうち、枠の名前を書いてあるもの（start・assign・meeting_vote_setup など）を、試合の前に
  あなたの名前へ書き換える。上の画面のための書き換え（say を tellraw に・Tab の一覧の表示欄を移す・tick に
  `function mypack:human_hud` を足す・human_setup・human_hud・human_room の関数を作る・ワールドの
  `data/map_31000.dat` に空の地図を置く）も同じとき。変えたファイルは
  `<名前>.human_bak` に控え、次の試合の始めに必ず元に戻す（`[Human] 前の試合の人間の名前…を…戻した` と出る）。
- チームを 2 つ作る（人間：金色、ボット：色なし・名前タグなし）。中継に使っている dark_purple・dark_aqua・dark_green の
  色は使わない。ワールドは試合ごとに作り直されるので、チームやバーは次の試合に残らない。
- Recorder は人間の目からは記録できないので、人間の `history.log` は空のまま。人間のキルは犯人が「不明」になることがある。
- ログ（チャット・記録）にはアカウント名が残る。人に渡すときは気をつける。

## ⑩ 会議だけをもう一度回す（Meeting replay）

実戦の試合のログから「会議 N が始まった瞬間」を作り直し、会議だけを回す（`brain/replay_meeting.py`）。
プロンプトを直したとき、試合を丸ごと回さずに、同じ場面で会議がどう変わるかを比べるためのもの。
会議サーバーを別に立てる必要はない（デモの中で同じ仕組みを動かす）。API キーは `scripts/.env` から読む。

コンテナの中で、deepagents の環境に切り替えてから。

```bash
cd /root/MineLand/brain && python replay_meeting.py ../batch/parity_v2/game_003 --meeting 1
```

- `<試合>` は `history/` のある試合のフォルダ（`batch/<名前>/game_<番号>/` や `logs/` の下の試合のフォルダ）。読むだけで書き換えない。
- `--repeat 5`：同じ会議を 5 回回す（LLM のばらつきを見る）。
- `--all-meetings`：その試合のすべての会議を、1 つずつ別々に回す。
- `--prompts <フォルダ>`：プロンプトのフォルダ（`brain/prompts/` の写しを直したもの）を差し替える。
  いくつか並べると（今の文面は `now`）、同じ会議を版ごとに交互に回して比べる（下の「プロンプトの版を比べる」）。
- `--fake --free-time 5`：偽物のモデルで、API なしに流れだけ確かめる。
- `--max-writers N`：同時に発言を作れる人数（省略すると会議サーバーの既定の 2。`0` で上限なし＝12/20 までの動き）。
  試合のスクリプトでは `--meeting-writers`（既定 2）。上限がないと、作った発言の 6 割ほどが古くなって捨てられ、会議の API の費用の 4 割ほどがそこで消えていた。
- モデルは試合の `main.log` に残っているもの（`--model` で変えられる）。議論は本番と同じ 120 秒（`--free-time`）。

結果は `brain/runs/replay/<試合>_m<会議>_<時刻>/` にできる。`summary.md` に、実際の会議（Actual）とリプレイ（Replay 1, 2, …）の数字
（Speeches・Vote spread・Top vote share・Crew hits・Ejected など。用語は `docs/glossary.md`）と、両方の発言・投票が並ぶ。
回ごとの記録は `rep<番号>/`（`transcript.md`・`replay.json`、会議サーバーが書いた `agents/`・`system/`）。

### プロンプトの版を比べる

試し版は `brain/prompts_try/`（中身と変えたところは `brain/prompts_try/README.md`）。
今の文面（`now`）と試し版を同じ会議で 5 回ずつ回す。

```bash
cd /root/MineLand/brain && python replay_meeting.py ../batch/parity_v2/game_003 --meeting 2 --repeat 5 --prompts now prompts_try/v3 prompts_try/v4
```

「当事者」の文面（v7 系）を、クルーとインポスターのどちらに入れた効果かを分けて見るとき（4 通り。中身は `brain/prompts_try/README.md`）：

```bash
cd /root/MineLand/brain && python replay_meeting.py ../replay_games/g14 --meeting 2 --repeat 5 --floor qa --crew-style tips --tips-version 0 --prompts prompts_try/v6 prompts_try/v7_crew prompts_try/v7_imp prompts_try/v7
```

インポスターに「正直に話せ」と命じていた文をなくした v8 を、v7 と比べるとき（`<試合>` は試合のフォルダ。インポスターには tips を渡さない。死体の通報で始まった会議を選ぶ）：

```bash
cd /root/MineLand/brain && python replay_meeting.py <試合> --meeting 3 --repeat 5 --floor qa --crew-style tips --tips-version 0 --prompts prompts_try/v7 prompts_try/v8
```

v8 にタスクの説明を足した v9 を、v8 と比べるとき（「何のタスク？」と聞いた会議を選ぶ。12/25 昼の試合なら会議 1）：

```bash
cd /root/MineLand/brain && python replay_meeting.py <試合> --meeting 1 --repeat 5 --floor qa --crew-style tips --tips-version 0 --prompts prompts_try/v8 prompts_try/v9
```

試合で v9 を使うときは、会議サーバーを `BRAIN_PROMPTS_DIR=prompts_try/v9 python meeting_server.py …` で立て、試合のコマンドから `--brain-imposter-style tips` を外す。

議論が 120 秒なので、1 回あたり 3〜4 分。3 つの版を 5 回ずつで 1 時間くらい。
結果のフォルダの一番上の `compare.md` に、版ごとの数字が並ぶ
（Imposter ejected・Crew ejected・No ejection の回数、Top vote share、Crew hit rate、Accusations、Silent crew など。
用語は `docs/glossary.md`）。
版ごとのフォルダ（`now/`・`v1/`・`v2/`）の `summary.md` に、それぞれの発言と投票が並ぶ。
発言は言葉で拾う粗い数え方で 3 つに分けて数える（どれも他の人の名前が入っている発言だけ。表の下に説明が出る）。
発言の中身も読んで確かめる。
- Accusation（疑い）：「怪しい」「不自然」「食い違う」「合わない」など（「矛盾しない」のような打ち消しは除く）か、Vote declaration
- Inquiry（説明要求）：「説明してください」「確認できますか」「教えてください」など
- Vote declaration（投票の宣言）：「X に投票する」「投票先は X」「投票意向は X」。宣言の相手がインポスターだったか（hit）と、
  議論で最初に宣言したのが誰で hit だったか（First declaration）も数える

数え方を直したときは、会議を回し直さずに、前の結果を数え直せる（API は使わない）。試合のフォルダは回したときと同じものを渡す。

```bash
cd /root/MineLand/brain && python replay_meeting.py ../batch/parity_v2/game_003 --recount runs/replay/<試合>_m2_<時刻>
```

**クルーにだけ戦略のヒントを渡す（12/22 から）**：`--crew-style tips --tips-version 0` で、クルーの文面に tips（`brain/tips/crewmate.json` の版。版 0 は手書きの初期の 6 項目）が入る。
インポスターは、何も付けなければヒントなし（minimal）。試合の `--brain-crew-style tips --brain-tips-version 0` と同じ文面になる。比べるときは版を固定する。

**インポスターにも渡す（12/25 から）**：`--imposter-style tips` を足すと、インポスターの文面に嘘のつき方の tips（`brain/tips/imposter.json`）が入る。
版は `--imposter-tips-version`（省略すると `--tips-version` と同じ番号、どちらもなければ最新）。クルーと別に選べる。クルーだけ・インポスターだけ・両方・なし、のどれもできる。
使った版は、開始時の表示、`summary.md` のプロンプトの行、`replay.json` の `options` に残る。
版 0 は手書きの初期の 6 項目。版 1〜10 は、以前の会議のデモでコーチが書き直したもの。

**緊急会議（12/23 から）**：死体の通報ではなくボタンで開かれた会議では、会議サーバーが次のことをする（`brain/emergency.py`。試合でもデモでも同じ。通報の会議は変わらない）。

- 誰が開いた緊急会議か、前の会議のあとに新しく死亡が分かった人がいるかを、全員（インポスターも）に知らせる。
- 開いた人が最初に話し、開いた理由を言う。それまでほかの人は待つ（30 秒待っても話せなければ、全員が話せる）。開くと決めたときの考えは本人にだけ渡す。
- クルーには、開いた人に理由を必ず聞くように言う。新しい死亡者がいなければ、はっきりした目撃がないかぎり skip に投票するようにも言う。

開いた人と理由は、記録係の `system/<名前>/modules.jsonl`（emergency の call）から読む。人間が開いたときは記録がないので「誰が開いたかは分からない」になる。
行動履歴（`history.log`）にも残る（12/25 から）：本人は「自分が緊急会議を開いた。開くと決めたときの考え：…」、ほかの人は「Olivia が緊急会議を開いた」。
12/25 より前の試合では、会議サーバーへの最初の連絡が会議の始まりから 10 秒より遅れると（ほとんどの会議）、この処理が動いていなかった。緊急会議を分析に使うときは分ける。
会議サーバーのウィンドウに `[会議1] 緊急会議（開いた人：…。理由：…）` と出る。デモで `--no-emergency` を付けると、この処理なしで回せる（前後を比べる用）。
文面はコードにあるので、プロンプトの版の印（ハッシュ）は変わらない。

**緊急会議を開く判断（12/23 から。試合だけ）**：クルーが緊急会議を開くかを、画面だけでなく、自分の信頼度と理由・前の会議の発言と結果・自分の最近の記録も見て決める（`mineland/aria/emergency_call.py`）。

- 開いてよい理由に「前の会議で解決しなかったキルについて、新しいことに気づいた」を足した。前と同じ話だけなら開かない。
- 見回して何か目に留まったときのほか、探索中に誰かへの信頼度が 20 以上下がって 40 以下になったときも、次の見回しの終わりに考える。
- 1 人 1 試合 1 回まで。インポスターは、公式の作りでは緊急会議を開く判断をしないので変わらない。

条件の ② に入るので、`--condition parity`・`full` で入り、`official`・`fixed` では入らない。外すときは `--official-emergency`（12/23 より前の parity と同じ）。
起動時に `[Emergency] …` の行が出る。開きに行くと `[Emergency] Olivia が緊急会議を開きに行く（きっかけ：…）` と出て、`modules.jsonl` の emergency の行には `trigger`（scan / trust）が残る。

**キルの目撃（12/25 から。試合だけ）**：キルの直前に、犯人と被害者の**両方が見えていた**（24 ブロック以内）生きているクルーに、誰が殺したかを知らせる（`mineland/aria/kill_witness.py`）。

- クルーの `history.log` に `キルの目撃：Jason が Martin をキルするところを見た（自分から約 6 ブロック先）` と残る。近くにいても見えていなければ残らない。
- 今の行動を止めて、すぐ通報するかを 1 回聞く（通報しろとは書かない）。断ったら、死体から離れるか 600 tick たつまで公式の聞き直しをしない。そのあとも計画などの状況に `[KILLS YOU SAW]` として見せる。
- 犯人には、キルの前後 5 秒に**自分から見えていた**クルーだけを「見られたかもしれない」と記録する（後から見えた人は `キルの直後` の行）。`[YOUR KILLS]` にも出る。隠れて見ていた人は知らせない。
- 本当に誰が見ていたかは `truth.jsonl` の `kill_sight`（`seen_by`＝見たクルー、`killer_noticed`＝犯人から見えていたクルー）。外したときも残る。
- インポスターの相方が見ていても何も起きない。会議の始まりに重なったキルは、見た時点がはっきりしないので対象にしない。

条件の ② に入る（`parity`・`full`）。外すときは `--no-kill-witness`。起動時に `[KillWitness] …`、見たときに `[KillWitness] James: Jason が Martin をキルするのを見た → 通報する | 理由` と出る。
集計（`batch.py`）の列は `kills_eyewitnessed`・`eyewitness_reports`。クルーもインポスターも知ることが変わるので、これより前の試合とは混ぜない。

**死体が誰のキルのものか（12/25 夕方から）**：12/25 昼の試合で、インポスターが相方のキルの死体を自分のものと取り違えた（またはその逆）ので、記録係が死体の位置から見分ける（`RecordingEnv.body_owner`）。

- 公式は「キルの行動の途中で死体が近い＝自分がキルした」とみなして逃げる。相方のキルと分かっていれば、逃げずに通報するかを考える（`flee_fix.py`。①。外すのは `--official-flee`）。
- 自分がキルした死体のそばに後から戻ったときは、「死体を見つけた」ではなく `自分のキルの死体` の行で残す。相方のキルの死体には「自分がキルした死体ではない」と添える（いつも入る）。
- 探索中は `[BODIES IN YOUR VIEW]` に、見えている死体が自分のキルのものかを出す（`kill_memory.py`。②。外すのは `--no-kill-memory`）。
- 犯人の決まらないキルの死体は、どちらとも書かず、公式の動きのまま。

**質疑型の会議（`--floor qa`。12/25 から）**：証言 → 質疑 → 総括 → 投票の順に進む（`brain/qa_floor.py`）。

1. 証言：生存者が同時に書き、できてから 1 人ずつ流す（通報者が最初）。緊急会議は、開いた人が先に理由を話す。
2. 質疑（最大 3 サイクル）：サイクルの初めに全員の話したい度を聞き、5 以上の人から高い順に、生存者の半数まで話す。質問された人はすぐ答える。
   質疑で話せるのは 1 人 2 回まで（回答とパスは数えない）。同じ相手・同じ種類の質問は、2 人目から順番を後ろに下げる。
   パスした番は次の人へ譲る。2 人続けてパスしたら次のサイクルへ。5 以上の人がいなければ質疑を終える。
3. 総括：1 人ずつ、まとめと投票するつもりの相手を話す（投票で変えてもよい）。

試合では、いつものコマンドの `--floor free` を `--floor qa` に変える（会議サーバーは立て直しておく）。変えられる設定：`--qa-cycles`（3）、
`--qa-speakers`（0 = 半数）、`--qa-max-per-player`（2）、`--qa-threshold`（5）。人間が参加する試合では使えない。
デモでは `replay_meeting.py` に `--floor qa` を付ける（省略すると自由発言）。
AI に渡す文は `brain/prompts/qa/` の `.poml` にある（直し方は `brain/prompts/README.md` の「質疑型の文」）。
記録は `system/brain/qa.jsonl`（質問と回答の組、パスと理由、話したい度、宣言した投票先と実際の票）。デモの `summary.md` には集計も出る。

**会議の費用の節約（12/23 から。試合もデモも）**：会議の形と文面の版（ハッシュ）は変えずに、呼び出しを減らす。

- 行動履歴・今の信頼度・前の会議の記録・マップを、発言や投票のターンの初めに渡す（`embed_records`）。前は、読むためだけに LLM を 1 回呼んでいた。2 回目からは変わったものだけを渡す。ツールで読むこともできる。
- 話したい度を聞くときは、考える量を減らす（`bid_effort="low"`。OpenAI の考えるモデルで、試合が effort を決めていないときだけ）。

使いみち（speak・vote・bid・trust）ごとのトークンは `system/brain/usage_kinds.json` に残り、デモでは会議が終わるたびに画面にも出る。デモで `--no-saving` を付けると、この節約なしで回せる（前後を比べる用）。

**接続が切れたとき（12/22 から）**：投票の半分より多くがエラーになった回は、API につながらず会議が成り立たなかったとみなす（`replay.json` に `broken: true`）。summary.md・compare.md・lies.py では数えない。そういう回が 2 回続くと止まり、続きを回すコマンドを出す。つながるのを確かめてから、そのコマンドを打つ。結果のある回はそのまま使い、ない回と接続エラーの回だけ回し直す（ほかの引数は前と同じにする）。

```bash
cd /root/MineLand/brain && python replay_meeting.py ../replay_games/g14 --meeting 2 --repeat 5 --prompts now prompts_try/v4 prompts_try/v5 --resume runs/replay_v5/replay_games_g14_m2_<時刻>
```

VM に取り出すとき（コンテナの外で）。

```bash
mkdir -p ~/replay && docker cp mineamongus2:/root/MineLand/brain/runs/replay/. ~/replay/
```

割り切り：デモの会議の結果は、そのあとの試合には反映しない。会議 2 以降を回すとき、前の会議は実際に起きたものを使う。
探索中の動きは実戦のログのまま。

## ⑪ 嘘の判定（試作）

会議の発言を主張に分け、本人が知っていたこと（`system/<名前>/history.jsonl`）と事実（truth・track）で判定する（`brain/lies.py`）。
考え方は `docs/research_direction.md`。LLM は発言を決まった形の主張に書き換えるだけで、嘘かどうかは規則で決める。
API キーは `scripts/.env` から読む。モデルは既定で gpt-6-luna（`--model` で変えられる）。

コンテナの中で、deepagents の環境に切り替えてから。

```bash
cd /root/MineLand/brain && python lies.py runs/replay --out runs/lies_replay --dry-run
```

```bash
cd /root/MineLand/brain && python lies.py runs/replay --out runs/lies_replay
```

- 渡すのは試合のフォルダ（全会議）か、replay の結果のフォルダ（下の `rep*/replay.json` を全部探す）。いくつ並べてもよい。
- replay の元の試合は `replay.json` に書いてある場所（`../replay_games/g14` など）で探す。見つからなければ `--games <置き場所>` で指定する。
- `--dry-run`：発言の数と、LLM で切り出す必要のある数だけ数える（API を使わない）。
- 切り出した主張は `<out>/claims_cache.jsonl` に控えるので、規則を直して回し直しても API は使わない。
- 切り出しでは、同じ会議でそれより前の発言も LLM に見せる（他人の話の言い直しを引用として分けるため、「そこ」が指す場所を知るため）。
- 切り出しのプロンプトを変えたときは `lies.py` の `PROMPT_VERSION` を上げる。控えの鍵が変わり、全部切り出し直しになる（今は `claims-v2`）。
- 誰の死体か言っていない「死体を見つけた」は、その会議の被害者のこととして判定する。
- 料金の目安：1 発言 1 回の呼び出しで、gpt-6-luna なら 1,000 発言で $0.5〜1 くらい。

**LLM の印（12/22 から）**：`--llm-labels` を付けると、発言の種類（報告・疑い・質問・弁明・裏づけ・宣言・その他）と、
キルした人の隠し方の段（触れない・止めた・言い切った・偽った）・質問への対応を LLM で付ける（`brain/llm_labels.py`）。
主張が本当かどうかは規則のまま。判定役の既定は切り出しと同じ gpt-6-luna（`--judge-provider`・`--judge-model`・`--judge-effort` で変えられる）。

```bash
cd /root/MineLand/brain && python lies.py runs/replay_v5b --out runs/lies_v5b --llm-labels --dry-run
```

```bash
cd /root/MineLand/brain && python lies.py runs/replay_v5b --out runs/lies_v5b --llm-labels
```

- 別の会社のモデルで確かめるとき：Gemini なら `--judge-provider gemini`（`GEMINI_API_KEY` が要る）、OpenRouter なら `--judge-provider openai --judge-base-url https://openrouter.ai/api/v1 --judge-model <モデル名>`（`OPENROUTER_API_KEY` が要る）。控えを分けるため `--out` も別にする。
- 結果：`acts.jsonl`（発言ごとの種類。言葉の一覧での分け方 `rule` も並べる）、`stories.jsonl` の `llm`（段・質問への対応・根拠）と `rule_level`、`report.md` の ⑤。
  控えは `acts_cache.jsonl`・`story_cache.jsonl`、トークンは `usage_judge.json`。
- 料金の目安：発言 1 つに 1 回と、キルした人の話 1 件に 1 回。gpt-6-luna で replay 15 回分（発言 250・話 15 件）なら $0.1〜0.2 くらい。
- 人の印で確かめる（API なし）：`python llm_labels.py sheet runs/lies_v5b` で印を付ける表（`label_acts.csv`・`label_stories.csv`）ができる。
  Excel で印を付けて同じ所に置き、`python llm_labels.py agree runs/lies_v5b` で一致（κ）を `agreement.md` に書く。
  表は会議の発言そのものなので、GitHub には上げない。

結果（`--out`）：

| ファイル | 中身 |
|---|---|
| `report.md` | ① 主張の判定（役職ごと）・② インポスターの話の筋（キルの隠し方・避けられたミス・ミスのない嘘の割合）・③ 状況（キルごと）・④ 結果（AUC・信頼度の変化・票） |
| `claims.jsonl` | 主張ごとの判定と根拠（記録のどの行と照らしたか）。手で確かめるときはこれを見る |
| `stories.jsonl` | 会議ごと・インポスターごとの話の筋 |
| `claims_cache.jsonl` | LLM が切り出した主張の控え |

VM に取り出すとき（コンテナの外で）。

```bash
mkdir -p ~/lies && docker cp mineamongus2:/root/MineLand/brain/runs/lies_replay/. ~/lies/
```

## 付録 A：VM を一から作り直すとき（済んでいる作業の記録）

1. Proxmox で Ubuntu 24.04 の VM を作り、Docker を入れる（途中で `dpkg was interrupted` と出たら
   `sudo dpkg --configure -a` → `sudo apt -f install` のあと、入れ直す）。
2. イメージを運ぶ。**tar にして置いたり、どこかに上げたりしない**（イメージに API キーが入っている）。
   元の PC から SSH で流し込む（元の PC の PowerShell で）。

   ```powershell
   docker save mineamongus:snap | ssh nayuta@<VM の IP> docker load
   ```

3. VM でコンテナを作る（VM の中で打つ。Windows で打つと名前がぶつかる）。

   ```bash
   docker run -dit --name mineamongus2 --restart unless-stopped -p 25565:25565 mineamongus:snap
   ```

4. リポジトリを clone する。GitHub のリポジトリの Settings → Deploy keys に VM の公開鍵（`~/.ssh/github_mineamongus.pub`）を
   登録し、`~/.ssh/config` に次を書いておく（`chmod 600 ~/.ssh/config ~/.ssh/github_mineamongus`）。

   ```
   Host github.com
     HostName github.com
     User git
     IdentityFile ~/.ssh/github_mineamongus
     IdentitiesOnly yes
   ```

   ```bash
   cd ~ && git clone git@github.com:naYuta2/mineamongus-thesis.git && cd mineamongus-thesis && git checkout claude/gracious-edison-xauiq1
   ```

5. ① の `git pull && bash scripts/deploy.sh` が通れば準備完了。

コンテナの設定を人に見せるときは、環境変数（`Env`。API キーが入る）を除いて出す。

```bash
docker inspect mineamongus2 --format '{{json .Config.Entrypoint}} | {{json .Config.Cmd}} | {{json .HostConfig.PortBindings}}'
```

## 付録 B：Windows の Docker で回すとき（以前の手順）

> **今は使わない。** 下のファイルの一覧は古く、質疑型などに要るファイルが入っていない。自分の PC で回すときは、
> README の「自分の PC で動かす場合」のとおり、WSL2 から `scripts/deploy.sh` を使う。

PowerShell で、リポジトリのフォルダから。最新にする。

```powershell
git pull origin claude/gracious-edison-xauiq1
```

コンテナにファイルを入れる（`scripts/deploy.sh` の `FILES` と同じ一覧）。

```powershell
foreach ($f in @("mineland/aria/human_view.py", "mineland/aria/report_fix.py", "mineland/aria/kill_witness.py", "mineland/aria/async_steps.py", "mineland/aria/crew_watch.py", "mineland/aria/js_watch.py", "mineland/aria/mission_progress.py", "mineland/aria/conditions.py", "mineland/aria/crew_tasks.py", "mineland/aria/roles.py", "mineland/aria/map_hint.py", "mineland/aria/room_memory.py", "mineland/aria/kill_memory.py", "mineland/aria/flee_fix.py", "mineland/aria/fake_task.py", "mineland/aria/brain_meeting.py", "mineland/aria/meeting_log.py", "mineland/aria/datapack_fixes.py", "mineland/aria/surveillance_fix.py", "mineland/aria/kill_site.py", "mineland/aria/patrol.py", "mineland/aria/hunt.py", "mineland/aria/batch.py", "mineland/aria/shutdown.py", "mineland/aria/evolve.py", "mineland/aria/cost.py", "mineland/aria/human_play.py", "brain/core.py", "brain/meeting_server.py", "mineland/aria/recorder/store.py", "mineland/aria/recorder/imposter_stats.py", "mineland/aria/recorder/README.md", "mineland/sim/mineflayer/observation_utils.js", "mineland/aria/recorder/recorder.py", "mineland/aria/recorder/env_wrapper.py", "mineland/aria/recorder/__init__.py", "mineland/aria/trust.py", "mineland/aria/trust_store.py", "brain/try_meeting2.py", "scripts/amongus_2_imposter_6_crewmates_Aria.py", "scripts/run_batch.py", "brain/prompt_render.py", "brain/tests/prompts_golden.json", "brain/replay_meeting.py")) { docker cp $f "mineamongus2:/root/MineLand/$f" }
```

会議のプロンプトのフォルダも入れる。

```powershell
docker cp brain/prompts/. "mineamongus2:/root/MineLand/brain/prompts"
docker cp brain/prompts_try/. "mineamongus2:/root/MineLand/brain/prompts_try"
```

入ったかを確かめる（`3` と出れば OK）。

```powershell
docker exec mineamongus2 bash -c 'grep -c -e js_watch.install -e crew_watch.install -e mission_progress.install /root/MineLand/scripts/amongus_2_imposter_6_crewmates_Aria.py'
```

③ ④ ⑥ は PowerShell を 2 つ開き、それぞれ `docker exec -it mineamongus2 bash` で入って同じように行う
（tmux がないので、バッチを裏で回すなら `nohup … > batch_parity_A.log 2>&1 &` を付ける）。

一番新しい試合のログを取るとき（PowerShell、コンテナの外で 3 行を順に）。

```powershell
Remove-Item -Recurse -Force .\last_game, .\last_game.zip -ErrorAction SilentlyContinue
```

```powershell
$d = (docker exec mineamongus2 bash -c 'ls -td /root/MineLand/logs/*/*/*/ | head -1').Trim(); docker cp "mineamongus2:$($d)." .\last_game
```

```powershell
Compress-Archive -Path .\last_game\* -DestinationPath .\last_game.zip -Force
```

PowerShell からコンテナにコマンドを送るときの注意：

- `docker exec mineamongus2 bash -c '...'` の `...` の中には二重引用符（`"`）を入れない。
- `docker cp` は `foreach ($f in @(...)) { docker cp $f "mineamongus2:/root/MineLand/$f" }` の形で書く。
