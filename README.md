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

1. [公式の README](https://github.com/JunseoKim0103/Lies-We-Can-See#readme) に沿ってコンテナを用意する
2. コンテナの中の `scripts/.env` に、使うモデルの API キーを書く
3. このリポジトリのファイルをコンテナに入れる

   ```bash
   bash scripts/deploy.sh <コンテナ名>
   ```

4. 会議サーバーを立て、別のターミナルで試合を始める

コマンドの全文と、続けて回す方法・会議のやり直し方は [docs/run_game.md](docs/run_game.md) にあります。
会議サーバーには `deepagents`・`langchain`・`fastapi`・`uvicorn`・`poml` などが要ります。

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
