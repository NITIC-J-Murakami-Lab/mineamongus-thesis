# brain/prompts_try/ — 会議のプロンプトの試し版

`brain/prompts/`（本番の文面）を丸ごとコピーして、一部だけ書き換えた版を置くところ。
本番の試合はここを読まない。`replay_meeting.py --prompts` で指定したときだけ使う。
良かった版は `brain/prompts/` に移して、`python prompt_render.py --update-golden` で決めてある文面を更新する。

## 今ある版（会議のログ g14 会議2 を見て作った。クルーの文面と挙手の文面だけ変えた）

g14 会議2 では、発言 18 回がすべて目撃の報告で、疑いは本人にしか見えない Trust score の理由と投票にしか出なかった。
クルーの 4 票は全部インポスターに入ったが、2 人に 2 票ずつ割れて追放なし。

| 版 | 変えたところ |
|---|---|
| v1 | A + B + D |
| v2 | A + B + C + D |

- **A**（`meeting/crewmate.poml`）並びを「役割と記録 → 状況とルール → 会議でやること → 話し方」に整え、
  「会議で発言する前に、自分の記録をツールで確かめ、」の直後に別の文が割り込んでいたつなぎ目を直した
- **B**（`meeting/crewmate.poml`）「信頼度とその理由は他のプレイヤーには見えない。疑っている相手がいれば、
  誰をなぜ疑っているのか（記録のどの出来事からか）を発言で伝える。」
- **C**（`meeting/crewmate.poml`、v2 だけ）「議論が終わると全員が投票し、最多票が同数だと誰も追放されない。
  自分が誰に投票するつもりかは早めに発言で言い、ほかの人と疑う相手が違うなら、どちらがより怪しいかを話し合う。」
  （エージェントには議論の残り時間が見えないので、「終わりが近づいたら」ではなく「早めに」にした）
- **D**（`meeting/bid.poml`、クルーのときだけ）5 以上にするときに「誰かを疑っていてその理由をまだ会議で言っていないとき」を足し、
  Last call に「まだ言っていない自分の投票先や疑い」を足した

インポスターの文面（`imposter.poml`、挙手のインポスターの分）、`trust_start.poml`、`parts/` は今のまま。

## 比べ方

```bash
cd /root/MineLand/brain
python replay_meeting.py <試合> --meeting 2 --repeat 5 --prompts now prompts_try/v1 prompts_try/v2
```

版ごとに交互に回し、`runs/replay/<試合>_m2_<時刻>/compare.md` に版どうしを並べた表ができる。
文面を見るだけなら：

```bash
BRAIN_PROMPTS_DIR=prompts_try/v2 python prompt_render.py meeting/crewmate.poml --map --trust --rules
```
（今の文面との違いが表示される）
