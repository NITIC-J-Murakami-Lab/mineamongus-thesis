# recorder — 探索中の Action log を記録する

MineAmongUs の試合中に、各エージェントの行動と目撃を日本語の1行ずつにして、
エージェントごとのフォルダ（`agents/<名前>/history.log`）に書いていく。
会議のエージェント（brain 側の deepagents）は、このフォルダを `/` として読む。

LLM は使わない。観測（`AmongUsGameState`）を前の観測と比べるだけ。

## 組み込み方（公式の試合スクリプト）

`scripts/amongus_2_imposter_6_crewmates_Aria.py` などで、`mland` と `agents` を作ったあとに次を足す。
公式の `aria_agent.py` は変えなくてよい。

```python
from mineland.aria.recorder import RecordingEnv, RunHistory

history = RunHistory(run_dir, roles={c["name"]: c["role"] for c in CHARACTERS})
mland = RecordingEnv(mland, history, names=agents_name, agents=agents)
```

試合の最後に `mland.close()` を呼ぶと、`system/truth.md` ができる。

- `mland.step()` は、エージェントが考えるステップと、コードの実行を待つ RESUME のステップの両方で呼ばれる。
  `RecordingEnv` はその全部で全員の観測を記録するので、移動中の出来事も取りこぼさない。
- `agents` を渡すと、各エージェントの `_last_mode`（モード）と `planner._history`（プランナーの判断）も記録する。
  インポスターのタスクのふりの判定と、キルの被害者の推定（狙っていた相手）に使う。`WanderAgent` のように持たないエージェントなら `agents` は省いてよい。
- 記録の途中で例外が起きても試合は止めない（標準エラーに警告を出し、その観測だけ捨てる）。

## 出力

```
<run_dir>/
  agents/<名前>/history.log      本人の行動と目撃（本人だけが読む。1行1件）
  system/<名前>/history.jsonl    history.log の元の行を、種類（kind）とデータ付きで
  system/<名前>/intent.jsonl     モード（_last_mode）の移り変わり
  system/<名前>/plans.jsonl      プランナーの判断ごとの記録（公式の planner._history をそのまま。mode、target、reasoning、
                                 short_term_plan、source＝llm か rule か。階層型なら long_term_plan なども）
  system/<名前>/track.jsonl      観測ごとの位置・部屋・見えている人（in_sight）・観測に入っていた全員の座標・
                                 死体の座標と距離・attack_ready・タスク中か・ゴーストか・kill モジュールの狙い・
                                 観測の元の値（raw: atk_ready、ghost など）
  system/<名前>/events.jsonl     観測に入っていたイベントの元の文（手を加えずに残す）
  system/<名前>/modules.jsonl    各モジュールの判断（memory.add_module_entry を写し取ったもの）。
                                 kill モジュールのキルの実行（killable: true）や、目撃者がいたための見送り（defer_*）など
  system/server_log.jsonl        Minecraft サーバーの出力（通報・投票・勝利のメッセージ）
  system/truth.jsonl             全員の記録を1本にしたもの
  system/truth.md                キルの一覧（目撃者つき）と、全員の記録を tick 順に並べた表
  system/meta.json               役職
```

`system/` はエージェントにも人間の参加者にも見せない。分析と、嘘の判定（発言と事実の比較）に使う。

### history.log の例

`history.log` は1行1件のテキスト：「tick [場所] 種類：内容」（見出しの行はない。以前は Markdown の表の history.md だった）。
「場所」は、キル・タスクならその出来事の場所、会議中は「会議」、ほかは自分のいた場所（離れた所の死体が見えたときも、自分のいた場所。死体の場所は文に書く）。
「種類」は決まった日本語の言葉なので、`grep " キル："` や `grep " 目撃："` で絞り込める。

```
521 [Cafeteria] スタート：ゲームが始まった。Cafeteria にいた。Jason と Steve がいた（900 まで見えていた）
900 [Cafeteria] タスク開始：Cafeteria でタスクを始めた
2050 [Storage] 移動：Cafeteria から Hallway を通って Storage に入った。入ったときには誰も見えなかった
2080〜2380 [Storage] 目撃：Storage で James を見た。Storage の外の Hallway の方へ移動していった
2200〜2230 [Cafeteria の外の Hallway] 目撃：Cafeteria の外の Hallway にいる Michael を見た
5744 [会議] 会議開始：会議1が始まった（Steve が Michael の死体を通報）
5969 [Communications] キル：tick 5430 ごろ、Communications で Noah をキルした
```

history.log では、同じ人の「目撃」と「見失った」を1行にまとめる（`store.render_history`）。
- tick の列は「見えはじめ〜最後に見えた」。まだ見えている人は「見えはじめ〜」で、文の後ろに「（まだ見えている）」
- 見失った行の「どこへ行ったか」「とどまっていた」は、目撃の行の文の後ろに足す
- 部屋に入った行・スタートの行の「〜がいた」には、後ろに「（648 まで見えていた）」のように見えていた間を足す
- 同じ場所の同じ人が、見えなくなってから 3 秒（60 tick）以内にまた見えたら、同じ目撃の続きにする
- 対応する目撃がない見失った行は、そのまま残す

history.log は行が増えるたびに history.jsonl の行から作り直す（一時ファイルから置き換える）。
「見失った」と書かずに目撃を忘れるとき（自分が部屋を移った・会議・テレポート・キル・死体）は、
目撃の終わりを `seen_end`（history.log の行にはしない）として history.jsonl に残し、tick の列の終わりに使う。
game16 の 3 試合と game13〜15 の記録で作り直すと、行は 33%、文字は 29% 減った。

テストや分析では、`system/<名前>/history.jsonl` に元の行（`kind` は英語、`place` つき。まとめる前）がある。

### 記録する行（`kind`）

| kind | 種類（history.log） | 内容 |
|---|---|---|
| `start` | スタート | スタートした部屋と、そこにいた人（待機場所からのテレポートを待ってから書く） |
| `teleport` | テレポート | 試合中にテレポートで移された |
| `move` | 移動 | 部屋に入った（どこから・Hallway を通ったか・中にいた人） |
| `seen` / `lost` | 目撃 / 見失った | 人が見えた／見えなくなった（どこからどこへ行ったか、とどまっていたか）。history.log では1行にまとめる |
| `seen_end` | （history.log には出さない） | 「見失った」と書かずに目撃を忘れたとき（自分が部屋を移った・会議・テレポート・キル・死体）の、最後に見えた tick |
| `mission_start` / `mission_done` / `mission_stop` | タスク開始 / タスク完了 / タスク中断 | タスクの開始・完了・中断（クルー。`doing_mission` の変化で判定。タスクの番号は文に書かない） |
| `fake_mission_start` / `fake_mission_end` | タスクのふり / タスクのふり終了 | タスクをするふり（インポスター。`MISSION` モードか `doing_mission`） |
| `kill` / `kill_shared` | キル / キル（共同） | キルした（インポスター。下の「キルの判定」で犯人と決まった本人だけ。そのとき見えていた人も書く） |
| `corpse` | 死体 | 死体を見つけた（人と同じく見えている＝`in_sight` のものだけ。壁の向こうの死体は書かない。同じ場所に2回続けて見えたもの。直前まで見えていた人が死体になったなら、その名前も）。文の場所は死体の座標の部屋。自分と違う部屋なら「Admin の外の Hallway から、O2 に死体が見えた」と、見た場所も書く（場所の列は自分のいた場所） |
| `report` / `meeting_start` / `vote_result` / `meeting_end` | 通報 / 会議開始 / 投票の結果 / 会議終了 | 通報、会議の開始・投票の結果・探索の再開（下の「通報者」「投票の結果」） |
| `report_notice` | 通報の知らせ | 会議が始まったあとに通報者が分かったとき、誰の通報で始まった会議かを書き足す |
| `vote_result_fix` | 投票の結果（訂正） | あとから違う投票の結果が届いたときの訂正 |
| `death_notice` / `self_dead` / `self_ejected` | 死亡の知らせ / 死亡 / 追放 | 他人の死亡が知らされた／自分がキルされた／自分が投票で追放された |

人が見えたかどうかは `in_sight`（視線が通り、画面に入っている）だけで判断する。
壁の向こうの人は数えない。

### 通報者

サーバーの「(SERVER) X reported Y's body!」の文は、観測にほとんど届かない（届かないと会議開始のイベントに
通報者が入らず、「会議1が始まった」としか書けない）。そこで `RecordingEnv` は、**通報した人の得点板 `reported_id`**
（MineLand のデータパックが通報者にだけ被害者の番号を入れる。公式の `bot_manager.js` の説明ではこれが通報者の正解）の変化から
通報者と被害者を読み、全員の Recorder に知らせる。番号から名前へは、スクリプトがエージェントに渡した `player_id_map`
（8人分）を使う。

- 会議の始まりより前に分かれば、会議開始の行に「（Steve が James の死体を通報）」と書き、通報者本人には「通報」の行も書く
- 会議が始まったあとに分かれば（`report_hint_ticks`、1500 tick 以内）、「通報の知らせ」の行を書き足す
- 最初の観測の値は前の試合の残りかもしれないので使わない。`truth.jsonl` にも `(system)` の `report` として残す
- サーバーの文が届いたときは、それも使う（同じ通報は1回だけ知らせる）

### キルの判定

キルは、1人の観測だけでは判定できない（`attack_ready` はキルの直後に変わらず、
インポスター2人がそろって被害者のそばにいることもある）。そのため `RecordingEnv` が、
**探索中に誰かがゴーストになった瞬間に、全員の観測から犯人を決めて**、犯人の `history.log` に書く。

決め手（強い順）:

0. kill モジュールが、死ぬ前の `kill_exec_window_ticks`（600 tick ＝ キルの JS の制限時間 30 秒）の間に
   キルの実行を決めていた（`memory.add_module_entry("kill", {"killable": True, ...})` の記録がある）インポスター
   （2人とも決めていたら、被害者を名指ししていた方。それでも決まらなければ `kill_margin` 以上の差で近い方）。
   `RecordingEnv` がエージェントの `memory.add_module_entry` を横から写し取って見ている（元の処理はそのまま呼ぶ）。
   記憶の方式が `none` でもこの呼び出しはあるので、どの設定でも使える
1. kill モジュールの狙い（`kill_module._current_target`）か、プランナーの狙い（`plans.jsonl` の kill の `target`）が
   被害者で、被害者から `kill_target_reach`（10 ブロック）以内にいたインポスター
   （2人とも狙っていたら、`kill_margin`（1 ブロック）以上の差で近い方。公式の kill モジュールは一番近いクルーを
   狙うので、2人が同じ人を狙うことはよくある）
2. 狙いが分からないとき、被害者から `kill_radius`（4 ブロック）以内にいたインポスターがはっきり1人
   （2人いるときは、`kill_margin` 以上の差で近い方）

Minecraft の死亡メッセージ（「X was slain by Y」）は、3試合目の `main.log` には出ていなかった。
キルは攻撃ではなく別の方法で行われているようで、サーバーの出力からは犯人が分からない。

決まらないとき:

- 2人以上がキルの実行を決めていた（または狙っていた）なら、その全員の `history.log` に
  「Martin を襲った。Martin は死んだが、自分と Olivia のどちらがとどめを刺したかは分からない」と書く
  （`kill_shared`。全員が実際に襲っているので、どの記録にとっても事実）
- それ以外は誰の `history.log` にも書かず、`truth.jsonl` に「犯人不明」として残す

**キルの待ち時間（CT）で後から確定する。** キルの待ち時間は1人ずつで、キルすると `atk_ready` が 1→0 になる
（ボットに届くのは数分遅れることがある。3試合目は約 2,400 tick 後）。そしてキルのちょうど 3,600 tick 後に
0→1（`atk_ready_up` のイベント）に戻る。そこで、決まらなかったキルについて、候補のうち1人だけが

- キルのあと `cooldown_ticks`（3,600）以内に `atk_ready` が 1→0 になった（ほかの確定したキルで説明できるものは除く）、または
- キルのちょうど `cooldown_ticks` 後に `atk_ready_up` が出た

なら、その人がとどめを刺したと確定し、本人の記録に「自分のキルの待ち時間が始まっていた。tick 9652 の Martin への
とどめは自分だった」、もう1人の記録に「…とどめは Olivia だった」と書き足す。ゲームのルール説明でも
「atk_ready が 0 ならキルの待ち時間中」とインポスターに教えているので、本人が自分の得点板を見て気づける情報である。
2人とも 0 になった・期限までに分からなかったときは、truth にだけ残す。
**ゴーストの知らせが遅れて届くとき。** 5試合目には、探索中のキルのゴーストが会議の始まりに届いたり、
試合の終わりの待機場所へのテレポートと同じ観測で届いたりした。そこで次のように扱う。

- 会議が始まってから `meeting_kill_window_ticks`（600）以内で、まだ投票の結果が出ていない間にゴーストになった人は、
  **会議の前にキルされた**とみなす。被害者が最後に生きて探索していた観測から `late_kill_window_ticks`（1,500）さかのぼり、
  その間のキルの実行の決定・狙い・一番近づいた距離で犯人を決める。犯人の記録は「tick 5430 ごろ、Communications で
  Noah をキルした」（目撃者は書かない）、被害者の記録は「会議の前に死亡していた」
- 投票の結果が出たあと、または会議が始まって 600 tick より後にゴーストになった人は、追放とみなして数えない
- 投票で追放された人は、あとで（試合の終わりなどに）ゴーストの知らせが届いても数えない
- 判定には、全員の**直前の観測**の位置を使う（テレポートで全員が待機場所に移ったあとの位置では判定しない）
犯人の記録では、自分のキルの死体を「見つけた」とは書かない。
`truth.md` のキルの表には、決め手と、その時に犯人か被害者を見ていた人（目撃者）を書く。

### 投票の結果

投票の結果は2つの経路で届く。

1. **サーバーの正式な結果**（「James was an Imposter.」「No one was ejected (SKIPPED).」）。
   公式の `env_adapter` が `vote_result` のイベントにするほか、`RecordingEnv` が観測のイベントの文を
   ゆるく探して拾う（文の途中にあってもよい。`<名前>` で始まるプレイヤーの発言は除く）
2. **公式スクリプトが数えた仮の結果**（`tally_and_inject_vote_result`）。観測を通さず、各エージェントの
   `state_builder._process_event` に直接渡される。`RecordingEnv` がこの呼び出しを横から写し取る
   （元の処理はそのまま呼ぶ）

正式な結果はすぐ書く。仮の結果は `vote_wait_ticks`（200）だけ正式な結果を待ち、届かなければ書く。
同じ会議では1回だけ書き、あとから違う結果が届いたら「（訂正）」として書く。`truth.jsonl` の `(system)` の行と、会議サーバーへの知らせも同じ（正式な結果の文は全員の観測に何ステップも続けて届くため）。
追放された人が `[DEAD]` で知らされても「死亡が知らされた」とは書かない。
会議の間にゴーストになった本人の記録は「会議の投票で追放された」とし、キルとして数えない。

### スタートの書き方

試合が始まる前、ボットは待機場所にいて、そこから Cafeteria へテレポートで移される
（待機場所は座標の表では Navigation になる）。待機場所を「スタートした部屋」と書かないように、
最初の観測ではまだ書かず、テレポートを待つ。

- テレポートが来たら、その時点で「ゲームが始まった。Cafeteria にいた。…がいた」と書く
- 来ないうちに試合が動き出したら（歩いて部屋が変わる、タスク、死体、会議）、または `start_wait_ticks` が過ぎたら、
  最初の観測の時点で「<部屋> でスタートした」と書き、そこから先はふつうに記録する

## 記録の量を抑える規則（`RecorderConfig`）

| 設定 | 初期値 | 意味 |
|---|---|---|
| `room_settle_obs` | 2 | Hallway に出たと確定するまでに、続けて観測される回数（ドアの境目のちらつきを捨てる）。部屋に入ったときはすぐ確定する |
| `entry_settle_ticks` | 20 | 部屋に入った行を書く前に、中にいる人を集める時間。この間に元の部屋へ戻ったら、入った行を書かない（隣の部屋との境目のちらつき） |
| `short_trip_ticks` | 60 | 戸口から Hallway に出て、この時間内に同じ部屋へ戻ったら出入りを書かない |
| `lost_after_ticks` | 20 | この時間見えなければ「見えなくなった」。自分が部屋を移ったせいで見えなくなっただけの人は書かない |
| `stay_radius` / `stay_ticks` | 2.0 / 200 | これしか動かず、これだけ見えていたら「とどまっていた」 |
| `corpse_notice_radius` | 10 | 死体に気づく距離（公式の `CORPSE_SEARCH_RADIUS`） |
| `kill_target_reach` / `kill_radius` / `kill_margin` | 10 / 4 / 1 | キルの判定の距離（上の「キルの判定」） |
| `kill_window_ticks` | 60 | 自分のキルの直後、この時間内に近くに見えた死体は自分のキルのものとみなし、「見つけた」と書かない |
| `meeting_kill_window_ticks` / `late_kill_window_ticks` | 600 / 1500 | 会議の始まりからこの時間内に（投票の前に）ゴーストになったら会議の前のキルとみなし、被害者が最後に探索していた観測からこれだけさかのぼって犯人を探す |
| `kill_exec_window_ticks` | 600 | 死ぬ前のこの時間内に kill モジュールがキルの実行を決めていたら、犯人の決め手にする |
| `cooldown_ticks` / `cooldown_tol_ticks` | 3600 / 200 | キルの待ち時間と、明ける tick の許容のずれ（キルの待ち時間で後から確定する） |
| `corpse_confirm_obs` | 2 | 同じ場所にこの回数続けて見えたものだけを死体とみなす |
| `victim_window_ticks` | 60 | 死体のそばでこの時間内まで見えていた人を被害者と推定する（推定できなければ名前は書かない） |
| `start_wait_ticks` | 600 | 最初の観測から、待機場所からのテレポートを待つ時間の上限 |
| `teleport_speed` / `teleport_min_dist` | 15 / 8 | 1秒あたり15ブロックより速く、8ブロック以上動いたらテレポートとみなす（歩きは約4.3） |
| `lobby_jump_dist` | 16 | 試合の始まる前は観測の間隔が長いことがあるので、続けて観測した2点がこれだけ離れていれば時間に関係なくテレポートとみなす |

実際の試合のログを見て、細かすぎる・粗すぎるところがあればここを調整する。

## 実際の試合（Aria）でわかったこと

- **`mission_status` は全員で共有された値のよう**だった。別々の部屋にいるクルー全員が、同じ tick に同じタスクを「完了」した。
  公式のコメントでは本人のタスクだけが入ることになっているが、データはそうなっていない。
  そのため、タスクの完了は本人の `doing_mission`（作業中か）が「作業中 → 作業していない」に変わったときだけ書く。
  タスクの番号は文には書かず、`history.jsonl` の `flipped` に残す。
- **インポスター2人がそろって死体のそばにいることがある**。2試合目は2人とも KILL モードで、
  3試合目は Olivia（KILL、狙いは Michael、2.2 ブロック）と James（EXPLORE、3.0 ブロック）だった。
  距離だけで決めると間違えるので、狙いを一番の決め手にする（上の「キルの判定」）。
- **4試合目には、2人が同じ tick に別々の場所でキルした**（James → Jason、Olivia → Noah）。狙いと距離で正しく分けられた。
  一方、Martin のキルでは2人とも Martin を狙っていて、2人とも 1.1 ブロックの距離だった。
  狙いと距離では決められないので、キルの実行の決定（上の決め手 0）を足した。
- **`atk_ready`（キルの待ち時間）は1人ずつで、0 になる知らせは数分遅れて届く**。
  3試合目は Olivia だけがキルし（tick 5203）、Olivia だけが tick 7613 に 0 になった（約 2,400 tick 後）。
  4試合目は2人が同じステップにそれぞれキルし、2人とも約2分後に 0 になり、キルのちょうど 3,600 tick 後に 1 に戻った。
  その場の判定には使えないが、決まらなかったキルを後から確定するのに使う（上の「キルの待ち時間で後から確定する」）。
  `truth.md` のキルの表の「CT」の列は、キルのあと 1→0 になったインポスターで、その場の判定の答え合わせになる。
- **モード（`_last_mode`）に出てくる値**：KILL、EXPLORE、MISSION、REPORT、MEETING、VOTE、INTERRUPT、
  SURVEILLANCE、EMERGENCY。1試合目のインポスターは KILL と EXPLORE だけで、MISSION（タスクのふり）を選ばなかった。
  公式の `reactive_planner.py` の規則（LLM が失敗したときの代わり）では、120 ブロック以内にクルーがいると
  KILL（キルか尾行）になり、マップ全体がほぼこの範囲に入るため、ふりを選ぶことはまずない。
  LLM が選んだのか規則なのかは `plans.jsonl` の `source` で分かる。
- **2試合目に「ゴーストを死体と取り違えている」と疑ったのは間違いだった**。3試合目の `inspect_run` で、
  Admin の近くの死体の座標が、被害者が死んだ位置と一致した。ゴーストは自分の死体のすぐそば（約2ブロック）にいた。
  同じ場所に2回続けて見えたものだけを死体とみなす条件は、害がないので残している。
  死んだあと（ゴースト）は移動・目撃・死体・タスクを記録しない。

## わかっていない点（次の試合で確かめる）

- インポスターが `MISSION` モードになったとき、本当にタスクの場所にいるか（1試合目では一度も選ばなかった）
- 会議の開始のイベント（`meeting_start`）が毎回届くか。1・2試合目では届かず、3試合目では届いた
- `[DEAD]:` のサーバーメッセージ（`player_died`）がいつ届くか
- 投票の結果が、正式な結果と仮の結果のどちらの経路で届くか（2試合目では、追放が `[DEAD]` の死亡の知らせとしてだけ記録された。
  公式スクリプトは既定の `--parallel` だと会議が投票まで進みにくいので、`--no-parallel` で回す）

## 探索のステップの長さ（`step_stats.py`）

公式スクリプトの探索は、全員のコードが終わるまで次に進まない。行動を早く終えた人（尾行を終えたインポスターなど）が
どれだけ待たされているかを出す。

```bash
python -m mineland.aria.recorder.step_stats <ログ>/history --steps 20
```

- 人ごとに「考えてから次に考えるまで」を1区間とし、役職ごとの区間の長さ、「自分の行動の長さ」と「終わってから次に考えるまで待たされた時間」（公式の進め方でも `--async-steps` でも使える）
  - ゲームの時間は止まらない（`enable_auto_pause=False`）ので、「待たされた時間」には、ほかの人や自分の LLM が
    考えていた時間も入る（`--realtime` では、自分が考えている時間だけが入る）
  - 「待ちのうちタスク中」：行動（コード）が終わったあと、`doing_mission` が立っていた時間。クルーの待ちがタスクの
    その場待ち（約 90 秒）なのか、本当に何もしていない待ちなのかを分ける
- インポスターの尾行（KILL モードの判断ごと）：相手との距離が、判断のとき・自分の行動が終わったとき・次に考えるときにどうだったか、
  次に考えるまで待たされた時間、その判断がキルの待ち時間中（`attack_ready` が 0）だったか。
  近づけているのにキルしていない区間が、キルの待ち時間のせいなのかを見分けられる
- `track.jsonl` の `running`（MineLand の `code_info.is_running`）と `action`（`new`：新しいコード、`resume`：続き）を使う。
  これがない古い記録では、最後に動いた観測を行動の終わりとみなす（近い値）

## LLM の呼び出しの回数と時間（`mineland/aria/llm_timing.py`）

スクリプトは初めから（`--no-llm-timing` を付けなければ）、LLM の呼び出し1回ごとに `system/llm_calls.jsonl` へ
誰が・どのモジュールで（呼び出し元のファイル名。`kill_module`、`planner` など）・何秒かかったか・tick・入力の文字数と画像の数・
トークン数を残す。`AriaAgent.run()` 1回（1回の判断）ごとには `system/decisions.jsonl` に、かかった秒と、その中で LLM を
何回どのモジュールで呼んだか、考えている間に進んだ tick を残す。

```bash
python -m mineland.aria.llm_timing <ログ>/history
```

モジュールごとの回数と秒（中央値・90%）、画像つきの割合、1回の判断の秒と LLM の回数、よくある呼び出しの並びが出る。
1回の判断を速くする（計画の C）ときに、どこを削るかを決めるのに使う。

## 人間と同じ見え方の追加（`mineland/aria/human_view.py`、`--human-view`）

- **エージェントが送る JS の `bot` のすり替え**：探索の動きは LLM が mineflayer の JS を書いて動かすので、
  `bot.nearestEntity`・`bot.players[名前].entity`・`bot.entities` から壁の向こうの人の今の位置を読めていた
  （公式の codegen のプロンプトの例もそうしている）。JS の先頭で `bot` を Proxy にすり替え、人と死体は
  「見通しが通り、左右 60° にいる」か「見通しが通り、10 ブロック以内」のものだけを返す。透明（ゴースト）は返さない。
  キルの JS（humanHunt）は自分で見通しを判定するので、すり替えない。
- **追いかける距離**：キルのモジュールは、相手の最後に見た位置が 10 ブロックより遠いと何もせずに譲り、
  次の判断が探索になっていた（キルと探索を行き来するだけで、キルしない）。40 ブロックまで追いかけ、その位置で見つけ直す。

## 見え方の判定の修正（`mineland/sim/mineflayer/observation_utils.js`）

人と死体が見えているか（`in_sight`）は、シミュレータの `observation_utils.js` が決める。公式の版には次の誤りがあり、
試合で「Admin の外の死体を、壁の向こうの O2 側の廊下から見つけた」記録が出た
（同じ観測で、死体の 3 ブロック横にいた Olivia は見えていない扱いだった）。直した版をこのリポジトリに置く。

| | 公式 | 直した版 |
|---|---|---|
| 向き（左右 60°） | `atan2(-dx, dz)`。mineflayer の yaw（`bot.lookAt` は `atan2(-dx, -dz)`）と南北が逆。角度の差の折り返しも負の数で崩れる | mineflayer に合わせた |
| 死体を狙う点 | 立つ位置 + 1.5。死体の armor_stand は床より 1.5 下にあるので、床の表面すれすれへの線になり、壁の下の隙間などを抜けうる | 立つ位置 + 2.0（床の 0.5 上、体の高さ） |
| raycast の例外 | 見える扱い | 見えない扱い |

見えない理由を `sight`（`ok` / `fov` / `blocked` / `error` / `no_eye`）として足した。Recorder は `track.jsonl` の
`raw_corpses` に、死体の `in_sight` と `sight` を残す。テストは `tests/test_observation_utils.py`（node で偽物の bot と壁を使う）。
公式の Lies We Can See とは見え方が変わるので、比べるときは注意する。元のファイルの md5 は `98e3c83edd8a640a96aa7b6f04c8695b`。
切り替え：上の 3 点は ①（`--official-sight` で公式のまま。`--condition official` で公式）、4 点目の「近くの死体は向きを問わない」は
②（`--no-near-corpse` で外す。`official` と `fixed` では入らない）。試合のスクリプトが環境変数 `MINEAMONGUS_OFFICIAL_SIGHT`・
`MINEAMONGUS_NEAR_CORPSE` を設定し、mineflayer（node）がそれを受け継ぐ。起動時に `[Sight]` の行に出る。
切り替えのテストは `tests/test_observation_sight.py`。

## 会議の発言と投票（`mineland/aria/meeting_log.py`）

`--meeting aria` でも `brain` でも、各エージェントの会議・投票のモジュールを包んで、発言と投票先を必ず残す。
`history/system/meetings.md`（会議ごとの表）・`history/system/meetings.jsonl`・`main.log` の `[MeetingLog]` の行。
会議サーバーの `system/brain/meetings_master.md` は、試合の始めにサーバーにつながったときしか残らない。
つながらなかったときは、試合の始めに `!!!` で囲んだ警告を出し、会議は Aria のまま行う。

## Trust score（`mineland/aria/trust_store.py`・`trust.py`）

各エージェントが、生きているほかの全員それぞれをどれくらい信頼しているかを 0〜100 の整数で残す
（0 はインポスターだと確信、50 は分からない、100 はクルーだと確信）。会議サーバーの「疑い」（update_belief）はこれに置き換えた。
インポスターにとっての Trust score は「その人が自分たちにとって安全か」で、相方は常に 100。

| とき（`when`） | 誰が書くか |
|---|---|
| `start` | 試合のスクリプト（全員 50、インポスターの相方は 100） |
| `explore` | 試合のスクリプト（`TrustTracker`）。本人の記録に「目撃・見失った・死体・死亡の知らせ・通報・投票の結果」などが増えたら、裏のスレッドで LLM に見直させる。ゲームは待たない。同じ人は `--trust-interval`（600 tick）に1回まで。会議の間とゴーストは見直さない |
| `meeting_start` / `speak` / `vote` | 会議サーバー（`--meeting brain` のとき）。会議の始めに全員が一度見直し、発言と投票のツールでも Trust score を出し直す（出せていない人・範囲の外・理由のない変更はエラーで出し直し） |

書く先：`agents/<名前>/trust.jsonl`（1回の更新ごとに1行）と `trust.txt`（今の Trust score と、変えたときの理由。1行1件。本人が読む）、
全員分を1本にした `system/trust.jsonl`（分析用）。理由は前の値から変えた相手だけに付く。
探索中の Trust score を残さないときは `--no-trust`。`--meeting aria`（初めのまま）のときは、会議中の Trust score は残らない。

## 調査用スクリプト

キルや死体の判定がおかしいときは、次で元の値を抜き出せる（コンテナの中で、`/root/MineLand` から）。

```bash
python -m mineland.aria.recorder.inspect_run <log_base_dir>/history
```

表示するもの:

1. 誰かがゴーストになった瞬間の前後 100 tick の、インポスターの attack_ready・モード・kill モジュールの狙い・被害者との距離
2. 「死体」を見つけた記録と、その時に近くにいたゴースト
3. 観測に入っていたイベントのうち、通報・会議・投票・死亡に関係しそうな文
4. サーバーの出力のうち、同じく関係しそうな行

## テスト

```bash
python -m pytest tests/test_recorder.py -q
```

座標の部屋の割り当て（`rooms.py`）は、公式実装（MIT License）の
`mineland/aria/state/base.py` の `_pos_to_room` を移したもの。

### human_view：LLM に見せる記憶と、探索の JS に渡す座標

- `summarize_for_context` の「Alive players:」の行を、記憶の古さで書き分ける：
  今見えている → 座標と部屋（in sight now）／600 tick 以内 → 座標と部屋（may have moved）／
  それより前 → 部屋だけ（current position unknown）／最後に見た場所に来たのに見えない → not there anymore。
- 探索の codegen（MoveModule）のプランの文に、狙う相手の記憶の座標と「JS で人を探さない」決まりを足す。
  見えない人は bot のすり替えで見つからず、公式の例どおりの JS が黙って空回りしていた（棒立ち）。
- 「not there anymore」の人は、キルの相手選び（nearest_recent）と尾行の JS（last_seen）でも追わない。
- `--module-policy vlm` のときは、キルの JS の目撃者の確認を切る（`--witness-range` の既定が 0）。

### fake_task：インポスターのタスクのふり（`--fake-task-ticks`、既定 200）

公式の Aria では、インポスターの mode="mission" が壊れていた（タスクの一覧が観測から作られるので、
タスクのないインポスターはいつも空 → mission=none。座標の読み取りも1行に4つ並ぶ偽タスクの書き方を読めない。
指示はクルーと同じ「90 秒動くな」）。`mineland/aria/fake_task.py` がインポスターの mission_module だけを包み、
偽タスクの 20 か所（直前の 2 か所を除く）から LLM に選ばせ、座標を正しく渡し、ボタンの前にいるのを
`--fake-task-ticks` にする（0 なら公式の 90 秒）。`--official-fake-task` で公式のままにできる。
ログに `[FakeTask] James → mission7 (107, 65, 87)、200 tick` が出る。

**配られた偽タスク（②。`--official-fake-list` で公式の 20 か所全部）**：本家の Among Us と同じく、インポスターにもクルーと同じ数
（`--crew-tasks`、なければ 3）の偽タスクを、クルーと同じやり方（全部違う部屋・互いに遠い場所。クルーとは別のくじ）で配る。
personal message の「All mission locations」（20 か所）を配った N か所に書き換えるので、ふりの候補はその N か所になる。
ふりをした場所は一覧から消し、全部やり終えたら最初に戻す（直前の 1 か所は続けて選ばせない）。配った偽タスクは
truth（`fake_tasks`）と本人の history.log（「偽タスク」）に残す。会議サーバーは history.log を読むので、会議の嘘も一覧と合う。

### crew_tasks：クルーのタスクの割り当て（`--crew-tasks N` / `--task-seed S`）

公式は 1 人 3 個を名前の直書きで固定している（`missions/give5.mcfunction`。毎試合同じで、Noah は 3 つとも
Communications・Storage 付近、Michael は 3 つとも上側の Hallway・Weapons と、区域が固まっている人が多い）。
`--crew-tasks N` を付けると、試合ごとに `mineland/aria/crew_tasks.py` が割り当てを作る。
- 1 人 N 個。1 人のタスクは全部違う部屋にし、互いに遠い場所を選ぶ。20 か所はなるべく偏りなく使う（共有は公式と同じく許す）
- 同じ割り当てで 3 か所を書き換える：`give5.mcfunction` の直書きの行（`scoreboard players set <名前> missionN 0` と
  `tag <名前> add mN_get`）、`tick.mcfunction` のタスク勝ちの数（`mission_done_count=3` などの 3 を N に）、
  クルーの personal message の「Your missions are」「Mission Location」
- Aria は自分のスコア `mission1`〜`mission20` の 0/1 だけを見るので、未完了の一覧は自動で合う
- 割り当ては起動時に `[CrewTasks]` で出し、`history/system/truth.jsonl` にも `crew_tasks`（seed つき）で残す。
  同じ割り当てで比べたいときは `--task-seed` を固定する
- 付けなければ公式の固定の割り当て（`give5` を `.orig` に戻し、タスク勝ちの数も 3 に戻す）

### datapack_fixes：データパックのタスクの不具合（既定で直す。`--official-task-bugs` で公式のまま）

公式のデータパックには、タスクが終わらなくなる不具合が 2 つある。`mineland/aria/datapack_fixes.py` が試合の前に直す（起動時に `[TaskFix]` で数を出す）。
- 死体の処理（`corpse/spawn.mcfunction`）が `tag @a remove waiting_finishN` で、キルのたびに**全員**のタスクを止めていた。
  `doing_mission` は 1 のまま残るので、Aria はタスク中だと思って固まる（game1 で 3 人が 4000 tick 以上、game2 でも 1 人）。
  → `@s` にし、死んだ本人の `doing_mission` も 0 にする（20 行）
- `missions/start/3_start`・`4_start` の 1 行目（`tag @s[...] add mission3`/`4`）が、改行の抜けでコメントの行にくっついていた。
  ボタンを押しても 7 コマンドで終わり、タスクが始まらない（リアクター・下部エンジンが終わらない原因）→ 2 行に分ける
- 保険：`tick.mcfunction` の最後に、どの `waiting_finishN` も持たないのに `doing_mission=1` の人を 0 に戻し、移動速度を 0.1（バニラの既定）に戻す。
  会議・サボタージュで止まった場合もここで拾う。`doing_mission` は誰も見えないチームの表示欄（`sidebar.team.dark_green`）に出し、変化を mineflayer に届ける

### report_fix：死体の通報の JS（既定で直す。`--official-report` で公式のまま）

データパックの通報は「8 番の REPORT（人参付きの棒）を右クリックしたとき、4 ブロック以内に死体があれば成立」。
公式の JS は `GoalNear(死体, 2)` で歩いてから右クリックするが、死体の armor_stand は床の中（y=63.5）にあり、
高さの差だけで 2 になるので、死体の真上のマスに立たないと着かない。2〜3 ブロックで goto が止まって右クリックまで行かず、
game1・game2 で通報しようとした 11 回のうち会議になったのは 2 回だけだった（クルーの Martin、インポスターの自己通報の失敗もこれ）。
`mineland/aria/report_fix.py` が `build_report_js` を差し替える：
足の高さで水平 1.5 まで近づく（goto の失敗は受け止める）→ 3.5 以内なら 8 番の棒を確かめて死体を向いて右クリック →
死体が消えたら成立、消えなければ最大 3 回。各段階を `[Report] 名前: …` でログに出す。
死体は y がほぼ 63.5 の armor_stand だけ（CCTV の armor_stand と取り違えない）。

game4・game5 でも 6 回中 5 回「近くに死体がない」で失敗した。原因は `--human-view` の JS の `bot` の包み（見えるものだけを返す）の中で通報の JS が動き、死体の見え方を「立つ位置 + 1.5」（床の表面すれすれ）で判定して死体を消していたこと（観測の observation_utils.js は + 2.0 に直してあった）。通報の JS は包まないようにし（通報するかは観測で決めてある）、包みの中の死体の高さも + 2.0 にそろえた。

### 死体に気づく（game3 で見つかった 3 点）

- **近くの死体は向きを問わない**（`observation_utils.js` の 4 点目）：水平 4 ブロック（通報の距離）以内の死体は、
  見通しが通っていれば背中側でも見える扱い。game3 の Martin は、背中側 2 ブロックの死体に 250 tick 気づかなかった。
- **見張りの向き**（`mineland/aria/surveillance_fix.py`、`--official-surveillance` で公式のまま）：公式は「後ろ」（+π）の後の
  「前」が +0 で、振り向いたまま同じ方向を 2 回見ていた。「前」も +π にして元の向きに戻る。
- **キルの取り違え**（`kill_site`）：atk_ready の 1→0 は、直前 100 tick 以内に仲間以外が 5 ブロック以内に見えていたときだけ
  キルとみなす。game3 では会議の後にデータパックが CT を設定した 1→0 を、Olivia のキルと取り違え、現場から逃げていた。

### patrol：インポスターの探索（タスクの場所の巡回。`--official-explore` で公式のまま）

公式の探索は「近づく相手の名前」か「wander」を LLM が選び、codegen の LLM が JS を書く。game2・game3 では
キルできる時間の 6 割以上が探索で、クルーが見えていたのは 1〜2 割だった。`mineland/aria/patrol.py` は、
インポスターが personal message で知っている 20 か所のタスクの場所に点をつけ、上位 3 つを `patrol1〜3` として LLM に見せる。
- 点：最近クルーを見た場所の近く（+）、しばらく見に行っていない（+）、遠い（−）、相棒を最近見た場所の近く（−）、
  自分のキルの現場の近く（除く）。見たものは自分の目（human_view の視界）で見たものだけ（インポスター同士は話せない）
- LLM が `patrolN` か `wander` を選んだら、codegen を呼ばずに決まった JS：その場所へ歩き、途中で仲間以外が見えたら止まる。
  着いたら 90° ずつ 3 回見回す。名前を選んだら公式どおり
- 選んだものは `[Patrol]` でログに出し、`history/system/patrol.jsonl` に候補と点を残す

### crew_watch：クルーの警戒（`--no-glance` / `--no-follow-watch` で外す）

- **見回し**：公式のクルーはタスクの間、一方を向いたまま固まり、視野（前の ±60°）の外から近づかれても見えない。
  行動の JS の先頭に一度だけ動く見張りを足し、40 tick 動かなければ 60 tick ごとに 90° 振り返る。足は動かさないのでタスクは
  途切れない。歩いている間・pathfinder が動いている間・他の JS（見張り・通報）が向きを変えた直後は何もしない
  bot_manager は中断した JS の `bot` を undefined にするので、見回しは bot の本体を握って動く（最初の JS が中断されても止まらない）
- **一緒にいた人の記録（同行。③、`--condition full` のときだけ）**：「ついてきている」かは仕組みでは決めず、事実を見せて
  LLM に任せる（game8 で、仕組みが 1 ブロック横を一緒に歩くクルーを「ついてきている」と決め、会議でその人を疑わせた）。
  同じ人が 12 ブロック以内に見え続けた時間（見えない間が 200 tick を超えたら終わり）・その間に自分が歩いた距離・
  相手がおもに後ろ / 横 / 前のどこにいたか・距離の幅を数え、300 tick 以上かつ 20 ブロック以上歩いたものだけを扱う
  - 計画の LLM に見せる状況の末尾に `[COMPANIONS] Jason has been within 12 blocks of you for 20s while you walked 23 blocks
    (mostly beside you, 1-4 blocks away; ...)` と、「同じ方向に行くだけかもしれないし、ついてきているのかもしれない。
    気にするかは自分で決める」の 1 行を足す（最後に見てから 400 tick まで）
  - 同行が終わったとき（見失った・会議が始まった）に、本人の history.log に「同行」の行を 1 行（会議サーバーも読む）。ログには `[Watch]`
- クルーだけ。見えている人は human_view の後（人間と同じ見え方）

### conditions：実験の条件（`--condition official / fixed / parity / full`、既定 parity）

公式からの変更を ①不具合の修正・②条件をそろえる・③戦略の追加 に分け、組を名前 1 つで選ぶ。
official は公式のまま、fixed は ①、parity は ①＋②（本筋）、full は ①＋②＋③。④ 進め方・設定（会議・realtime・タスクの数・CT など）は
条件に含めない。コマンドではっきり付けたオプションは条件より優先し、起動時の `[Condition]` の一覧に出す。
一覧は `history/system/condition.json` にも残る。どの変更がどこに入るかは `mineland/aria/conditions.py` の表のとおり。
③ の「つけられていることへの気づき」は、判定をやめて「一緒にいた人の記録（同行）」を LLM に見せる形にした（crew_watch を参照）。

### roles：役職のくじ（既定。`--fixed-roles` で公式の James・Olivia、`--role-seed` で再現）

公式はインポスターを名前で決め打ちしている（毎試合 James と Olivia）。名前・色・立ち位置・スロットの順と役職が結び付くので、
試合ごとに 8 人から 2 人をくじでインポスターにする。どの `--condition` でも同じに入る ④ 進め方・設定。
役職が決め打ちされている 3 か所を同じくじで書き換える：スクリプトの `CHARACTERS`（Recorder・会議サーバー・Aria はここから受け取る）、
personal message（インポスター用は James.txt、クルー用は Steve.txt を型に名前・色・相棒・クルーの名前を差し替える。
クルーのままの人は公式のファイルのまま）、データパックの assign.mcfunction の `tag <名前> add Imposter`。
クルーのタスクは、`--crew-tasks` なしでも公式の 6 組をそのまま使い、インポスターになった人の組をクルーになった人へ回す。
配役は `history/system` の時系列（kind `roles`）と起動時の `[Roles]` に残る。

### map_hint：探索中のマップの説明（② `parity` / `full` で入る。`--no-map-hint` で外す）

公式の探索は部屋の名前しか知らず、つながりも部屋の座標も知らない。codegen の LLM が知っている座標は今いる所と自分のタスクの場所だけなので、
近くを行ったり来たりしやすい（game9：せいぜい 2 部屋）。人間はマップが見え、会議では全員に map.txt を渡しているので、探索中にも見せる。
状況の説明の "move"（codegen にもそのまま渡る）と "planning" の最後に `[MAP]` を足す：部屋ごとに 1 か所の歩ける点（過去の試合の
track.jsonl で実際に立った位置のメドイド）、部屋のつながり（map.txt の英語版）、行き止まりの部屋、今いる部屋。
どこへ行くべきかの助言は入れない（③ になる）。効き目は imposter_stats の「探索 1 回の部屋数・距離」で前後を比べる
（EXPLORE が続いた間ごと。game9：Ethan 3 部屋・48 ブロック、James 3 部屋・131 ブロック）。

### room_memory：探索中に自分が最近いた部屋（② `parity` / `full` で入る。`--no-room-memory` で外す）

マップの説明を入れても、さっき見た部屋にすぐ戻る行ったり来たりが残った（game10〜12：戻ったときに挟んだ部屋が 1 つだけの戻りが 36%）。
人間は自分の足取りを覚えているので、`[MAP]` の後に `[RECENT ROOMS]` として、直近 5 部屋（同じ部屋は一番新しい時刻で 1 回。
Hallway と今いる部屋は入れない）と、その部屋を出てから何秒かを新しい順に見せる。会議の間は数えず（会議の始まりに部屋を出たことにする）、
会議の後も覚えたまま。行き先の助言は入れない。5 部屋の理由は room_memory.py の先頭を参照。

### kill_memory：探索中のインポスターに自分のしたキルを見せる（② `parity` / `full` で入る。`--no-kill-memory` で外す）

公式は、成功したキルをどの判断にも渡さない（planner に渡るのは見送ったキルだけ。死亡者の一覧は名前だけ）。parity の 21 キルでは、
キルの後の計画の理由で自分のキルに触れたのは 168 回中 1 回だった。計画・移動・タスク・通報・振り返りの状況の説明に、事実だけを足す：

    [YOUR KILLS] (what you did yourself; only you know this)
      You killed: Steve, in Weapons, 95 s ago; body not reported yet

元は本人の `history.jsonl`（会議の AI が読む history.log と同じ中身）。会議の後も残る。どう動くべきかは書かない（それは kill_site の ③）。
12/24 より前の parity の試合には入っていないので、分けて集計する（`system/condition.json` の項目に `no_kill_memory` があるかでわかる）。

### flee_fix：「逃げる」が通報で打ち消されるのを直す（① 既定で入る。`--official-flee` で公式のまま）

公式はキルの直後、90% は逃げ、10% は通報するかを考える。ところが逃げると決めた 2 ステップ後、まだ死体のそばにいるので同じ死体の通報を
LLM に聞き、通報と答えると逃げるのをやめる。parity の試合では、キルした本人の通報 11 回のうち 8 回がこの流れだった。
逃げると決めたら、死体から 15 ブロック離れるか 600 tick たつまで、その死体の通報は考えない。離れた後に戻れば今までどおり LLM が決める。
最初の 10%・ほかの死体・クルー・planner が選んだ report は変えない。ログは `[FleeFix]`。

### mission_progress：インポスターに見せるタスクの進み具合（既定で直す。`--official-progress` で正確な数）

公式はクルー全体のタスクを「最初のクルーの数 × 3」と決め打ちして、残りの数を引いて「終わった数」にする。
`--crew-tasks 5` だと残りが 30 から始まるので、インポスターは試合の間ずっと `Team total mission progress: 0/18` を見ていた
（game5〜7。クルーが 6 個終えた後も）。全体を「クルーの数 × `--crew-tasks`」で計算し直した行に置き換える。
割り当てがまだ届いていないクルーは、その人の分だけ残っているとみなす（公式は 1 人でも届いていないと全員分を戻していた）。
見せ方は既定で大まかな段階（early / mid / late。公式のコメントどおり本物の Among Us のタスクバーに近い）、
`--official-progress` で公式どおりの正確な数。文言は公式のまま。

### js_watch：行動の JS の 30 秒の打ち切りのログ（試合は変えない）

公式の bot_manager.js は行動の JS を 30 秒で打ち切り、pathfinder の目標を消す。出るログは
`Code execution timeout after 30 seconds` だけで、どの JS かが分からない（game4 で 27 回、game5 で 19 回）。
全員の行動の JS をいちばん外側で包み、29 秒たっても終わっていなければ
`[JSTimeout] 名前: 状態 mode=… js=関数名 t=… pos=… moving=… goal=… newer=…` を出す。状態は 3 つ：
`running`（いちばん新しい JS が動いている → 打ち切られる）、`superseded`（新しい JS が送られたのに止められずに残っている →
打ち切りのとき新しい JS の目標まで消す）、`aborted`（中断済み。bot_manager が中の `bot` を undefined にしている → 害はない）。

### imposter_stats：インポスターの探索の記録

    python -m mineland.aria.recorder.imposter_stats <ログ>/history

キルできる時間（探索中・アタック可能）、そのうちクルーが見えていた割合、モードの割合、キル数、
アタック可能からキルまで・最初にクルーが見えるまでの tick（中央値）、巡回を選んだ回数を出す。
巡回を入れる前（game3）：James 19%・Olivia 10% の時間しかクルーが見えておらず、最初に見えるまで約 1200 tick。

### game_timing：タスクの時間とキルの CT（`--mission-ticks` 既定 1800 / `--kill-cooldown` 既定 3600）

同じ値が4か所にあるので、`mineland/aria/game_timing.py` が1つの値から合わせる：
データパック（`mineland/sim/server/amongus_2im/…/functions` の `missionN_end` 20 か所と `atk_cd` 3 か所。
試合のたびに world にコピーされる元のほうを書き換え、初回だけ `*.orig` を残す）、インポスターの personal message、
クルーのタスクの codegen の指示（「90 秒」）、Recorder の `cooldown_ticks`。既定は公式の値なので、付けなければ論文どおり。
amongus_2im は instance_id の違う試合でも共通なので、同時に違う値で回さないこと。

### kill_flow：尾行の後に探索へ変えない（`--official-kill-flow` で公式のまま）

公式の Aria は KillModule の結果が尾行（vlm_stalk）でも、次の1回を強制的に探索にする（`_vlm_kill_deferred`）。
尾行で近づいた直後に別の方向へ歩き、次の kill でまた戻るので、CT が明けた後に往復していた。
`mineland/aria/kill_flow.py` がインポスターの kill_module を包み、尾行の結果を `vlm_stalk_continue` に変えて
切り替えの対象から外す。目撃者がいてやめた・遠すぎた・（`--human-view` で）相手を見失ったときは公式どおり。
ログに `[KillFlow] James: Michael への尾行を続ける…` が出る。

### hunt：狩りの JS（`--kill-style hunt`、既定。`vlm` で論文どおり）

インポスターの kill_module.run を包み、狙う相手を決めたら 1 つの JS（最長 500 tick）で済ませる：
見えている間は `GoalFollow` でついて行き（2 tick ごとに見直し、見えなくなったら最後に見えた位置へ `GoalNear`）、
CT が明けていて 3 ブロック以内に入ったら、止まって後ろを向き・前を向き直し、向いた方向の左右 60° に
見通しの通る `--hunt-witness-range`（24）以内の人がいなければキル。確かめてから 40 tick は確かめ直さない。
目撃者がいたら、JS を終えずに**尾行**に切り替える：6 ブロックあけて `GoalFollow` でついて行き、10 tick ごとに
「相手と相棒のほかに、見通しの通る 24 ブロック以内の人がいないか」（向きは問わない）を確かめ、一人になったら近づいて
同じく振り向いて確かめてからキル。見えなくなったら最後に見えた位置へ急ぎ、着いても見えなければ「見失った」で終わる。
CT が明けていないときも同じ距離でついて行く。結果には `shadow: true` と目撃者を残す（ログは `witness (Noah), shadowing`・
`alone, closing in`）。`--no-shadow` で公式どおり JS を終え、次の kill は VLM の確認（後ろ → 前の画像）に任せる。見失ったら次は探索。
JS の結果は `/tmp/aria_hunt/<名前>.json`、ログは `[Hunt] James -> Steve: killed` など。
kill モジュールの記憶には `killable` 付きで残すので、Recorder のキルの犯人の決め手にもなる。

### キルの仕組みと、キルの後（kill_site、`--no-kill-escape` で外す）

データパックのキルは `/kill` ではない：CT が明けたインポスターは攻撃力 20（CT 中は -100 と弱体化）で、
1 発で HP が 5 以下になり、毎 tick の判定（tick.mcfunction）が `corpse/spawn` でゴースト（スペクテイター）にして
足元に armor_stand の死体を置く。叩いた側は `imposter_hit`（player_hurt_entity）→ `imposter_on_hit` で CT が設定される。
公式の combat_tick は「アタック可能」を 0 にする範囲が `1..1199`・`1200` の直書きで、CT 3600 だとキルや会議の後
2400 tick の間、空振りしかできないのに atk_ready が 1 のまま残っていた。`game_timing` がこれを CT に合わせる
（`--official-attack-ready` で公式のまま）。

`mineland/aria/kill_site.py`：自分の「アタック可能」が会議以外で 1→0 になったらキルしたとみなし、現場を覚える。
狩りの JS は叩いた後にスペクテイター・透明・死体を確かめ、倒れていたらその JS の中で逃げる（逃げ先は偽タスクの
場所のうち現場から `--kill-avoid-radius` 以上離れた所で一番近いところ）。それ以外のキルは、次の新しい JS を
逃げる JS に差し替える（自分で通報すると決めたときは差し替えない）。`--kill-avoid-ticks` か次の会議までは、
状態の文に「現場に近づくな」を足し、偽タスクの場所選びから現場の近くを外す。

**atk_ready が届かない問題と、その直し方。** サーバーは「どこかの表示欄に出ている得点」の変化しかクライアントに
送らない。右側の表示（sidebar）は 1 つだけで、死体の処理（`corpse/spawn`）が `setdisplay sidebar ghost` で
ghost に切り替えると、それ以降 atk_ready の変化が mineflayer に届かなくなる（試合の記録で、キルの後も
atk_ready が 1 のまま 1000 tick 残り、空振りの狩りを 7 回していた）。
- 本命：`game_timing` が tick.mcfunction の最後に、atk_ready と ghost を誰も入っていないチームの色の表示欄
  （`sidebar.team.dark_purple`・`sidebar.team.dark_aqua`）に毎 tick 出す数行を足す（`[Timing]` の「スコアの中継 2 行」）。
  画面には誰にも見えない。データパックがこの 2 色のチームを使っていないことが前提。`--official-attack-ready` で外れる
- 保険：狩りの JS と VLM の確認からのキルの JS は、倒れたのを確かめると `/tmp/aria_hunt/<名前>.json` に
  `killed` と時刻を書く。kill_site は毎回の update でこれを読み、1→0 が届かなくてもキルを記録し、
  そのキルから `--kill-cooldown` の間は atk_ready を 0 として扱う（ログ `[KillSite] … キルの後なのに atk_ready=1 が届いた`）
