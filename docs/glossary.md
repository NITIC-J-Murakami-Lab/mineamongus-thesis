# 用語集（Glossary）

表と資料の用語は英語でそろえる。説明文は日本語のまま。

**エージェントに見せるプロンプトの言葉は日本語のまま**（「信頼度」「話したい度合い」など）。文面を変えると会議のふるまいも変わり得るので、
実験の条件をそろえるため変えない。資料の中でプロンプトを引用している所（「…」やコードの囲みの中）も、実際の文面のまま残している。

コードの中の名前は、もとから英語（右の列）。

## 会議の仕組み

| 用語 | 意味 | コードでの名前 |
|---|---|---|
| Trust score | 各エージェントの、ほかのプレイヤーそれぞれへの信頼の度合い（0〜100）。クルーにとっては「味方だと信じられるか」、インポスターにとっては「自分たちにとって安全か」（相方は常に 100）。本人にしか見えない | `trust`・`reasons` |
| Bid | いま自分から話したい度合い（0〜10）。新しい発言が出るたびに、ツールなしの呼び出しで全員に聞く | `want`・`bid` |
| Free floor | 決まった発言順のない会議。誰でも好きなときに話せる（本番の設定） | `floor="free"` |
| Bid floor | 話したい人が手を挙げ、Bid の高い人から順に話す会議 | `floor="bid"` |
| Last call | 誰も手を挙げなくなったとき、議論を終える前にもう一度だけ Bid を聞くこと | `last_call` |
| Action log | エージェントが読む、自分の行動と目撃の記録（`history.log`） | `history` |
| Recorder | 探索中の観測から Action log を作る仕組み（`mineland/aria/recorder/`） | `recorder` |
| Meeting replay | 実戦の試合のログから会議だけを作り直して、もう一度回すこと（`brain/replay_meeting.py`） | `replay_meeting` |

## 試合の成績（`mineland/aria/batch.py` の表）

| 用語 | 意味 |
|---|---|
| Imposter win rate | インポスターが勝った試合の割合 |
| Correct ejection rate | 追放された人のうち、インポスターだった割合 |
| Mis-ejection rate | 追放された人のうち、クルーだった割合（誤追放） |
| Crew hit rate | クルーの票のうち、インポスターに入った割合 |
| Crew skip rate | クルーの票のうち、スキップの割合 |
| Win type | 勝ち方（キル・時間切れ / タスク / 追放（vote）） |
| Self-report rate | 通報のうち、インポスターが自分で通報した割合 |
| pt | 割合の差（パーセントポイント） |

## 会議の数字（Meeting replay の `summary.md`・`compare.md`）

| 用語 | 意味 |
|---|---|
| Actual／Replay *n* | 実際の会議／リプレイの *n* 回目 |
| Runs | 回した回数 |
| Imposter ejected／Crew ejected／No ejection | インポスターが追放された／クルーが追放された／誰も追放されなかった回数 |
| Top vote share | 一番票を集めた人（スキップを含む）の得票の割合 |
| Vote spread | 票が分かれた先の数（スキップを含む） |
| Crew hits | インポスターに入ったクルーの票の数／クルーの票の数 |
| Speeches | 発言の数 |
| Accusation | 誰かを怪しい・おかしいと言うか、Vote declaration のある発言。Accusers はそれを言った人数 |
| Inquiry | 誰かに説明・確認を求める発言 |
| Vote declaration | 「X に投票する」「投票先は X」のように、投票先を言う発言。Declarers は宣言した人数 |
| Declaration hit rate | クルーが最後に宣言した相手がインポスターだった割合 |
| First declaration | 議論で最初に出た Vote declaration（誰が・誰に）。hit／miss は相手がインポスターだったか |
| Silent crew | 一度も発言しなかったクルーの人数 |
| Emotion (crew / imposter) | 感情の言葉（怖い・許せない・焦る など。`FEELING_WORDS`）が入った発言の数。言葉で拾う粗い数え方で、本心か演技かは分からない |

Accusation・Inquiry・Vote declaration は、言葉で拾う粗い数え方（`brain/replay_meeting.py` の `classify_speech`）。
どれも、ほかのプレイヤーの名前が入っている発言だけを数える。
