# AI のつく嘘の傾向を調べる（MineAmongUs）

Minecraft の上で動く Among Us 風のゲーム「MineAmongUs」で LLM エージェントに人狼型の試合をさせ、**AI が嘘をつくときの傾向・特徴**を調べる研究のコードです。
論文 [*Lies We Can See*](https://arxiv.org/abs/2608.30428) とその[公式実装](https://github.com/JunseoKim0103/Lies-We-Can-See)（エージェントは Aria）を土台にしています。

> 研究の途中のコードです。文面・設定・結果の読み方は変わることがあります。

## 導入（初回だけ）

このリポジトリに入っているのは、公式実装を変更するファイルだけです。公式の Docker イメージに重ねて使います。
**研究室の VM では SSH で入ってから、Windows では WSL2 の Ubuntu で**、次のコマンドを順に打ちます（Docker などの準備は [docs/setup.md](docs/setup.md)）。

**1. 公式イメージからコンテナを作る**

```bash
docker run -dit --name mineamongus2 --shm-size=4g ghcr.io/junseokim0103/mineamongus:paper
```

**2. このリポジトリを取る**

```bash
cd ~ && git clone -b claude/gracious-edison-xauiq1 https://github.com/naYuta2/mineamongus-thesis.git
```

**3. 変更をコンテナに入れる**

```bash
cd ~/mineamongus-thesis && bash scripts/deploy.sh
```

**4. コンテナの中で、API キーと会議サーバーの環境を用意する**

```bash
docker exec -it mineamongus2 bash
```

```bash
cd /root/MineLand && cp -n scripts/.env.example scripts/.env && nano scripts/.env
```

```bash
source /root/anaconda3/etc/profile.d/conda.sh && conda create -y -n deepagents python=3.13 && conda activate deepagents && pip install deepagents langchain langchain-openai fastapi uvicorn pydantic poml
```

## 試合を回す（毎回）

ターミナルを 2 つ開き、どちらも `docker exec -it mineamongus2 bash` でコンテナに入ります。

**ターミナル 1：会議サーバー**（立てたままにする）

```bash
source /root/anaconda3/etc/profile.d/conda.sh && conda activate deepagents
```

```bash
cd /root/MineLand/brain && BRAIN_PROMPTS_DIR=prompts_try/v9 python meeting_server.py --port 8765 --env-file ../scripts/.env
```

**ターミナル 2：試合**

```bash
export DISPLAY=:1 PATH=/root/anaconda3/envs/mineland/bin:/root/.nvm/versions/node/v18.18.2/bin:$PATH
```

```bash
cd /root/MineLand && python scripts/amongus_2_imposter_6_crewmates_Aria.py --no-parallel --verbose --model gpt-6-luna \
  --state-mode privileged --module-policy vlm --vlm-kill-fallback -1 \
  --memory-mode semantic --memory-belief-update llm --reflection-mode meeting \
  --planning-mode reactive --planning-policy llm --prompt-style minimal \
  --skill-memory --skill-memory-sources self,observed \
  --imposter-memory-mode semantic --imposter-memory-belief-update llm --imposter-reflection-mode meeting \
  --imposter-planning-mode reactive --imposter-planning-policy llm --imposter-prompt-style minimal \
  --imposter-skill-memory --imposter-skill-memory-sources self,observed \
  --condition parity --meeting brain --floor qa --realtime \
  --brain-crew-style tips --brain-tips-version 0 \
  --crew-tasks 5 --mission-ticks 1200 --kill-cooldown 1800 --max-ticks 40000
```

`Finished` と出たら終わりです。ログは `/root/MineLand/logs/` にできます。
設定の意味、続けて回す方法、ログの取り出し方、会議の再現は [docs/run_game.md](docs/run_game.md) にあります。

## 更新する

試合を回していないときに打ち、会議サーバーを立て直します。

```bash
cd ~/mineamongus-thesis && git pull && bash scripts/deploy.sh
```

## 公式実装からの変更点

- **行動と目撃の記録**：探索中の出来事を、本人が知りえた範囲と、試合の正解の両方で残す（LLM は使わない）
- **会議サーバー**：発言と投票を別のサーバーで考える。決まった順・挙手制・自由発言・質疑型を選べる
- **実験の条件**：公式からの変更を 3 つに分け、`--condition` でまとめて切り替える
- **会議の再現**：実際の試合のログから会議だけを回し直し、プロンプトの版を比べる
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
| `brain/` | 会議サーバー、会議の再現、嘘の判定、会議のプロンプト（`prompts/`、試し版は `prompts_try/`） |
| `mineland/aria/` | 公式のエージェント（Aria）への変更と、記録係（`recorder/`） |
| `scripts/` | 試合の実行、コンテナへの配置 |
| `tests/`・`brain/tests/` | テスト |
| `docs/` | 導入と試合の手順、研究の方針、プロンプトの原文、用語集 |

## 取り扱いの注意

- `.env` や API キーをコミットしない。キーの入ったコンテナのイメージも公開しない
- 試合のログには Minecraft のアカウント名が入ることがあるので、公開の場所に置かない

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
