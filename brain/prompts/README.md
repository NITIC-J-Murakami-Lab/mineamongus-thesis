# 会議のプロンプト（POML）

会議サーバーが LLM に渡すプロンプトを、プログラムの外の `.poml` ファイルで管理する。
展開は `brain/prompt_render.py` の `render(名前, 値)` が行う（中で POML が動く）。
`core.py` の `crew_prompt()` / `imposter_prompt()` / `bid_messages()` / `trust_start_messages()` と
`core.SPEAK_RULE` などのルールの文は、ここのテンプレートを展開して返す。**文面を直すときは、ここの .poml だけを直す。**

試合ごとに、使ったプロンプトの版（このフォルダのハッシュ）が `system/brain/prompts.json` に残る。

直したプロンプトを試すときは、このフォルダを写して直し、Meeting replay（`brain/replay_meeting.py --prompts <写したフォルダ>`）で
同じ会議の場面を回して比べる（`docs/run_game.md` ⑩）。環境変数 `BRAIN_PROMPTS_DIR` でも差し替えられる。
写した試し版は `brain/prompts_try/<版>/` に置く（今ある版と変えたところは `brain/prompts_try/README.md`）。

## フォルダ

```
brain/prompts/
  README.md            このファイル
  meeting/             会議で LLM に渡すもの（1 ファイル＝1 回の呼び出しの 1 メッセージ）
    crewmate.poml      発言・投票のターンの system（クルー）。今の文面どおり（--check で ✓ になるもの）
    crewmate_structured.poml  <role> などで見出しを付けた版（比べる実験の候補。今の文面とは一致しない）
    imposter.poml      同（インポスター）
    bid.poml           話したい度を聞く呼び出しの system
    trust_start.poml   会議の始めに信頼度を見直させる呼び出しの system
  qa/                  質疑型の会議（--floor qa）の文（下の「質疑型の文」）
    rule.poml  opening.poml  testimony.poml  ask.poml  answer.poml  summary.poml
    bid.poml  bid_state.poml
  parts/               何か所かで使う部品（<include src="../parts/○○.poml"/> で差し込む）
    speak_rule.poml  vote_rule.poml  vote_anytime_rule.poml  free_rule.poml
    floor_rule.poml  debrief_rule.poml  map_note.poml  trust_note.poml
```

system にするか user にするかは Python 側（`render` を呼ぶ側）が決める。`.poml` には文章だけを書く。

質疑型の文（`qa/`）のほかは、user のメッセージ（Bid の「ここまでの発言」と記録、ターンの呼びかけ「会議1・あなたの2回目の番です」など）は
POML にしない。中身のほとんどが毎回変わるデータ（発言・記録）で、使い回しが効かず、
呼ぶたびに展開の 0.7 秒が `--realtime` の会議に足されるため。これらは今までどおり core.py / meeting_server.py で組み立てる。

## 質疑型の文（`qa/`）

| ファイル | いつ使うか | 値 |
|---|---|---|
| `rule.poml` | 発言の番の system の最後（会議の進め方） | なし |
| `opening.poml` | 緊急会議を開いた人が、最初に理由を話す番 | `no`、`name` |
| `testimony.poml` | 証言の番 | `no`、`name`、`body`（死体の名前。緊急会議なら空） |
| `ask.poml` | 質疑で自分の番が来たとき | `no`、`name`、`cycle`、`cycles`、`questions`（質問の一覧。なければ空） |
| `answer.poml` | 名指しで質問されたとき | `no`、`name`、`asker`、`question` |
| `summary.poml` | 総括の番 | `no`、`name`、`left`（あとに話す人の数） |
| `bid.poml` | 話したい度を聞く system に足す文 | `topics`（質問の種類） |
| `bid_state.poml` | 話したい度を聞く user に足す、今の状況 | `cycle`、`cycles`、`slots`、`targets`、`questions` |

- **直したら会議サーバーを立て直す必要はない**（次の番から新しい文になる）。ただし、試合やリプレイの途中では直さない。
- 改行は `<br/>` で入れる。値（質問の文など）の中の改行はそのまま残る。
- `if` で見られるのは、値が空かどうかだけ（`if="body"`・`if="!questions"`）。`left == 0` のような比べ方はできない
  （値の代わりに目印を入れて 1 回だけ展開し、あとから値を差し込むため。`render_fill`）。
- `bid.poml` の `"want"`・`"reason"`・`"to"`・`"topic"` は、プログラムが読む名前なので変えない。
- 版の印は別に数える（`prompt_render.qa_hash()`。`prompts.json` の `qa_version`）。`qa/` を直しても、ほかの文の版の印は変わらない。
- **試し版で変えたいとき**は、変えたいファイルだけを `prompts_try/<版>/qa/` に置く。ないファイルは、ここ（`brain/prompts/qa/`）のものが使われる。
- 質問の種類（`TOPICS`）は `brain/qa_floor.py`、speak ツールの項目の説明は `brain/core.py` の `make_qa_speak` にある。

## 試しに展開する

POML が入った環境で（コンテナなら `conda activate deepagents` のあと。初めてなら `pip install poml`）。

```bash
cd /root/MineLand/brain
python prompt_render.py parts/speak_rule.poml                 # 展開して、決めてある文面と比べる
python prompt_render.py meeting/crewmate.poml --trust --map   # 本番は --trust あり・--tips なし
python prompt_render.py meeting/bid.poml --imposter --last-call  # 話したい度（本番は自由発言。--raise-hand で挙手制）
python prompt_render.py meeting/crewmate.poml --set name=Ethan --no-compare   # 値を変えて見るだけ
python prompt_render.py qa/ask.poml                           # 質疑型の文（--set body= や --set questions= で空のとき）
python prompt_render.py --check                               # 書いたものを全部の組み合わせで比べる
python prompt_render.py --update-golden                       # 文面をわざと変えたあと、決めてある文面を書き直す
```

出力では、半角空白を `␣`、改行を `⏎` で表す。決めてある文面と違えば、ずれている所が
`位置 N（…前の文）：今「…」 → POML「…」` の形で出る。

**決めてある文面**は `brain/tests/prompts_golden.json`（テンプレート × 組み合わせごとの完成形）。
最初は POML に移す前の core.py の文面を書き出したもので、テスト（`brain/tests/test_prompt_render.py`）が
テンプレートの出力と 1 文字ずつ比べる。文面をわざと変えたら `--update-golden` で書き直し、一緒にコミットする
（git の差分に、どの組み合わせの文面がどう変わったかが出る）。

## 渡される値

| テンプレート | 値 |
|---|---|
| `parts/*.poml` | なし |
| `meeting/crewmate.poml` | `name`（例 Noah）、`style`（`"minimal"` か `"tips"`）、`tips`（tips の文。minimal なら空）、`use_map`、`rules`（試合の状況とルールの文。なければ空）、`trust`（真偽） |
| `meeting/imposter.poml` | 上に加えて `mate`（相方のインポスター） |
| `meeting/bid.poml` | `name`、`role`（`"crewmate"` か `"imposter"`）、`mate`（クルーなら空）、`free`（Free floor の会議か）、`last_call`（議論を終える前の Last call か） |
| `meeting/trust_start.poml` | `name`、`role`、`mate`、`trust_rule`（`mineland/aria/trust_store.py` の `TRUST_RULE`。探索中の Trust score でも使う文なので、そちらを元にして渡す） |

## 書き方の決まり

- **1 文 1 行で書いてよい。** `render` は POML に渡す前に、`.poml` の元の文から**改行と行頭・行末の空白を消す**。
  空白は書いたところにだけ出る（`発言は speak ツール` の空白は残る）。値（`{{ rules }}` など）の中身には触らない。
  なので **英字と日本語の境目では行を切らない**（`…発言は speak` ⏎ `ツールで…` は `speakツールで` とくっつく）。
  迷ったら `prompt_render.py` で展開して ␣ を見る。
  改行を書いたとおりに残したいファイルは、`<poml whiteSpace="pre">` にする（そのファイルは改行を消さない）。
- **`<span>` の端の空白は消える。** `<span>書く。</span><span> JSON</span>` は `書く。JSON` になる。
  空白をはさみたいときは、同じ `<span>` の中に書く（`<span>{{ x }} JSON</span>`）。
- **段落を分けずに文をつなぐときは `<span>`、段落を分けるときは `<p>`**（`<p>` と `<p>` の間には空行が入る）。
  今のプロンプトは 1 段落なので、今と同じにするなら `<span>` か地の文で書く。
- **条件は `if`。** `<span if="trust">…</span>`。`else` はないので、反対の条件を並べる：
  `<span if="trust">A</span><span if="!trust">B</span>`。「かつ」は `&&`、「または」は `||`、「でない」は `!`（`&amp;&amp;` と書くとエラーになる）。
  条件が偽なら、その要素ごと消える（空白も空行も残らない）。
- **値は `{{ name }}`。** 書き間違い・渡し忘れはエラーで止まる（`ReadError: nam is not defined`）。
- **値の中の改行は、POML が空白に変える。** 改行を残したい値は `<span whiteSpace="pre">{{ rules }}</span>` のように囲む。
- **部品の差し込みは `<include src="../parts/speak_rule.poml"/>`。** 道のりは、そのファイルから見た位置。
- **`<role>` `<task>` などの意味のあるタグは、英語の見出し（`# Role`）を付ける。** 見出しを LLM に見せたくなければ使わない。
  日本語の見出しは `<section><h>手元の記録</h>…</section>`（`## 手元の記録` になる）。
- **`<!-- … -->` はメモ。** LLM には届かない。各テンプレートの頭に、渡される値を書いておく。
- 文の中の `{"want": 整数}` のような JSON はそのまま書ける。

## 意味のあるタグ（`*_structured.poml` で使う）

どれもタグの間に改行・空行が入るので、今の文面とは一致しない。試し展開は `--no-compare` を付ける。

| 書き方 | 出力（⏎ は改行） |
|---|---|
| `<role>…</role>` / `<task>…</task>` | `# Role⏎⏎…` / `# Task⏎⏎…` |
| `<role caption="役割">…</role>` | `# 役割⏎⏎…`（見出しを日本語にできる） |
| `captionStyle="bold"` / `"plain"` | `**役割:** …` / `役割: …` |
| `captionStyle="hidden"` | 見出しは消えるが、空行は入る |
| `captionStyle="hidden" blankLine="false"` | 見出しは消え、改行 1 つだけ入る |
| `<hint>…</hint>` | `**Hint:** …` |
| `<output-format>…</output-format>` | `# Output Format⏎⏎…` |
| `<cp caption="発言のしかた">…</cp>` | `# 発言のしかた⏎⏎…`（好きな見出しの段落） |
| `<stepwise-instructions><list><item>A</item><item>B</item></list></stepwise-instructions>` | `# Stepwise Instructions⏎⏎- A⏎- B` |

## 例

```xml
<poml>
  <span>あなたは Among Us のクルー {{ name }}。</span>
  <span>8人中2人がインポスターだが、誰かは知らない。</span>
  <span if="use_map"><include src="../parts/map_note.poml"/></span>
</poml>
```

展開すると（use_map が真のとき）：`あなたは Among Us のクルー Noah。8人中2人がインポスターだが、誰かは知らない。/map.txt は…`

## 版

`prompt_render.prompts_hash()` がこのフォルダ全体（`qa/` を除く）のハッシュを返す。中身が 1 文字でも変われば変わる。
