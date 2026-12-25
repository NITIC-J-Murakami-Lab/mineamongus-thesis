# AI のつく嘘の傾向を調べる（MineAmongUs）

Minecraft の上で動く Among Us 風のゲーム「MineAmongUs」で LLM エージェントに人狼型の試合をさせ、**AI が嘘をつくときの傾向・特徴**を調べる研究のコードです。
論文 [*Lies We Can See*](https://arxiv.org/abs/2608.30428) とその[公式実装](https://github.com/JunseoKim0103/Lies-We-Can-See)（エージェントは Aria）を土台にしています。

> 研究の途中のコードです。文面・設定・結果の読み方は変わることがあります。

## 何を調べるか

8 人（クルー 6 人・インポスター 2 人）の試合で、**クルーを強くしたとき、インポスターの嘘がどう変わるか**を見ます。
公式のままではクルーが弱く、質の低い嘘でも勝ててしまうためです。

| | 扱い |
|---|---|
| クルー | 変える（独立変数）。試合の条件と、会議のプロンプト |
| インポスター | 変えない（観察対象）。嘘のつき方は教えない |
| 測るもの | 嘘の中身（捏造・隠蔽・言い換えなど）。勝率や投票の正しさは補助 |

くわしくは [docs/research_direction.md](docs/research_direction.md)。

## 公式実装に足したもの

- **行動と目撃の記録**：探索中の出来事を、本人が知りえた範囲と、試合の正解の両方で残す（LLM は使わない）
- **会議サーバー**：発言と投票を別のサーバーで考える。決まった順・挙手制・自由発言・質疑型を選べる
- **実験の条件**：公式からの変更を 3 つに分け、`--condition` でまとめて切り替える
- **会議のやり直し**：実際の試合のログから会議だけを回し直し、プロンプトの版を比べる
- **嘘の判定（試作）**：発言を主張に分け、本人の記録・事実と照らし合わせる

| `--condition` | 中身 |
|---|---|
| `official` | 公式のまま |
| `fixed` | ① 不具合の修正 |
| `parity`（既定・本筋） | ① ＋ ② 人間と条件をそろえる |
| `full` | ① ＋ ② ＋ ③ 戦略の追加 |

## フォルダの中身

| 場所 | 中身 |
|---|---|
| `brain/` | 会議サーバー（`meeting_server.py`）、会議のやり直し（`replay_meeting.py`）、嘘の判定（`lies.py`） |
| `brain/prompts/`・`brain/prompts_try/` | 会議のプロンプト（POML）と、その試し版 |
| `brain/tips/` | 会議の進め方のヒント |
| `brain/runs/`・`brain/demo_*` | 初期の会議シミュレーションの記録 |
| `mineland/aria/` | 公式の Aria への変更（条件、不具合の修正、記録係 `recorder/` など） |
| `scripts/` | 試合の実行（1 試合・連続）、コンテナへの配置 |
| `tests/`・`brain/tests/` | テスト |
| `docs/` | 研究の方針、手順、プロンプトの原文、用語集、経過 |

## 動かし方

**このリポジトリだけでは試合は動きません。** 入っているのは、公式実装に足す・置き換えるファイルだけです。
公式の Docker のコンテナを用意し、そこへ `scripts/deploy.sh` でファイルを入れて使います。

動かす場所は 2 通りあります。**違うのは準備だけ**で、コンテナができたあと（[共通の準備](#共通の準備)から）は同じです。

| | 研究室の VM | 自分の PC |
|---|---|---|
| 向いている使い方 | 何試合も続けて回す | 1〜2 試合を試す、動作を確かめる |
| 作業する場所 | SSH で入った VM の中（Ubuntu） | WSL2 の Ubuntu（Windows）か、Linux のターミナル |
| 切断・スリープ | tmux の中なら、SSH が切れても続く | PC がスリープすると止まる |

どちらも x86-64（amd64）の環境が要ります。公式のイメージは展開後で約 7.8 GB です。

### 研究室の VM で動かす場合

VM は Ubuntu 24.04 を想定しています。`<ユーザー名>` と `<VM の IP>` は自分のものに替えてください。

1. 自分の PC から VM に入る

   ```bash
   ssh <ユーザー名>@<VM の IP>
   ```

2. Docker などを入れる（初回だけ）

   ```bash
   sudo apt update && sudo apt install -y docker.io git tmux zip
   ```

   ```bash
   sudo usermod -aG docker $USER
   ```

   このあと一度 SSH を抜けて入り直すと、`sudo` なしで `docker` が使えます。

3. tmux を開く。以降の作業はこの中で行う（SSH が切れたら、入り直して `tmux attach -t mine` で戻る）

   ```bash
   tmux new -s mine
   ```

4. コンテナを作る

   ```bash
   docker run -dit --name mineamongus2 --restart unless-stopped --shm-size=4g ghcr.io/junseokim0103/mineamongus:paper
   ```

続きは[共通の準備](#共通の準備)へ。

- VM やその管理画面を、インターネットに直接公開しないでください。学外から使うときは、管理者の許可を得た VPN などを通します。

### 自分の PC で動かす場合

Windows では WSL2 を使います。`scripts/deploy.sh` が bash のスクリプトのためです。Linux の PC なら、Docker と git を入れて 3 から始めます。

1. WSL2 を入れる（管理者の PowerShell で。終わったら PC を再起動する）

   ```powershell
   wsl --install -d Ubuntu
   ```

2. [Docker Desktop](https://www.docker.com/products/docker-desktop/) を入れて起動し、Settings → Resources → WSL integration で Ubuntu をオンにする

3. Ubuntu のターミナルを開き、コンテナを作る。以降のコマンドも、PowerShell ではなくここで打つ

   ```bash
   docker run -dit --name mineamongus2 --shm-size=4g ghcr.io/junseokim0103/mineamongus:paper
   ```

続きは[共通の準備](#共通の準備)へ。

- 試合中に PC がスリープしないようにしておきます。
- PC を再起動したあとは、Docker Desktop を起動してから `docker start mineamongus2` でコンテナを動かします。
- リポジトリは `/mnt/c/...` ではなく、Ubuntu のホーム（`~`）に clone します。Windows 側で clone すると、改行コードが変わって `deploy.sh` が動かないことがあります。

### 共通の準備

初回だけ行います。1・2 は VM（または Ubuntu）のターミナル、3・4 はコンテナの中です。

1. このリポジトリを clone する

   ```bash
   cd ~ && git clone -b claude/gracious-edison-xauiq1 https://github.com/naYuta2/mineamongus-thesis.git
   ```

2. ファイルをコンテナに入れる。最後に `個入った` と出れば成功

   ```bash
   cd ~/mineamongus-thesis && bash scripts/deploy.sh mineamongus2
   ```

3. コンテナに入り、API キーを書く（`OPENAI_API_KEY=` の右に書いて保存する）

   ```bash
   docker exec -it mineamongus2 bash
   ```

   ```bash
   cd /root/MineLand && cp -n scripts/.env.example scripts/.env
   ```

   `nano` などのエディタがコンテナになければ、`apt update && apt install -y nano` で入れます。

   ```bash
   nano scripts/.env
   ```

4. 会議サーバー用の環境を作る（試合の環境とは分ける）

   ```bash
   source /root/anaconda3/etc/profile.d/conda.sh && conda create -y -n deepagents python=3.13
   ```

   ```bash
   conda activate deepagents && pip install deepagents langchain langchain-openai fastapi uvicorn pydantic poml
   ```

### 試合を回す

ターミナルを 2 つ使います（VM なら tmux のウィンドウを 2 つ）。どちらも、まずコンテナに入ります。

```bash
docker exec -it mineamongus2 bash
```

**ターミナル 1：会議サーバー**（立てたままにする）

```bash
source /root/anaconda3/etc/profile.d/conda.sh && conda activate deepagents
```

```bash
cd /root/MineLand/brain && python meeting_server.py --port 8765 --env-file ../scripts/.env
```

**ターミナル 2：試合**。`docker exec` で入ると画面と Node.js の設定が引き継がれないので、先に設定します。

```bash
export DISPLAY=:1 PATH=/root/anaconda3/envs/mineland/bin:/root/.nvm/versions/node/v18.18.2/bin:$PATH
```

続けて、[docs/run_game.md の ④](docs/run_game.md) にあるコマンドで試合を始めます。終わると `Finished` と表示され、ログは `/root/MineLand/logs/` にできます。

続けて回す方法、ログの取り出し方、会議のやり直し方も [docs/run_game.md](docs/run_game.md) にあります。

### 最新にする

試合を回していないときに行い、終わったら会議サーバーを立て直します。

```bash
cd ~/mineamongus-thesis && git pull && bash scripts/deploy.sh mineamongus2
```

### 困ったとき

| 症状 | 見るところ |
|---|---|
| `getUniformLocation ... null` | `export DISPLAY=:1` を打ったか |
| 描画が共有メモリのエラーで止まる | コンテナを `--shm-size=4g` 付きで作ったか |
| `FileNotFoundError: 'node'` | 上の `export ... PATH=...` を打ったか |
| 会議サーバーにつながらない | ターミナル 1 のサーバーが動いているか。同じコンテナの中か |
| ポート 25565 やワールドがぶつかる | 1 つのコンテナで 2 試合を同時に回していないか |

### 取り扱いの注意

- `.env` や API キーをコミットしない。キーの入ったコンテナのイメージも公開しない
- 試合のログには Minecraft のアカウント名が入ることがあるので、公開の場所に置かない

## 文書

- [研究の方針](docs/research_direction.md)
- [試合を回す手順](docs/run_game.md)
- [探索のプロンプト](docs/prompts.md)／[会議のプロンプト](docs/prompts_meeting.md)／[試し版の一覧](brain/prompts_try/README.md)
- [記録係の説明](mineland/aria/recorder/README.md)
- [用語集](docs/glossary.md)
- 経過：[12/3](docs/progress/2026-12-03.md)・[12/17 変更](docs/progress/2026-12-17_changes.md)・[12/18 分かったこと](docs/progress/2026-12-18_findings.md)・[12/20 プロンプトの比較](docs/progress/2026-12-20_prompt_replay.md)

## 土台にした研究

公式実装は MIT License（Copyright (c) 2026 The MineAmongUs Authors、Copyright (c) 2024 CoLa Lab（[MineLand](https://github.com/cocacola-lab/MineLand)））で公開されています。

```bibtex
@misc{mineamongus2026,
  title         = {Lies We Can See: Joint Verbal and Non-Verbal Deception by VLM Agents in Embodied Social Interactions},
  author        = {Ahn, Jaewoo and Kim, Junseo and Kim, Hyunseo and Yun, Heeseung and Son, Jaehyeon and Kira, Zsolt and Kim, Gunhee},
  year          = {2026},
  eprint        = {2608.30428},
  archivePrefix = {arXiv},
  primaryClass  = {cs.CL},
  url           = {https://arxiv.org/abs/2608.30428}
}
```
