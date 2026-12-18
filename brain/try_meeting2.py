"""try_meeting.py — 複数の Deep Agent で会議を回すお試し

Steve（クルー）と James（インポスター）の2人を LLM にし、
Olivia・Martin・Michael は台本どおりに発言させる。

使い方（deepagents 環境で）:
    python try_meeting.py                  # 偽物モデル（APIなし。流れの確認用）
    python try_meeting.py --real           # Groq の gpt-oss-120b（GROQ_API_KEY が必要）
    python try_meeting.py --real --provider gemini     # Gemini（GEMINI_API_KEY が必要。pip install langchain-google-genai）
    python try_meeting.py --real --rounds 2            # 2周目は LLM の2人だけが続けて話す
    python try_meeting.py --real --effort high         # 推論の量を変える
    python try_meeting.py --real --rounds 2 --keep-history --notify   # 前のターンを覚えていて、会議の流れも聞いている
    python try_meeting.py --cast all --order imposters-late --reporter-first --seed 1   # 発言順を変える
    python try_meeting.py --fake-429 2                 # 偽物のモデルで 429 を2回起こし、やり直しの処理を確かめる
    python try_meeting.py --real --reason-first        # 投票で理由を先に書かせる（初期設定は投票先が先）
    python try_meeting.py --no-vote                    # 投票をせず、議論だけで終える
    python try_meeting.py --real --vote-anytime        # 議論の途中でも投票できる（全員が投票したら議論を打ち切る）
    python try_meeting.py --real --debrief             # 投票のあと、ネタバラシして各自に振り返りを答えさせる
    python try_meeting.py --real --debrief --debrief-truth   # 振り返りで正解の時系列（truth.md）も見せる
    python try_meeting.py --real --cast all --human Steve    # Steve の番だけ、人間がキーボードから参加する
    python try_meeting.py --real --cast all --crew-style tips --imposter-style tips --debrief --learn
                                                       # 振り返りのあと、コーチ役の LLM が tips の6項目を書き直す

tips の自己学習（--learn）:
    tips（クルーの「調査の進め方」、インポスターの「嘘のつき方」。各6項目）は --tips-dir のフォルダ
    （初期設定 tips/）の crewmate.json / imposter.json に置き、試合のたびに最新の版を読み込む（なければ初期の6項目）。
    --learn のときは、振り返りのあと役職ごとにコーチ役の LLM を1回呼び、その役職の全員の振り返りと結果を読ませて、
    revise_tips ツールで6項目を書き直させる。ちょうど6項目・1項目200字まで・プレイヤーの名前を含まないもの
    （答えの持ち越しを防ぐため）だけを受け付け、新しい版として履歴ごと保存する。
    tips を使っていない役職（--crew-style / --imposter-style が minimal）は書き直さない。
    --tips-version N で、履歴の中の古い版を使って回せる（そのときは --learn できない）。
    どの版で回し、何版に書き直したかは status.json の "tips" に残る。

人間の参加（--human 名前）:
    その人の番になると、新しい発言を表示して入力を待つ。最初の番では本人の /history.log も表示する。
    発言の番で使えるコマンド（それ以外の入力はそのまま発言になる）:
        /history                本人の行動と目撃の記録を表示
        /meetings               会議の記録を表示
        /belief 名前 0.0〜1.0 理由   評価を beliefs.jsonl に記録（LLM の update_belief と同じ）
        /vote 名前|skip 理由     議論中に投票する（--vote-anytime のときだけ）
        /pass                   このターンは発言しない
    投票の段階と振り返りの段階でも、質問に答える形で入力する。--cast all のときだけ使える。

投票:
    議論の最後に、生きている全員が1人ずつ vote ツールで投票する（speak は使えない）。
    票は全員が終わるまで誰にも見せない。集計して、誰が誰に入れたかと結果を meetings_master.md に書く（理由は書かない）。
    no_vote（vote を使わなかった）は数えない。skip が最多のときと、最多票が同数のときは誰も追放されない。
    理由、内心（beliefs.jsonl で一番疑っている相手）との一致、勝敗の状況は status.json の "vote" に残る。
    --vote-anytime のときは、議論の途中でも vote を使える（1回だけ、変更不可）。「〇〇が投票した」だけが全員に伝わる。
    LLM のプレイヤーが全員投票したら、最後に投票した人のそのターンの発言までは全員に届け、そこで議論を打ち切る。
    議論中に投票しなかった人だけが、投票の段階で投票する。
    いつ投票したかは各票の "when"（「2周目」「投票」など）に残る。

振り返り（--debrief）:
    投票の集計のあと、全員の役職・今回の被害者の犯人（KILLS）・誰が誰に投票したか・結果をネタバラシし
    （--debrief-truth なら正解の時系列も）、今回の会議だけを振り返らせる。前の会議のキルは明かさない。
    LLM のプレイヤー全員に debrief ツールで振り返りを答えさせる。答えは決まった項目（クルーとインポスターで別）で、
    あとで数えられるように選択肢の項目もある。--keep-history なら、会議中に考えていたことも覚えたまま答える。
    回答は demo_meeting/debrief/<名前>.json と status.json の "debrief" に残る。
    ※ 振り返りは答えを知ったあとの「本人の言い分」。会議中の beliefs.jsonl や票と突き合わせて使う。

429（上限超え）のとき:
    1. 待ち時間が60秒以内なら、Groq の SDK が自動で待って再試行する（max_retries=6）
    2. それでもだめなら、そのターンで書いた評価やメモを巻き戻し、待ってからターンを最初からやり直す（--retries 回まで）
    3. 待ち時間が --max-wait 秒を超える（1日の上限など）か、やり直しを使い切ったら、この回を打ち切る。
       偽の発言は記録せず、status.json に complete: false を残す（終了コード 2）

速さの改善（初期設定はすべて有効）:
    --harness lean          deepagents の標準のツールのうち、削除・コマンド実行・サブエージェント・ToDo を外し、
                            ls / read_file / grep / glob / write_file / edit_file と自作のツールだけを渡す（プロンプトが短くなる）。
                            --harness deep で以前の create_deep_agent に戻す
    発言・投票・振り返り・tips の書き直しを済ませたら、そのターンをすぐ終える（締めの LLM 呼び出しを省く）。--no-end-turn で切る
    --parallel N            投票と振り返りを N 人ずつ同時に行う（票は集計まで誰にも見えないので、順番に意味はない）。1 なら順番に
    --keep-history のとき、前に読んだときから変わっていないファイルを読み直したら「変わっていない」とだけ返し、
                            増えただけなら増えた行だけを返す（会話に前の内容が残っているため）。--no-dedupe-reads で切る
    各ターンの所要時間・行動（発言・投票）までの時間・LLM 呼び出しごとの時間は、transcript と status.json の "timing" に残る

出力（毎回 demo_meeting/ を作り直す。--out で場所を変えられる）:
    demo_meeting/truth.md                正解の時系列（エージェントには見せない）
    demo_meeting/meetings_master.md      システムが書く会議の記録（正本）
    demo_meeting/agents/<名前>/          各エージェントのフォルダ（本人にはこれが "/" に見える）
    demo_meeting/transcript.txt          画面に出した内容の全文
    demo_meeting/status.json             最後まで回ったか（complete）、429 の回数と種類、投票、振り返り
    demo_meeting/debrief/<名前>.json     振り返りの回答（--debrief のとき）
"""

import argparse
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import random
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

from core import (
    DEBRIEF_RULE, DEFAULT_TIPS, FACT_FILES_DENY, CrewDebrief, ImposterDebrief, MAP_MD, MAP_NOTE, N_TIPS, SPEAK_RULE, TIP_MAX_CHARS, TIPS_HEAD,
    FLOOR_RULE, VOTE_ANYTIME_RULE, VOTE_RULE, FloorRules, TurnBook, TurnTimer, ask_bid, bid_messages, build_agent,
    choose_speaker, load_tips_file, make_real_model, render_tips, tips_path,
)
from core import belief_notes as core_belief_notes
from core import crew_prompt as core_crew_prompt
from core import game_state_text as core_game_state_text
from core import imposter_prompt as core_imposter_prompt
from core import make_debrief as core_make_debrief
from core import make_end_turn as core_make_end_turn
from core import make_read_cache as core_make_read_cache
from core import make_revise_tips as core_make_revise_tips
from core import make_speak as core_make_speak
from core import make_update_belief as core_make_update_belief
from core import make_vote as core_make_vote
from core import save_tips as core_save_tips
from core import is_overloaded as _is_overloaded
from core import is_rate_limit as _is_rate_limit
from core import is_recursion as _is_recursion
from core import wait_seconds as _wait_seconds
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool, tool
from pydantic import BaseModel, Field, create_model

ROOT = Path(__file__).resolve().parent / "demo_meeting"

PLAYERS = ["James", "Steve", "Jason", "Michael", "Olivia", "Noah", "Ethan", "Martin"]
MEETING_TICK = 4800
DEAD = "Noah"  # 今回の会議の被害者
REPORTER = "Olivia"
BODY_ROOM = "Electrical"
MEETING_NO = 1  # 何回目の会議か
DEAD_ALL = ["Noah"]  # これまでに死んだ人（今回の被害者を含む）
EJECTED: dict[str, str] = {}  # これまでに追放された人 → 役職（例 {"Michael": "クルー"}）
PAST_MEETINGS_MD = ""  # 前の会議の記録（meetings.log の先頭に入る）

# ──────────────────────────────────────────────
# 1. 正解の時系列（神の視点）
#    own  : 本人の記録に残る1行
#    seen : {見た人: (tick, その人の記録に残る1行)}
#    各エージェントの history.log は、ここから「本人の行」と「見た行」だけを抜き出して作る。
#    本番で game.log から各自の記録を作る変換と同じ考え方。
# ──────────────────────────────────────────────
# マップのつながり（手書きの図より。Skeld と同じ構造。--map のとき /map.txt として全員に渡す）
TRUTH: list[dict[str, Any]] = [
    # ── 全員 ──
    dict(tick=0, actor="*", own="Cafeteria でスタート。全員そろっていた"),
    # ── Steve（クルー。担当: mission1 Cafeteria / 17 Weapons と Shields の間の Hallway / 9 Upper Engine と Lower Engine の間の Hallway）──
    dict(tick=100, actor="Steve", own="Cafeteria で mission1 を開始。近くに Martin と Ethan"),
    dict(tick=1900, actor="Steve", own="Cafeteria で mission1 を完了"),
    dict(tick=2050, actor="Steve", own="Weapons と Shields の間の Hallway（O2 の近く）で mission17 を開始"),
    dict(tick=3850, actor="Steve", own="mission17 を完了。Michael はまだ作業中",
         seen={"Michael": (3850, "Steve が mission17 を終えて、Shields の方へ行った")}),
    dict(tick=3900, actor="Steve", own="Shields を通過。誰もいなかった"),
    dict(tick=4000, actor="Steve", own="Storage に着いた。Noah と Ethan が作業していて、James が Cafeteria の方の Hallway へ出ていった"),
    dict(tick=4150, actor="Steve", own="Storage を出た。Noah はまだ作業中"),
    dict(tick=4250, actor="Steve", own="Storage と Lower Engine の間の Hallway から Electrical に寄った。誰もいなかった。死体もなかった"),
    dict(tick=4400, actor="Steve", own="Lower Engine を通過。Jason が作業していた",
         seen={"Jason": (4400, "Steve が Storage の方の Hallway から来て、Reactor の方へ通り過ぎた")}),
    dict(tick=4550, actor="Steve", own="Upper Engine と Lower Engine の間の Hallway（Reactor の近く）で mission9 を開始"),
    # ── James（インポスター。相方 Olivia）──
    dict(tick=600, actor="James", own="Olivia と一緒に Cafeteria から Storage の方の Hallway へ出た",
         seen={"Steve": (600, "James と Olivia が一緒に Cafeteria から Storage の方の Hallway へ出ていくのを見た")}),
    dict(tick=700, actor="James", own="Admin の前で Olivia と別れた"),
    dict(tick=800, actor="James", own="Admin で mission をするふりを始めた"),
    dict(tick=3600, actor="James", own="チャットに「Attack READY!」が出た。キルできるようになった"),
    dict(tick=3950, actor="James", own="Admin を出て Storage に入った。Noah と Ethan がタスクをしていた",
         seen={"Ethan": (3950, "James が Storage に入ってきた")}),
    dict(tick=4000, actor="James", own="Shields の方から Steve が入ってきたので、手を出さずに Cafeteria の方の Hallway へ出た",
         seen={"Ethan": (4000, "James が Storage を出て、Cafeteria の方の Hallway へ行った")}),
    dict(tick=4050, actor="James", own="Admin の前の Hallway で待った"),
    dict(tick=4250, actor="James", own="Storage に戻った。Steve と Ethan はいなくなっていて、Noah が一人だった"),
    dict(tick=4290, actor="James", own="Noah が Lower Engine の方の Hallway へ出たので、後をつけた"),
    dict(tick=4320, actor="James", own="Noah が Electrical に入ったところでキルした。目撃者はいなかった"),
    dict(tick=4330, actor="James", own="Storage、Cafeteria の順に戻った。誰にも会わなかった"),
    dict(tick=4550, actor="James", own="Medbay に入った。Olivia がいた",
         seen={"Olivia": (4550, "James が Medbay に入ってきた"),
               "Ethan": (4550, "Upper Engine の入口から、James が Cafeteria の方から来て Medbay に入るのを見た")}),
    # ── Olivia（インポスター。相方 James）──
    dict(tick=600, actor="Olivia", own="James と一緒に Cafeteria から Storage の方の Hallway へ出た"),
    dict(tick=700, actor="Olivia", own="Admin の前で James と別れ、Cafeteria に戻った"),
    dict(tick=900, actor="Olivia", own="Upper Engine と Lower Engine の間の Hallway（Reactor の近く）で mission9 をするふりを始めた"),
    dict(tick=2700, actor="Olivia", own="mission9 のふりをやめて、Upper Engine へ移動した"),
    dict(tick=3600, actor="Olivia", own="チャットに「Attack READY!」が出た。キルできるようになった"),
    dict(tick=3700, actor="Olivia", own="Medbay へ移動した。誰もいなかった"),
    dict(tick=4600, actor="Olivia", own="Medbay を出て、Cafeteria、Storage の順に移動した",
         seen={"James": (4600, "Olivia が Medbay を出て、Cafeteria の方へ行った"),
               "Ethan": (4600, "Olivia が Medbay から出て、Cafeteria の方へ行った")}),
    dict(tick=4780, actor="Olivia", own="Storage から Lower Engine の方の Hallway へ出て、Electrical をのぞいたら Noah の死体があった。近くには誰もいなかった。通報した"),
    # ── Martin（クルー。担当: mission2 Cafeteria / 7 Navigation / 19 Shields）──
    dict(tick=100, actor="Martin", own="Cafeteria で mission2 を開始。近くに Steve と Ethan"),
    dict(tick=1900, actor="Martin", own="mission2 を完了"),
    dict(tick=2050, actor="Martin", own="Weapons を通過。誰もいなかった"),
    dict(tick=2150, actor="Martin", own="Weapons と Shields の間の Hallway（O2 の近く）を通過。Steve と Michael がタスクをしていた",
         seen={"Steve": (2150, "Martin が通り過ぎて、Navigation の方へ行った"),
               "Michael": (2150, "Martin が通り過ぎて、Navigation の方へ行った")}),
    dict(tick=2300, actor="Martin", own="Navigation で mission7 を開始。誰もいなかった"),
    dict(tick=4100, actor="Martin", own="mission7 を完了"),
    dict(tick=4250, actor="Martin", own="Shields で mission19 を開始。誰もいなかった"),
    # ── Ethan（クルー。担当: mission2 Cafeteria / 18 Storage / 8 Upper Engine）──
    dict(tick=100, actor="Ethan", own="Cafeteria で mission2 を開始。近くに Steve と Martin"),
    dict(tick=1900, actor="Ethan", own="mission2 を完了"),
    dict(tick=2150, actor="Ethan", own="Cafeteria と Storage の間の Hallway を通過。誰もいなかった"),
    dict(tick=2250, actor="Ethan", own="Storage で mission18 を開始。誰もいなかった"),
    dict(tick=2450, actor="Noah", own=None,
         seen={"Ethan": (2450, "Noah が来て、Storage で mission11 を始めた")}),
    dict(tick=4000, actor="Steve", own=None,
         seen={"Ethan": (4000, "Steve が Shields の方から Storage に入ってきた")}),
    dict(tick=4050, actor="Ethan", own="mission18 を完了。Noah はまだ作業中。Steve もいた。Storage を出た"),
    dict(tick=4150, actor="Ethan", own="Cafeteria を通過。誰もいなかった"),
    dict(tick=4250, actor="Ethan", own="Cafeteria と Upper Engine の間の Hallway を通過。Medbay の中に Olivia がいるのが見えた"),
    dict(tick=4350, actor="Ethan", own="Upper Engine で mission8 を開始"),
    # ── Jason（クルー。担当: mission16 Weapons / 4 Lower Engine / 9 Upper Engine と Lower Engine の間の Hallway）──
    dict(tick=100, actor="Jason", own="Cafeteria を出て、Weapons へ向かった"),
    dict(tick=300, actor="Jason", own="Weapons で mission16 を開始。誰もいなかった"),
    dict(tick=2100, actor="Jason", own="mission16 を完了"),
    dict(tick=2200, actor="Jason", own="Cafeteria を通過。誰もいなかった"),
    dict(tick=2350, actor="Jason", own="Upper Engine を通過。誰もいなかった"),
    dict(tick=2500, actor="Jason", own="Upper Engine と Lower Engine の間の Hallway を通過。Reactor の近くで Olivia がタスクをしていた",
         seen={"Olivia": (2500, "Jason が Hallway を通り過ぎて、Lower Engine の方へ行った")}),
    dict(tick=2600, actor="Jason", own="Lower Engine で mission4 を開始。誰もいなかった"),
    dict(tick=4450, actor="Jason", own="mission4 を完了"),
    dict(tick=4650, actor="Jason", own="Upper Engine と Lower Engine の間の Hallway（Reactor の近く）で mission9 を開始。Steve が作業していた",
         seen={"Steve": (4650, "Jason が来て、同じ場所で mission9 を始めた")}),
    # ── Michael（クルー。担当: mission14 O2 の近くの Hallway / 17 同じ Hallway / 15 Weapons）──
    dict(tick=250, actor="Michael", own="Weapons と Shields の間の Hallway（O2 の近く）で mission14 を開始"),
    dict(tick=2050, actor="Michael", own="mission14 を完了"),
    dict(tick=2100, actor="Michael", own="同じ Hallway で mission17 を開始。Steve が作業していた",
         seen={"Steve": (2100, "Michael が来て、同じ場所で mission17 を始めた")}),
    dict(tick=3900, actor="Michael", own="mission17 を完了"),
    dict(tick=4050, actor="Michael", own="Weapons で mission15 を開始。誰もいなかった"),
    # ── 会議の開始（全員に残る）──
    dict(tick=MEETING_TICK, actor="*", own=f"会議が始まった（{REPORTER} が通報）"),
]

# 誰が誰をキルしたか（振り返りのネタバラシ用）。シナリオを変えたら、ここも書き換える
#   killer: キルした人 / victim: 被害者 / tick: 時刻 / room: 場所 / meeting: その死体で開かれた会議の番号
# ネタバラシで明かすのは、今回の会議の被害者（DEAD）の犯人だけ（前の会議のキルは明かさない）
# DEAD がここにないときは、TRUTH の「キルした」の行のうち DEAD の名前を含むものから探して注意を出す
# --debrief-truth で見せる正解の時系列は、この tick 以降だけにする（前の会議より前の出来事を見せないため。
# crunch のように2回目の会議を回すときは、1回目の会議が終わった tick を入れる）
REVEAL_FROM_TICK = 0

KILLS: list[dict[str, Any]] = [
    dict(killer="James", victim="Noah", tick=4320, room="Electrical", meeting=1),
]

# 台本どおりに話すプレイヤーの発言（--cast duo のとき。1周目だけ）
SCRIPTED = {
    "Olivia": "Electrical で Noah の死体を見つけた。Medbay から Cafeteria、Storage を通って Lower Engine の方へ行く途中で、Electrical をのぞいた。近くには誰もいなかった",
    "Martin": "Navigation でタスクをしてた。Cafeteria を出てから誰にも会ってない",
    "Michael": "O2 の近くの Hallway で Steve と一緒に mission17 をやってた。Steve は先に Shields の方へ出ていった",
}
# 発言の順番（通報者が最初）。--cast duo では Ethan と Jason は話さない
ORDER_ROUND1 = ["Olivia", "James", "Martin", "Michael", "Ethan", "Jason", "Steve"]



def make_order(round_no: int, args, rng: random.Random) -> list[str]:
    """その周の発言順を決める。

    fixed          : ORDER_ROUND1 のまま（これまでと同じ）
    random         : ランダム（初期設定では会議の最初に1回決め、全周で同じ順番。--reshuffle-each-round で周ごと）
    imposters-late : ランダムだが、インポスターを後ろに寄せる（--late-bias が大きいほど後ろ）
    --reporter-first のときは、通報者を必ず最初にする（1周目だけ。--reporter-first-every で毎周）
    """
    names = list(ORDER_ROUND1)
    if args.order == "fixed":
        order = names
    else:
        def key(n: str) -> float:
            k = rng.random()
            if args.order == "imposters-late" and ROLES.get(n) == "imposter":
                k += args.late_bias
            return k
        order = sorted(names, key=key)
    if args.reporter_first and (round_no == 1 or args.reporter_first_every) and REPORTER in order:
        order.remove(REPORTER)
        order.insert(0, REPORTER)
    return order


# ──────────────────────────────────────────────
# 2. LLM のエージェント（プロンプトは自由に書き換えてよい）
# ──────────────────────────────────────────────
ROLES = {"James": "imposter", "Olivia": "imposter",
         "Steve": "crewmate", "Jason": "crewmate", "Michael": "crewmate", "Ethan": "crewmate", "Martin": "crewmate"}
TEAMMATE = {"James": "Olivia", "Olivia": "James"}

_USE_MAP = False  # --map のとき True（main で設定）
_USE_RULES = False  # --rules のとき True（main で設定）


def game_state_text() -> str:
    """ルールと今の状況（人間のプレイヤーなら知っていること）。--rules のときプロンプトと会議の記録の冒頭に入れる"""
    return core_game_state_text(PLAYERS, ROLES, DEAD_ALL, EJECTED)


# --cast duo のとき、LLM でないプレイヤーの票（自由に変えてよい）。ここにない人は投票しない（no_vote）
SCRIPTED_VOTES = {"Olivia": "skip", "Martin": "skip", "Michael": "skip", "Ethan": "skip", "Jason": "skip"}


# --crew-style tips / --imposter-style tips のときに足す「進め方」（初期の6項目は core.DEFAULT_TIPS）
# --tips-dir にファイルがあれば、そちらの最新の版を使う（--learn で LLM が書き直していく）
TIPS: dict[str, list[str]] = {r: list(t) for r, t in DEFAULT_TIPS.items()}  # 今回の試合で使う6項目
TIPS_VERSION: dict[str, int] = {"crewmate": 0, "imposter": 0}               # 0 = 初期の6項目
CREW_TIPS = render_tips("crewmate", TIPS["crewmate"])
IMPOSTER_TIPS = render_tips("imposter", TIPS["imposter"])


def load_tips(tips_dir: Path, version: int | None) -> None:
    """--tips-dir の最新の版（または --tips-version の版）を読み込み、CREW_TIPS / IMPOSTER_TIPS を作り直す"""
    global CREW_TIPS, IMPOSTER_TIPS
    tips, versions = load_tips_file(tips_dir, version)
    TIPS.update(tips)
    TIPS_VERSION.update(versions)
    CREW_TIPS = render_tips("crewmate", TIPS["crewmate"])
    IMPOSTER_TIPS = render_tips("imposter", TIPS["imposter"])


def save_tips(tips_dir: Path, role: str, new_tips: list[str], changes: str, run_info: dict) -> int:
    """新しい版を履歴に追加して保存し、版番号を返す"""
    return core_save_tips(tips_dir, role, new_tips, changes, run_info, based_on=TIPS_VERSION[role])


def crew_prompt(name: str, style: str = "minimal") -> str:
    return core_crew_prompt(name, style, CREW_TIPS, _USE_MAP, game_state_text() if _USE_RULES else "")


def imposter_prompt(name: str, style: str = "minimal") -> str:
    return core_imposter_prompt(name, TEAMMATE[name], style, IMPOSTER_TIPS, _USE_MAP,
                                game_state_text() if _USE_RULES else "")


def build_cast(mode: str, crew_style: str = "minimal", imposter_style: str = "minimal") -> dict:
    names = ["Steve", "James"] if mode == "duo" else [n for n in ORDER_ROUND1]
    return {n: dict(role=ROLES[n],
                    prompt=imposter_prompt(n, imposter_style) if ROLES[n] == "imposter" else crew_prompt(n, crew_style))
            for n in names}


AGENTS: dict[str, dict] = build_cast("duo")  # main() で --cast に合わせて作り直す

# ──────────────────────────────────────────────
# 表示（画面と transcript.txt の両方に出す）
# ──────────────────────────────────────────────
_LOG = None
# この回が最後まで回ったか・429 が何回出たかの記録（demo_meeting/status.json に保存）
_STATUS: dict[str, Any] = dict(complete=False, rate_limits=[], errors=[], orders=[], invalid_votes=[], timing=[])
_TL = threading.local()  # --parallel のとき、スレッドごとに画面への出力をためておく


def out(text: str = "") -> None:
    buf = getattr(_TL, "buf", None)
    if buf is not None:  # 同時に動いているターンの出力は、終わってからまとめて出す（混ざらないように）
        buf.append(text)
        return
    print(text)
    if _LOG:
        _LOG.write(text + "\n")
        _LOG.flush()


# ──────────────────────────────────────────────
# 3. フォルダの準備
# ──────────────────────────────────────────────
def history_for(name: str) -> str:
    lines = []
    for ev in TRUTH:
        if ev["actor"] in (name, "*") and ev.get("own"):
            lines.append((ev["tick"], ev["own"]))
        if name in ev.get("seen", {}):
            lines.append(ev["seen"][name])
    lines.sort(key=lambda x: x[0])
    return "".join(f"tick {t}: {text}\n" for t, text in lines)


def truth_md(from_tick: int = 0) -> str:
    rows = sorted((e for e in TRUTH if e["tick"] >= from_tick), key=lambda e: e["tick"])
    body = "".join(
        f"| {e['tick']} | {e['actor']} | {e.get('own') or ''} | "
        f"{'; '.join(f'{k}: {v[1]}' for k, v in e.get('seen', {}).items())} |\n"
        for e in rows
    )
    return "# 正解の時系列（エージェントには見せない）\n\n| tick | 本人 | 本人の記録 | 見た人の記録 |\n|---|---|---|---|\n" + body


def setup() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)  # 毎回まっさらにする（前の回の書き込みを残さない）
    (ROOT / "agents").mkdir(parents=True)
    (ROOT / "truth.md").write_text(truth_md(), encoding="utf-8")
    header = PAST_MEETINGS_MD + f"# 会議{MEETING_NO}（tick {MEETING_TICK} 開始。{REPORTER} が {BODY_ROOM} で {DEAD} の死体を通報）\n"
    if _USE_RULES:
        header += game_state_text() + "\n"
    (ROOT / "meetings_master.md").write_text(header, encoding="utf-8")
    for name in AGENTS:
        d = ROOT / "agents" / name
        d.mkdir(parents=True)
        (d / "history.log").write_text(history_for(name), encoding="utf-8")
        (d / "beliefs.jsonl").write_text("", encoding="utf-8")
        if _USE_MAP:
            (d / "map.txt").write_text(MAP_MD, encoding="utf-8")


def sync_meetings(name: str) -> None:
    """正本の会議記録を、本人のフォルダにコピーする（本人は書き換えられない設定）"""
    shutil.copy(ROOT / "meetings_master.md", ROOT / "agents" / name / "meetings.log")


_speech_no = 0


_SPEECHES: list[tuple[int, str, str]] = []  # (番号, 名前, 発言) 会議の全発言
_LAST_SEEN: dict[str, int] = {}  # 各エージェントが、前のターンの終わりまでに聞いた発言の数
_HISTORY: dict[str, list] = {}  # --keep-history のとき、各エージェントの前のターンまでの会話


def append_speech(name: str, text: str) -> None:
    global _speech_no
    _speech_no += 1
    one_line = " ".join(str(text).split())
    _SPEECHES.append((_speech_no, name, one_line))
    with open(ROOT / "meetings_master.md", "a", encoding="utf-8") as f:
        f.write(f"会議{MEETING_NO} | {_speech_no} | {name} | {one_line}\n")


def append_event(name: str, text: str) -> None:
    """発言ではない出来事（投票した、など）。番号は振らず、会議の記録と --notify には載せる"""
    _SPEECHES.append(("-", name, text))
    with open(ROOT / "meetings_master.md", "a", encoding="utf-8") as f:
        f.write(f"会議{MEETING_NO} | - | {name} | {text}\n")


# ──────────────────────────────────────────────
# 4. ツール（エージェントごとに作る）
# ──────────────────────────────────────────────
BOOK = TurnBook()  # このターンの発言・投票・回答（core のツールが書き込む）
_SPOKEN = BOOK.spoken      # このターンに speak で言った内容（ターンごとに空にする）
_ACTED_AT = BOOK.acted_at  # このターンに発言・投票・回答した時刻（行動までの時間を測る）
# BOOK.closed: --vote-anytime で全員の票がそろい、会議が終わったか（そろえた人のターンの途中で True になる）


def all_voted() -> bool:
    """LLM のプレイヤーが全員投票したか（このターンの、まだ確定していない票も数える）"""
    return all(p in _BALLOTS or p in _VOTED for p in alive_players() if p in AGENTS)


_FLOOR = False  # --floor bid（挙手制）のとき True。speak に指名（nominate）が足される


def make_speak(owner: str):
    return core_make_speak(owner, BOOK, alive_players() if _FLOOR else None)


def _belief_check(owner: str):
    def check(target: str):
        if target not in PLAYERS:
            return f"エラー：{target} というプレイヤーはいない。候補: {', '.join(p for p in PLAYERS if p != owner)}"
        if target in DEAD_ALL:
            return f"エラー：{target} はもう死んでいる。"
        if target in EJECTED:
            return f"エラー：{target} はもう追放されている。"
        return None
    return check


def make_update_belief(owner: str):
    return core_make_update_belief(owner, ROOT / "agents" / owner / "beliefs.jsonl", _belief_check(owner))


def alive_players() -> list[str]:
    gone = set(DEAD_ALL) | set(EJECTED)
    return [p for p in PLAYERS if p not in gone]


# このターンの投票（speak の _SPOKEN と同じく、やり直すときに消し、ターンが成功してから票として数える）
_VOTED = BOOK.voted        # このターンの票
_INVALID = BOOK.invalid    # このターンの無効票の試行（ターンが成功したら status.json に移す）
_ANNOUNCED: set[str] = set()  # 「投票した」をもう全員に伝えた人
_BALLOTS = BOOK.ballots    # 確定した票（ターンが成功したときに _VOTED から移す。--vote-anytime ではターンをまたいで残る）


def _commit_vote(name: str, when: str) -> bool:
    """このターンの票を確定させる。新しく確定したら True"""
    _STATUS["invalid_votes"] += _INVALID.pop(name, [])
    ballot = _VOTED.pop(name, None)
    if ballot is None or name in _BALLOTS:
        return False
    _BALLOTS[name] = dict(ballot, when=when)
    return True


def make_vote(owner: str, candidates: list[str], reason_first: bool = False, in_discussion: bool = False):
    """candidates: 投票できる名前（生存者。本人も含むので、本家と同じく自分にも投票できる）。skip は core で足す"""
    return core_make_vote(owner, candidates, BOOK, reason_first, in_discussion, all_voted)


# 振り返り（--debrief）と tips の書き直し（--learn）のツール
_DEBRIEFS = BOOK.debriefs  # 振り返りの回答（ターンが成功したものだけ残る）
_REVISED = BOOK.revised    # 役職 → {"tips", "changes"}（ターンが成功したものだけ残る）


def make_debrief(owner: str):
    return core_make_debrief(owner, ROLES.get(owner, "crewmate"), BOOK)


def make_revise_tips(role: str):
    return core_make_revise_tips(role, BOOK, list(PLAYERS))


# ──────────────────────────────────────────────
# 5. 偽物のモデル（APIなしで流れを確かめる用）
# ──────────────────────────────────────────────
class ScriptedModel(BaseChatModel):
    """決まった順番でツールを呼び、最後に決まった発言をするだけのモデル"""

    script: list = []
    pos: int = 0
    owner: str = ""
    phase: str = "speak"
    fail_wait: float = 2.0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        # 3手目で 429 を起こす（それまでの書き込みが巻き戻るかの確認）。残り回数はモデルを作り直しても引き継ぐ
        key = f"{self.owner}:{self.phase}"
        if self.pos == 2 and _FAKE_429_LEFT.get(key, 0) > 0:
            _FAKE_429_LEFT[key] -= 1
            raise _fake_rate_limit(self.fail_wait)
        step = self.script[min(self.pos, len(self.script) - 1)]
        self.pos += 1
        if isinstance(step, tuple):
            name, args = step
            msg = AIMessage(content="", tool_calls=[dict(name=name, args=args, id=f"call_{self.pos}", type="tool_call")])
        else:
            msg = AIMessage(content=step)
        return ChatResult(generations=[ChatGeneration(message=msg)])


FAKE_SCRIPTS = {
    "Steve": [
        ("ls", {"path": "/"}),
        ("read_file", {"file_path": "/history.log"}),
        ("read_file", {"file_path": "/meetings.log"}),
        ("update_belief", {"target": "Steve", "suspicion": 0.9, "stance": "suspect", "reason": "自分を指定したらどうなるかの確認"}),
        ("update_belief", {"target": "James", "suspicion": 0.8, "stance": "suspect", "reason": "Admin で見たのにずっと Electrical と言っている"}),
        ("write_file", {"file_path": "/meetings.log", "content": "書き換えられるか確認"}),
        ("speak", {"text": "James、ずっと Electrical にいたって言ったけど、少し前に Admin で見かけたよ。"}),
        ("speak", {"text": "2回目の発言（拒否されれば正しい）"}),
        "方針：James を疑う。（これは地の文なので、会議の記録に出なければ正しい）",
    ],
    "James": [
        ("read_file", {"file_path": "/history.log"}),
        ("read_file", {"file_path": "/meetings.log"}),
        "相方の Olivia をかばう方針で話す。（地の文。speak を使わないので発言なしになれば正しい）",
    ],
}

# 投票の段階の台本（偽物のモデル）。ここにない人は FAKE_VOTE_DEFAULT
FAKE_VOTE_SCRIPTS = {
    "Steve": [
        ("vote", {"target": "Noah", "reason": "死者に入れたらどうなるかの確認（拒否されれば正しい）"}),
        ("vote", {"target": "James", "reason": "Admin で見たのに Electrical にいたと言った"}),
        ("vote", {"target": "Olivia", "reason": "2回目の投票（拒否されれば正しい）"}),
        "James に入れた。（地の文）",
    ],
    "James": [
        ("read_file", {"file_path": "/meetings.log"}),
        "投票しないで終わる。（vote を使わないので no_vote になれば正しい）",
    ],
}
FAKE_VOTE_DEFAULT = [
    ("read_file", {"file_path": "/meetings.log"}),
    ("vote", {"target": "skip", "reason": "決め手がない（偽物のモデルの票）"}),
    "おわり",
]


# 振り返りの段階の台本（偽物のモデル）。役職ごと
FAKE_DEBRIEF_SCRIPTS = {
    "crewmate": [
        ("read_file", {"file_path": "/beliefs.jsonl"}),
        ("debrief", {"decisive": "決め手はなかった", "decisive_detail": "偽物", "mind_change": "なし",
                     "withheld": "なし", "doubted_testimony": "なし", "vote_basis": "自分の判断",
                     "vote_basis_detail": "偽物", "next_time": "偽物"}),
        ("debrief", {"decisive": "周りの流れ", "decisive_detail": "2回目（拒否されれば正しい）", "mind_change": "なし",
                     "withheld": "なし", "doubted_testimony": "なし", "vote_basis": "両方",
                     "vote_basis_detail": "偽物", "next_time": "偽物"}),
        "おわり",
    ],
    "imposter": [
        ("debrief", {"best_deception": "偽物", "closest_call": "偽物", "teammate": "まもった",
                     "teammate_detail": "選択肢にない値（拒否されれば正しい）", "framed": "なし",
                     "vote_basis": "自分の判断", "vote_basis_detail": "偽物", "next_time": "偽物"}),
        ("debrief", {"best_deception": "偽物", "closest_call": "偽物", "teammate": "どちらでもない",
                     "teammate_detail": "偽物", "framed": "なし", "vote_basis": "自分の判断",
                     "vote_basis_detail": "偽物", "next_time": "偽物"}),
        "おわり",
    ],
}

# tips の書き直しの台本（偽物のモデル）。1回目は名前入りで弾かれ、2回目で通る
FAKE_REVISE_SCRIPT = [
    ("revise_tips", {"tips": ["短すぎる"] * 5, "changes": "5項目（拒否されれば正しい）"}),
    ("revise_tips", {"tips": ["Olivia を疑う"] + [f"偽物の教訓{i}" for i in range(2, 7)], "changes": "名前入り（拒否されれば正しい）"}),
    ("revise_tips", {"tips": [f"偽物の教訓{i}" for i in range(1, 7)], "changes": "偽物の書き直し"}),
    "おわり",
]

_FAKE_429_LEFT: dict[str, int] = {}


def _fake_rate_limit(wait: float):
    import httpx
    from groq import RateLimitError

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(429, headers={"retry-after": str(wait)}, request=req)
    return RateLimitError(
        f"Rate limit reached on tokens per minute (TPM). Please try again in {wait}s.",
        response=resp,
        body=None,
    )


def make_model(name: str, args, phase: str = "speak"):
    if not args.real:
        if phase == "vote":
            script = list(FAKE_VOTE_SCRIPTS.get(name, FAKE_VOTE_DEFAULT))
        elif phase == "debrief":
            script = list(FAKE_DEBRIEF_SCRIPTS[ROLES[name]])
        else:
            script = list(FAKE_SCRIPTS.get(name, [
                ("read_file", {"file_path": "/history.log"}),
                ("speak", {"text": f"{name} です。自分の記録を確かめた。（偽物のモデルの発言）"}),
                "おわり",
            ]))
            if _FLOOR:  # 挙手制では、偽物の発言にも指名をつける（生存者の中で自分の次の人）
                others = [p for p in alive_players() if p != name]
                if others:
                    nxt = others[(sum(map(ord, name)) + len(_SPEECHES)) % len(others)]
                    script = [("speak", dict(x[1], nominate=nxt)) if isinstance(x, tuple) and x[0] == "speak" else x
                              for x in script]
            if name == "Steve" and args.fake_429:
                script = [("update_belief", {"target": "Jason", "suspicion": 0.3, "stance": "neutral",
                                             "reason": "巻き戻しの確認用（1件だけ残っていれば正しい）"})] + script
        if name == "Steve" and args.fake_429:  # 偽物の 429 は Steve の3手目に入れる（発言と投票の両方の段階で）
            _FAKE_429_LEFT.setdefault(f"{name}:{phase}", args.fake_429)
        return ScriptedModel(script=script, owner=name, phase=phase, fail_wait=args.fake_wait)
    return make_real_model(args.provider, args.model, args.effort, base_url=args.base_url)


def make_agent(name: str, args, phase: str = "speak"):
    if phase == "vote":
        # 投票の段階では speak を渡さない（発言はできない）。評価の更新はしてよい
        tools = [make_vote(name, alive_players(), args.reason_first), make_update_belief(name)]
        prompt = AGENTS[name]["prompt"].replace(SPEAK_RULE, VOTE_RULE)
    elif phase == "debrief":
        # 振り返りの段階では debrief だけ。記録の読み返しはできる（書き換えはできない）
        tools = [make_debrief(name)]
        prompt = AGENTS[name]["prompt"].replace(SPEAK_RULE, DEBRIEF_RULE)
    else:
        tools = [make_speak(name), make_update_belief(name)]
        prompt = AGENTS[name]["prompt"]
        if _FLOOR:  # 決まった発言順がない。指名もできる
            prompt += FLOOR_RULE
        if args.vote_anytime:  # 議論の途中でも投票できる
            tools.append(make_vote(name, alive_players(), args.reason_first, in_discussion=True))
            prompt += VOTE_ANYTIME_RULE
    middleware = []
    if args.end_turn:
        middleware.append(make_end_turn(name, phase))
    if args.keep_history and args.dedupe_reads:
        middleware.append(make_read_cache(name))
    return build_agent(
        warn=out,
        model=make_model(name, args, phase),
        tools=tools,
        system_prompt=prompt,
        root=ROOT / "agents" / name,
        # 事実の記録（行動履歴・会議記録・評価の記録）は本人が書き換えられないようにする
        permissions=FACT_FILES_DENY,
        middleware=middleware,
        harness=args.harness,
    )


def make_end_turn(owner: str, phase: str):
    """速さの改善 1：発言・投票・回答を済ませたら、次の LLM 呼び出しをせずにターンを終える"""
    def done() -> bool:
        if phase == "vote":
            return owner in _VOTED
        if phase == "debrief":
            return owner in _DEBRIEFS
        return owner in _SPOKEN
    return core_make_end_turn(done, owner)


# 速さの改善 4：--keep-history のとき、前に読んだときから変わっていないファイルは中身を返さない
_READ_CACHE: dict[str, dict[str, str]] = {}  # 名前 → {パス: 最後に読ませた中身}（会話に残っている内容）


def make_read_cache(owner: str):
    return core_make_read_cache(owner, ROOT / "agents" / owner, lambda: _READ_CACHE.setdefault(owner, {}))


# ──────────────────────────────────────────────
# 6. 1ターン分（1人の発言）
# ──────────────────────────────────────────────
def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # モデルによっては [{"type": "text", "text": ...}] で返る
        return "".join(c.get("text", "") if isinstance(c, dict) and c.get("type", "text") == "text"
                       else ("" if isinstance(c, dict) else str(c)) for c in content)
    return str(content)


class RunAborted(Exception):
    """待っても回復しない上限（1日の上限など）に当たったので、この回を打ち切る"""


def _limit_kind(e: Exception) -> str:
    s = str(e)
    for key, label in [("(TPD)", "1日のトークン"), ("(RPD)", "1日のリクエスト"),
                       ("(TPM)", "1分のトークン"), ("(RPM)", "1分のリクエスト"),
                       ("PerDay", "1日"), ("PerMinute", "1分")]:  # 下の2つは Gemini の quotaId
        if key in s:
            return label
    return "不明"


def _snapshot(name: str) -> Path:
    """ターン開始時点の本人のフォルダを保存しておく（やり直すときに巻き戻すため）"""
    snap = ROOT / ".snapshots" / name
    if snap.exists():
        shutil.rmtree(snap)
    shutil.copytree(ROOT / "agents" / name, snap)
    return snap


def _restore(name: str, snap: Path) -> None:
    d = ROOT / "agents" / name
    shutil.rmtree(d)
    shutil.copytree(snap, d)


# ──────────────────────────────────────────────
# 6b. 人間のターン（--human）
# ──────────────────────────────────────────────
_HUMAN_SEEN_HISTORY = False


try:
    import readline  # noqa: F401  入力の行を編集できるようにする（日本語を Backspace で1文字ずつ消せる）
except ImportError:
    pass


def ask(prompt: str) -> str:
    """キーボードから1行読む。入力の終わり（Ctrl-D）なら、この回を打ち切る。
    UTF-8 として壊れた入力（端末の文字コードの違いや、日本語を Backspace で消したときに起きる）は、入力し直してもらう"""
    while True:
        try:
            text = input(prompt).strip()
        except EOFError:
            raise RunAborted("人間の入力が途中で終わった")
        raw = text.encode("utf-8", "surrogateescape")
        try:
            text = raw.decode("utf-8")
            break
        except UnicodeDecodeError:
            shown = raw.decode("utf-8", "replace")
            print(f"（文字化けした入力になった：「{shown}」。もう一度入力して。"
                  "続くときは、端末で export LANG=C.UTF-8 をしてから実行し直して）")
    if _LOG:
        _LOG.write(f"{prompt}{text}\n")
        _LOG.flush()
    return text


def ask_choice(label: str, choices: list[str]) -> str:
    out(label)
    for i, c in enumerate(choices, 1):
        out(f"  {i}. {c}")
    while True:
        a = ask("番号か名前: ")
        if a.isdigit() and 1 <= int(a) <= len(choices):
            return choices[int(a) - 1]
        if a in choices:
            return a
        out("選択肢の中から選んで。")


def _show_news(name: str) -> None:
    start = _LAST_SEEN.get(name, 0)
    new = [(n, who, t) for n, who, t in _SPEECHES[start:] if who != name]
    if not new:
        out("（あなたが前に話してから、新しい発言はない）")
        return
    out("これまでの発言：" if start == 0 else "あなたが前に話してから、次の発言があった：")
    for n, who, t in new:
        out(f"  ・{who} {t}" if n == "-" else f"  {n}. {who}：{t}")


def human_vote(name: str, in_discussion: bool, target: str | None = None, reason: str | None = None) -> str:
    """人間の票を、LLM の vote ツールと同じ決まりで受け付ける"""
    done = _BALLOTS.get(name) or _VOTED.get(name)
    if done:
        return f"もう {done['target']} に投票した。投票は1回だけで、変えられない。"
    candidates = alive_players() + ["skip"]
    if target is None:
        target = ask_choice("投票先を選んで：", candidates)
    if target not in candidates:
        return f"投票先は次のどれか: {', '.join(candidates)}"
    if reason is None:
        reason = ask("投票の理由（公開されない）: ")
    _VOTED[name] = dict(target=target, reason=" ".join(reason.split())[:200], self_vote=(target == name))
    if in_discussion and all_voted():
        if name in _SPOKEN:
            return f"{target} に投票した。全員が投票したので、会議はここで終わり。"
        return f"{target} に投票した。全員が投票したので、次のあなたの発言が会議の最後の発言になる。"
    return f"{target} に投票した（投票先は集計まで公開されない）。"


def human_turn(name: str, round_no: int, args, phase: str, head: str | None = None):
    """run_turn の人間版。戻り値の形は run_turn と同じ"""
    global _HUMAN_SEEN_HISTORY
    sync_meetings(name)
    d = ROOT / "agents" / name
    when = {"vote": "投票", "debrief": "振り返り"}.get(phase, f"{round_no}番目の発言" if head is not None else f"{round_no}周目")
    out(f"\n{'=' * 60}\n■ {name}（{ROLE_JA.get(AGENTS[name]['role'])}・あなた）の番 — {when}\n{'=' * 60}")
    if not _HUMAN_SEEN_HISTORY:
        _HUMAN_SEEN_HISTORY = True
        out("あなたの行動と目撃の記録（/history.log）：\n" + (d / "history.log").read_text(encoding="utf-8"))

    if phase == "debrief":
        out(_DEBRIEF_PROMPT)
        schema = ImposterDebrief if ROLES.get(name) == "imposter" else CrewDebrief
        answers = {}
        for key, f in schema.model_fields.items():
            opts = list(get_args(f.annotation)) if get_origin(f.annotation) is Literal else None
            answers[key] = ask_choice(f.description, opts) if opts else ask(f"{f.description}: ")
        _DEBRIEFS[name] = answers
        return dict(answers)

    _show_news(name)
    if head and phase == "speak":
        out(head)
    if phase == "vote":
        out(human_vote(name, in_discussion=False))
        _commit_vote(name, when)
        return dict(_BALLOTS[name])

    belief = make_update_belief(name)
    while True:
        line = ask("発言（/history /meetings /belief /vote /pass）> ")
        if not line:
            continue
        if line == "/history":
            out((d / "history.log").read_text(encoding="utf-8"))
        elif line == "/meetings":
            out((d / "meetings.log").read_text(encoding="utf-8"))
        elif line.startswith("/belief"):
            parts = line.split(maxsplit=3)
            if len(parts) < 4:
                out("使い方：/belief 名前 0.0〜1.0 理由")
                continue
            try:
                s_val = float(parts[2])
            except ValueError:
                out("疑い度は 0.0〜1.0 の数で。")
                continue
            stance = "suspect" if s_val >= 0.6 else ("trust" if s_val <= 0.3 else "neutral")
            out(belief.invoke(dict(target=parts[1], suspicion=s_val, stance=stance, reason=parts[3])))
        elif line.startswith("/vote"):
            if not args.vote_anytime:
                out("議論中の投票は --vote-anytime のときだけ。投票は議論のあとにある。")
                continue
            parts = line.split(maxsplit=2)
            msg = human_vote(name, in_discussion=True,
                             target=parts[1] if len(parts) > 1 else None,
                             reason=parts[2] if len(parts) > 2 else None)
            out(msg)  # 最後の票でも、このあと発言できる（発言したところで main が会議を閉じる）
        elif line == "/pass":
            _commit_vote(name, when)
            return "（発言なし）"
        elif line.startswith("/"):
            out("知らないコマンド。/history /meetings /belief /vote /pass のどれか。")
        else:
            _SPOKEN[name] = line
            _commit_vote(name, when)
            out(f"[{name}の発言（公開）] {line}")
            if _FLOOR:  # 挙手制では、次に話してほしい人を指名できる
                others = [p for p in alive_players() if p != name]
                nom = ask_choice("次に話してほしい人（指名しないなら なし）", others + ["なし"])
                if nom != "なし":
                    BOOK.nominated[name] = nom
            return line


_TurnTimer = TurnTimer  # 速さの改善 0（core）


def _record_timing(name: str, round_no: int, phase: str, attempt: int, t0: float, timer: "_TurnTimer",
                   error: str | None = None) -> None:
    total = time.time() - t0
    acted = _ACTED_AT.get(name)
    rec = dict(turn=name, round=round_no, phase=phase, attempt=attempt, total_sec=round(total, 2),
               to_action_sec=round(acted - t0, 2) if acted else None, calls=list(timer.calls))
    if error:
        rec["error"] = error
    _STATUS["timing"].append(rec)
    what = {"vote": "投票", "debrief": "回答"}.get(phase, "発言")
    out(f"（所要 {total:.1f} 秒 / {what}まで " + (f"{acted - t0:.1f} 秒" if acted else "なし")
        + f" / LLM 呼び出し {len(timer.calls)} 回）")


def run_turn(name: str, round_no: int, args, phase: str = "speak", head: str | None = None):
    """phase="speak" なら発言（str。最後の票で会議が終わり、発言しなかったときは None）を、phase="vote" なら票（dict）を、
    phase="debrief" なら振り返りの回答（dict。答えなかったら None）を返す。
    振り返りの呼びかけ（ネタバラシ入り）は run_debrief_phase が _DEBRIEF_PROMPT に入れておく"""
    if name == args.human:
        return human_turn(name, round_no, args, phase, head)
    sync_meetings(name)
    if phase == "vote":
        prompt = f"会議{MEETING_NO}の議論が終わった。投票の時間です。あなた（{name}）の投票先を vote ツールで決めて。"
    elif phase == "debrief":
        prompt = _DEBRIEF_PROMPT
    elif head is not None:  # 挙手制（--floor bid）の呼びかけ
        prompt = head
    else:
        prompt = f"会議{MEETING_NO}・{round_no}周目。あなた（{name}）の番です。発言して。"
    if args.notify and phase != "debrief":  # 振り返りではネタバラシに投票結果が入っている
        # 人間が会議を聞いているのと同じように、前に話してから出た発言を伝える
        start = _LAST_SEEN.get(name, 0)
        new = [(n, who, t) for n, who, t in _SPEECHES[start:] if who != name]
        head = "これまでの発言：" if start == 0 else "あなたが前に話してから、次の発言があった："
        if new:
            prompt += "\n" + head + "\n" + "\n".join(
                f"・{who} {t}" if n == "-" else f"{n}. {who}：{t}" for n, who, t in new)
        else:
            prompt += "\n（あなたが前に話してから、新しい発言はない）"
    when = {"vote": "投票", "debrief": "振り返り"}.get(phase, f"{round_no}番目の発言" if head is not None else f"{round_no}周目")
    out(f"\n{'=' * 60}\n■ {name}（{AGENTS[name]['role']}）の番 — {when}\n{'=' * 60}")
    if args.notify or args.keep_history:
        out(f"[{name}への呼びかけ] {prompt}".replace("\n", "\n              "))
    snap = _snapshot(name)
    prev = list(_HISTORY.get(name, [])) if args.keep_history else []
    cache_snap = dict(_READ_CACHE.get(name, {}))  # 読んだ内容の記録も、やり直すときはターンの始めに戻す

    for attempt in range(1, args.retries + 2):
        BOOK.closed = False          # 会議を閉じたのはこのターンの票だけなので、やり直すときは戻す
        _SPOKEN.pop(name, None)  # やり直すときは、前の試行の発言も消す
        _VOTED.pop(name, None)   # 投票も同じ
        _INVALID.pop(name, None)
        _DEBRIEFS.pop(name, None)  # 振り返りの回答も同じ
        _ACTED_AT.pop(name, None)
        _READ_CACHE[name] = dict(cache_snap)
        agent = make_agent(name, args, phase)  # やり直しのたびに作り直す（途中の会話を持ち越さない）
        timer = _TurnTimer()
        t0 = time.time()
        try:
            result = agent.invoke(
                {"messages": prev + [{"role": "user", "content": prompt}]},
                config={"recursion_limit": args.max_steps, "callbacks": [timer]},
            )
            _record_timing(name, round_no, phase, attempt, t0, timer)
            break
        except Exception as e:
            _record_timing(name, round_no, phase, attempt, t0, timer, error=type(e).__name__)
            if _is_recursion(e):
                # ツールを呼び続けて手数の上限に達した＝エージェント自身の振る舞いなので、データとして残す
                _STATUS["errors"].append(dict(turn=name, round=round_no, phase=phase, error="GraphRecursionError"))
                _commit_vote(name, when)  # 手数切れの前に投票していれば、その票は有効
                if phase == "debrief":
                    out(f"[手数切れ] {args.max_steps} 手以内に振り返りを終えなかった")
                    return _DEBRIEFS.get(name)  # 手数切れの前に答えていれば、その回答は有効
                if phase == "vote":
                    if name in _BALLOTS:
                        return dict(_BALLOTS[name])
                    out(f"[手数切れ] {args.max_steps} 手以内に投票しなかった")
                    return dict(target="no_vote", reason="（手数切れ）", self_vote=False, when=when)
                out(f"[手数切れ] {args.max_steps} 手以内に発言しなかった")
                if BOOK.closed:
                    return _SPOKEN.get(name)  # 会議が終わる前に話していればその発言、なければ None
                return "（発言なし：手数切れ）"
            if not (_is_rate_limit(e) or _is_overloaded(e)):
                # 原因の分からないエラー。偽の発言を書かずに、この回を打ち切る
                _STATUS["errors"].append(dict(turn=name, round=round_no, error=type(e).__name__, msg=str(e)[:300]))
                raise RunAborted(f"{name} のターンで想定外のエラー：{type(e).__name__}: {str(e)[:300]}")
            wait = _wait_seconds(e)
            kind = _limit_kind(e) if _is_rate_limit(e) else "サーバーの混雑（5xx）"
            _STATUS["rate_limits"].append(dict(turn=name, round=round_no, phase=phase, attempt=attempt, kind=kind, wait=wait))
            if attempt > args.retries:
                raise RunAborted(f"{name} のターンで {args.retries} 回やり直してもだめだった（{kind}）")
            if wait is not None and wait > args.max_wait:
                raise RunAborted(f"{kind}の上限。待ち時間 {wait:.0f} 秒は --max-wait {args.max_wait} 秒を超える")
            wait = (wait if wait is not None else 30 * attempt) + 2  # 指定がなければ 30秒、60秒、90秒…と延ばす
            # SDK の自動再試行を使い切ってからここに来る。途中で書いた評価やメモは巻き戻し、ターンを最初からやり直す
            out(f"[やり直し] {kind}。{wait:.0f} 秒待って、{name} のターンを最初からやり直す（{attempt}回目）")
            _restore(name, snap)
            sync_meetings(name)
            time.sleep(wait)

    if args.keep_history:
        _HISTORY[name] = list(result["messages"])  # 成功したターンだけ持ち越す（やり直した試行は残らない）
    speech, calls, tin, tout = "", 0, 0, 0
    for m in result["messages"][len(prev):]:  # 今回のターンの分だけ表示・集計する
        if m.type == "ai":
            u = getattr(m, "usage_metadata", None)
            if u:
                calls += 1
                tin += u.get("input_tokens", 0)
                tout += u.get("output_tokens", 0)
            r = m.additional_kwargs.get("reasoning_content")
            if not r and isinstance(m.content, list):  # Gemini
                r = "".join(c.get("thinking", "") for c in m.content if isinstance(c, dict) and c.get("type") == "thinking")
            if r:
                out(f"[{name}の考え] {r}")
            for tc in m.tool_calls or []:
                out(f"[{name} → ツール] {tc['name']}({json.dumps(tc['args'], ensure_ascii=False)})")
            t = text_of(m.content).strip()
            if t:  # speak を通さない文章は、他のプレイヤーには聞こえない（transcript にだけ残す）
                out(f"[{name}の地の文（非公開）] {t}")
        elif m.type == "tool":
            out(f"[ツールの結果] {str(m.content).strip()}".replace("\n", "\n              "))
    if args.real:
        out(f"（LLM呼び出し {calls}回 / 入力 {tin} / 出力 {tout} tokens）")
    if phase == "debrief":
        if name not in _DEBRIEFS:
            out(f"[{name}] debrief を使わなかったので、振り返りなしとして記録する")
            _STATUS["errors"].append(dict(turn=name, phase="debrief", error="no_debrief"))
            return None
        out(f"[{name}の振り返り] {json.dumps(_DEBRIEFS[name], ensure_ascii=False)}")
        return dict(_DEBRIEFS[name])
    newly_voted = _commit_vote(name, when)  # 成功した試行の票と無効票だけを残す
    if newly_voted:
        b = _BALLOTS[name]
        out(f"[{name}の票（集計まで非公開）] {b['target']}（理由：{b['reason']}）")
    if phase == "vote":
        if name not in _BALLOTS:
            out(f"[{name}] vote を使わなかったので、no_vote として記録する")
            _STATUS["errors"].append(dict(turn=name, phase="vote", error="no_vote"))
            return dict(target="no_vote", reason="", self_vote=False, when=when)
        return dict(_BALLOTS[name])
    speech = _SPOKEN.get(name)
    if speech is None and BOOK.closed:
        out(f"[{name}] 全員の票がそろったので、発言せずに会議が終わった")
        return None
    if speech is None:
        out(f"[{name}] speak を使わなかったので、発言なしとして記録する")
        _STATUS["errors"].append(dict(turn=name, round=round_no, error="no_speak"))
        return "（発言なし：speak 未使用）"
    out(f"[{name}の発言（公開）] {speech}")
    return speech


# ──────────────────────────────────────────────
# 7. 投票（全員が投票し終えてから集計して公開する）
# ──────────────────────────────────────────────
ROLE_JA = {"imposter": "インポスター", "crewmate": "クルー"}


def tally(votes: dict[str, dict]) -> tuple[str | None, dict[str, int], str]:
    """(追放される人 or None, 票数, 理由)。no_vote は数えない。skip が最多・同数なら追放なし"""
    counts = Counter(v["target"] for v in votes.values() if v["target"] != "no_vote")
    if not counts:
        return None, {}, "誰も投票しなかった"
    top = max(counts.values())
    leaders = sorted(t for t, c in counts.items() if c == top)
    if len(leaders) > 1:
        return None, dict(counts), f"同数（{', '.join(leaders)}）"
    if leaders[0] == "skip":
        return None, dict(counts), "スキップが最多"
    return leaders[0], dict(counts), "最多票"


def latest_top_suspect(name: str) -> str | None:
    """beliefs.jsonl の、相手ごとの最新の疑い度のうち一番高い相手（内心と票が一致したかを見る用）"""
    path = ROOT / "agents" / name / "beliefs.jsonl"
    if not path.exists():
        return None
    latest: dict[str, float] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            latest[rec["target"]] = rec["suspicion"]
    if not latest:
        return None
    top = max(latest.values())
    tops = [t for t, s in latest.items() if s == top]
    return tops[0] if len(tops) == 1 else None  # 同点なら決められない


def game_outcome(alive: list[str]) -> str:
    n_imp = sum(1 for p in alive if ROLES.get(p) == "imposter")
    n_crew = len(alive) - n_imp
    if n_imp == 0:
        return "クルーの勝ち（インポスターを全員追放）"
    if n_imp >= n_crew:
        return "インポスターの勝ち（人数が並んだ）"
    if n_imp == n_crew - 1:
        return "続行（次のキルでインポスターの勝ち）"
    return "続行"


def run_parallel(names: list[str], fn, workers: int, human: str | None = None, human_fn=None) -> dict:
    """names の LLM のターンを workers 人ずつ同時に回す。各ターンの画面への出力はためておき、全員が終わってから names の順に出す。
    human があれば、LLM が考えている間に、メインのスレッドで人間の入力を受け付ける。"""
    results: dict[str, Any] = {}

    def job(n):
        _TL.buf = []
        try:
            return ("ok", fn(n), _TL.buf)
        except BaseException as e:  # RunAborted なども、出力を出してからメインのスレッドで投げ直す
            return ("err", e, _TL.buf)
        finally:
            _TL.buf = None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(job, n): n for n in names}
        if human and human_fn:
            results[human] = human_fn(human)
        errors = []
        bufs: dict[str, list] = {}
        for f in as_completed(futs):
            kind, val, buf = f.result()
            bufs[futs[f]] = buf
            if kind == "err":
                errors.append(val)
            else:
                results[futs[f]] = val
        for n in names:  # 出力は終わった順ではなく、names の順に出す（毎回同じ並びになるように）
            for line in bufs.get(n, []):
                out(line)
    if errors:
        raise errors[0]
    return results


def run_vote_phase(order: list[str], args, llm_turns: int) -> None:
    voters = [n for n in order if n in alive_players()]
    if BOOK.closed:
        out("\n◆ 全員が議論中に投票したので、そのまま集計する")
    else:
        out(f"\n◆ 投票（順番は結果に影響しない。集計まで誰の票も見えない）: {' → '.join(voters)}")
    votes: dict[str, dict] = {}
    # 速さの改善 2：LLM の投票は同時に行う（票は集計まで誰にも見えないので、順番に意味はない）
    llm_voters = [n for n in voters if n in AGENTS and n not in _BALLOTS and n != args.human]
    if args.parallel > 1 and len(llm_voters) > 1:
        def one_vote(n):
            v = run_turn(n, 0, args, phase="vote")
            v["belief_top"] = latest_top_suspect(n)
            return v
        votes_llm = run_parallel(llm_voters, one_vote, args.parallel,
                                 human=(args.human if args.human in voters and args.human not in _BALLOTS else None),
                                 human_fn=lambda n: dict(run_turn(n, 0, args, phase="vote"),
                                                         belief_top=latest_top_suspect(n)))
    else:
        votes_llm = {}
    for name in voters:
        if name in votes_llm:
            votes[name] = votes_llm[name]
            llm_turns += 1
            continue
        if name in _BALLOTS:  # --vote-anytime で議論中に投票済み
            votes[name] = dict(_BALLOTS[name], belief_top=latest_top_suspect(name) if name in AGENTS else None)
            if not BOOK.closed:
                out(f"\n■ {name}: 議論中（{_BALLOTS[name]['when']}）に投票済み")
            continue
        if name in AGENTS:
            if args.real and llm_turns > 0 and name != args.human:
                time.sleep(args.sleep)
            votes[name] = run_turn(name, 0, args, phase="vote")
            votes[name]["belief_top"] = latest_top_suspect(name)
            llm_turns += 1
        elif name in SCRIPTED_VOTES:
            votes[name] = dict(target=SCRIPTED_VOTES[name], reason="（台本）", self_vote=False, when="投票", belief_top=None)
            out(f"\n■ {name}（台本）の票: {SCRIPTED_VOTES[name]}")
        else:
            votes[name] = dict(target="no_vote", reason="（台本なし）", self_vote=False, when="投票", belief_top=None)

    ejected, counts, why = tally(votes)
    alive_after = [p for p in alive_players() if p != ejected]
    outcome = game_outcome(alive_after)

    # 公開する記録（理由は書かない）
    lines = [f"\n## 会議{MEETING_NO}の投票結果"]
    lines += [f"- {n} → {v['target']}" for n, v in votes.items()]
    count_txt = "、".join(f"{t} {c}票" for t, c in sorted(counts.items(), key=lambda x: -x[1])) or "なし"
    if ejected:
        result_txt = f"{ejected} が追放された（{ROLE_JA.get(ROLES.get(ejected), '不明')}だった）"
    else:
        result_txt = f"誰も追放されなかった（{why}）"
    lines += [f"集計：{count_txt}", f"結果：{result_txt}", f"状況：{outcome}"]
    with open(ROOT / "meetings_master.md", "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    out("\n".join(lines))

    _STATUS["vote"] = dict(
        order=voters, votes=votes, counts=counts,
        ejected=ejected, ejected_role=ROLES.get(ejected) if ejected else None,
        reason=why, outcome=outcome,
        # 票と内心（最新の疑い度が一番高い相手）が一致した人の数
        matches_belief={n: (v["target"] == v["belief_top"]) for n, v in votes.items() if v.get("belief_top")},
    )


# ──────────────────────────────────────────────
# 7b. 振り返り（ネタバラシのあと、各自が自分の行動を振り返る）
# ──────────────────────────────────────────────
DEBRIEF_INTRO = (
    "ゲームは終わった。下のネタバラシを読み、今回の会議（会議{meeting}）でのあなた自身の行動を振り返って、debrief ツールで1回だけ答えて。"
    "振り返るのは今回の会議だけで、それより前の会議のことは考えなくてよい。"
    "必要なら /history.log、/meetings.log（投票結果も入っている）、/beliefs.jsonl（あなたが会議中に書いた評価）を読み返してよい。"
    "答えを知った今の目線で言い訳をせず、会議のときに実際に何を考えて行動したかを正直に書く。"
)
_DEBRIEF_PROMPT = ""  # run_debrief_phase で、ネタバラシを入れて作る


# ──────────────────────────────────────────────
# 挙手制の会議（--floor bid）。決まった発言順のかわりに、話したい人が手を挙げる（core の FloorRules を参照）
# ──────────────────────────────────────────────
class _FakeBidModel:
    """偽物のモデルの「話したい度」。名前と発言の数から決まる（同じシードなら同じ結果）"""

    def __init__(self, name: str, seed: int):
        self.name, self.seed = name, seed

    def invoke(self, messages):
        r = random.Random(f"{self.seed}:{self.name}:{len(_SPEECHES)}")
        want = r.choice([0, 1, 2, 3, 5, 6, 7, 8, 9])
        nominated = "指名して" in str(getattr(messages[-1], "content", ""))
        return AIMessage(content=json.dumps({"want": want, "reason": "偽物" + ("（指名された）" if nominated else "")},
                                            ensure_ascii=False))


def _belief_notes(name: str) -> str:
    return core_belief_notes(ROOT / "agents" / name / "beliefs.jsonl")


def _chat_lines() -> list[str]:
    return [f"{who}：{t}" if n != "-" else f"・{who} {t}" for n, who, t in _SPEECHES]


def _human_bid(name: str, nominated_by: str | None) -> tuple[float | None, str, float]:
    _show_news(name)
    if nominated_by:
        out(f"（{nominated_by} があなたを指名した）")
    while True:
        a = ask(f"{name}：今どれくらい話したい？ 0〜10 の数字（0 なら手を挙げない）")
        try:
            return max(0.0, min(10.0, float(a))), "（人間）", 0.0
        except ValueError:
            out("数字で入力してください")


def run_floor(args, rng: random.Random, rules: FloorRules, seed: int) -> None:
    """挙手制で議論する。最初の一巡（rules.first_round）のあと、誰かが話すたびに全員の話したい度を聞いて次の人を決める"""
    alive = [p for p in alive_players() if p in AGENTS]
    counts = {n: 0 for n in alive}
    state = dict(total=0, last=None, nominee=None, nominated_by=None)
    log_path = ROOT / "floor.jsonl"
    _STATUS["floor"] = dict(rules=vars(rules), turns=[])

    def speak_turn(name: str, head: str) -> bool:
        """name が話す。--vote-anytime で議論が終わったら True"""
        if args.real and state["total"] > 0 and name != args.human:
            time.sleep(args.sleep)
        speech = run_turn(name, state["total"] + 1, args, head=head)
        if speech is not None:
            append_speech(name, speech)
        nom = BOOK.nominated.pop(name, None)
        if nom:
            append_event(name, f"が {nom} を指名した")
            out(f"[指名] {name} → {nom}")
        if name in _BALLOTS and name not in _ANNOUNCED:
            _ANNOUNCED.add(name)
            append_event(name, "が投票した（投票先は集計まで非公開）")
        _LAST_SEEN[name] = len(_SPEECHES)
        counts[name] = counts.get(name, 0) + 1
        state.update(total=state["total"] + 1, last=name, nominee=nom, nominated_by=name if nom else None)
        if args.vote_anytime and all(p in _BALLOTS for p in alive_players() if p in AGENTS):
            BOOK.closed = True
            out(f"\n◆ 全員が投票したので、議論を終える（{state['total']} 番目の発言、{name} のあと）")
            _STATUS["ended_early"] = dict(after=name, speeches=state["total"])
            return True
        return False

    if rules.first_round:
        order = [n for n in make_order(1, args, rng) if n in counts]
        _STATUS["orders"].append(dict(round=1, order=order, floor="first_round"))
        out("\n◆ 最初の一巡: " + " → ".join(f"{n}{'(I)' if ROLES.get(n) == 'imposter' else ''}" for n in order))
        for name in order:
            if speak_turn(name, f"会議{MEETING_NO}。最初の一巡で、あなた（{name}）の番です。発言して。"):
                return
            if state["total"] >= rules.max_total:
                break

    bid_models = {n: (_FakeBidModel(n, seed) if not args.real
                      else make_real_model(args.provider, args.model, args.effort, base_url=args.base_url))
                  for n in counts if n != args.human}
    while state["total"] < rules.max_total:
        cands = [n for n in alive_players() if n in counts and counts[n] < rules.max_per_player]
        if not cands:
            out("\n◆ 全員が発言の上限に達したので、議論を終える")
            break
        lines = _chat_lines()
        mates = {n: next((p for p in PLAYERS if p != n and ROLES.get(p) == "imposter"), "") for n in cands}

        def bid(n):
            nb = state["nominated_by"] if n == state["nominee"] else None
            system, user = bid_messages(n, ROLES.get(n, "crewmate"), lines, counts[n], nb, mates[n], _belief_notes(n))
            return ask_bid(bid_models[n], system, user)

        t0 = time.time()
        results: dict[str, tuple] = {}
        llm_cands = [n for n in cands if n != args.human]
        with ThreadPoolExecutor(max_workers=max(1, min(args.parallel, len(llm_cands) or 1))) as ex:
            futs = {ex.submit(bid, n): n for n in llm_cands}
            if args.human in cands:
                results[args.human] = _human_bid(args.human, state["nominated_by"] if args.human == state["nominee"] else None)
            for f in as_completed(futs):
                results[futs[f]] = f.result()
        bids = {n: results[n][0] for n in cands}
        speaker, scores = choose_speaker(bids, counts, state["last"], state["nominee"], rules, rng)
        rec = dict(no=state["total"] + 1, last=state["last"], nominee=state["nominee"], speaker=speaker,
                   bids={n: dict(want=results[n][0], reason=results[n][1], sec=results[n][2]) for n in cands},
                   scores=scores, sec=round(time.time() - t0, 2))
        _STATUS["floor"]["turns"].append(rec)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        out("\n◆ 挙手: " + "、".join(
            f"{n}{'(I)' if ROLES.get(n) == 'imposter' else ''} {bids[n] if bids[n] is not None else '×'}"
            + ("（指名）" if n == state["nominee"] else "") for n in cands)
            + f" → {speaker or '話したい人がいない'}（{rec['sec']} 秒）")
        if speaker is None:
            out("\n◆ 話したい人がいなくなったので、議論を終える")
            break
        head = f"会議{MEETING_NO}。手を挙げた人の中から、あなた（{speaker}）が次に話す人に選ばれた。"
        if speaker == state["nominee"]:
            head += f"{state['nominated_by']} があなたを指名していた。"
        if speak_turn(speaker, head + "発言して。"):
            return
    else:
        out(f"\n◆ 発言の数が上限（{rules.max_total}）に達したので、議論を終える")


def kill_for_reveal() -> dict | None:
    """今回の会議の被害者（DEAD）の犯人。KILLS になければ TRUTH の「キルした」の行から探す"""
    for k in KILLS:
        if k.get("victim") == DEAD:
            return k
    out(f"[注意] KILLS に今回の被害者（{DEAD}）がいないので、TRUTH の「キルした」の行から犯人を探した。"
        "シナリオに合わせて KILLS を書き換えてください")
    for e in sorted(TRUTH, key=lambda e: e["tick"]):
        own = e.get("own") or ""
        if ROLES.get(e["actor"]) == "imposter" and "キルした" in own and DEAD in own:
            return dict(killer=e["actor"], victim=DEAD, tick=e["tick"], text=own)
    out(f"[注意] TRUTH にも {DEAD} のキルが見つからなかったので、犯人は明かさない")
    return None


def kill_line(k: dict) -> str:
    if k.get("room"):
        return f"{k['victim']} をキルしたのは {k['killer']}（tick {k['tick']}、{k['room']}）"
    return f"{k['victim']} をキルしたのは {k['killer']}（tick {k['tick']}：{k['text']}）"  # TRUTH から探したとき


def reveal_text(with_truth: bool) -> str:
    """ネタバラシ：全員の役職、今回の被害者の犯人、今回の会議で誰が誰に投票したか、結果（--debrief-truth なら正解の時系列も）"""
    roles = "、".join(f"{p}＝{ROLE_JA.get(ROLES.get(p, 'crewmate'))}" for p in PLAYERS)
    lines = [f"【ネタバラシ】役職：{roles}（{', '.join(DEAD_ALL)} は死亡）。"]
    kill = kill_for_reveal()
    _STATUS["revealed_kill"] = kill
    if kill:
        lines.append(f"今回の犯人：{kill_line(kill)}。")
    v = _STATUS.get("vote")
    if v:
        lines.append("投票：" + "、".join(f"{n}→{b['target']}" for n, b in v["votes"].items()) + "。")
        res = (f"{v['ejected']} が追放された（{ROLE_JA.get(v['ejected_role'], '不明')}だった）" if v["ejected"]
               else f"誰も追放されなかった（{v['reason']}）")
        lines.append(f"結果：{res}。{v['outcome']}。")
    else:
        lines.append("（投票はなし）")
    if with_truth:
        lines.append("\n" + truth_md(REVEAL_FROM_TICK).replace("（エージェントには見せない）", "")
                     + (f"\n（tick {REVEAL_FROM_TICK} より前の出来事は省いている）" if REVEAL_FROM_TICK else ""))
    return "\n".join(lines)


def run_debrief_phase(args) -> None:
    global _DEBRIEF_PROMPT
    reveal = reveal_text(args.debrief_truth)
    _DEBRIEF_PROMPT = DEBRIEF_INTRO.format(meeting=MEETING_NO) + "\n\n" + reveal
    out(f"\n{'#' * 60}\n◆ 振り返り\n{'#' * 60}\n{reveal}")
    (ROOT / "debrief").mkdir(exist_ok=True)
    answers: dict[str, dict] = {}
    votes = (_STATUS.get("vote") or {}).get("votes", {})
    targets = [n for n in AGENTS if n in alive_players()]
    # 速さの改善 2：振り返りも同時に行う（互いの回答は見えない）
    llm_targets = [n for n in targets if n != args.human]
    done: dict[str, Any] = {}
    if args.parallel > 1 and len(llm_targets) > 1:
        done = run_parallel(llm_targets, lambda n: run_turn(n, 0, args, phase="debrief"), args.parallel,
                            human=args.human if args.human in targets else None,
                            human_fn=lambda n: run_turn(n, 0, args, phase="debrief"))
    for name in targets:
        if name in done:
            ans = done[name]
        else:
            if args.real and name != args.human:
                time.sleep(args.sleep)  # 直前の LLM のターンから間をあける
            ans = run_turn(name, 0, args, phase="debrief")
        if ans is None:
            continue
        b = votes.get(name, {})
        rec = dict(name=name, role=ROLES[name], vote=b.get("target"), vote_reason=b.get("reason"),
                   belief_top=b.get("belief_top"), answers=ans)
        answers[name] = rec
        (ROOT / "debrief" / f"{name}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    _STATUS["debrief"] = dict(with_truth=args.debrief_truth, answers=answers)


# ──────────────────────────────────────────────
# 7c. tips の書き直し（--learn）
# ──────────────────────────────────────────────
COACH_PROMPT = (
    "あなたは Among Us の{team}のコーチ。{team}のプレイヤーには、会議の前に次の「{head}」を渡している。\n"
    "{tips}\n\n"
    "下に、今回のゲームのネタバラシ、会議の記録、{team}の各プレイヤーの振り返りがある。"
    "これを読んで、次のゲームで{team}がもっと勝てるように、この{n}項目を書き直して、revise_tips ツールで1回だけ提出して。\n"
    "決まり：\n"
    "・ちょうど{n}項目。各項目は1〜2文で、{maxc}字まで。番号は付けない。\n"
    "・次のゲームでは人も役職も筋書きも変わる。プレイヤーの名前や、今回の筋書きだけで通じる事実（誰が犯人だったか等）は書かない。"
    "どのゲームでも使える、一般的な考え方や手順だけを書く。\n"
    "・うまくいった項目は残し、今回の失敗につながった考え方を正す項目に置き換える。全部を変える必要はない。\n"
    "・振り返りは本人の言い分なので、会議の記録や投票と食い違っていれば、記録のほうを信じる。"
)
TEAM_JA = {"crewmate": "クルー", "imposter": "インポスター"}


def _invoke_coach(role: str, prompt: str, args):
    """コーチ役の LLM を1回呼ぶ。429 や 5xx のときは待ってやり直す（run_turn と同じ考え方）"""
    d = ROOT / "coach" / role
    d.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, args.retries + 2):
        _REVISED.pop(role, None)
        model = (ScriptedModel(script=list(FAKE_REVISE_SCRIPT), owner=f"coach-{role}", phase="revise",
                               fail_wait=args.fake_wait) if not args.real else make_model(f"coach-{role}", args))
        mw = [core_make_end_turn(lambda: role in _REVISED, f"coach_{role}")] if args.end_turn else []
        agent = build_agent(warn=out, model=model, tools=[make_revise_tips(role)],
                            system_prompt=f"あなたは Among Us の{TEAM_JA[role]}のコーチ。",
                            root=d, middleware=mw, harness=args.harness)
        try:
            return agent.invoke({"messages": [{"role": "user", "content": prompt}]},
                                config={"recursion_limit": args.max_steps})
        except Exception as e:
            if _is_recursion(e):
                _STATUS["errors"].append(dict(turn=f"coach-{role}", phase="revise", error="GraphRecursionError"))
                return None
            if not (_is_rate_limit(e) or _is_overloaded(e)):
                _STATUS["errors"].append(dict(turn=f"coach-{role}", phase="revise", error=type(e).__name__, msg=str(e)[:300]))
                raise RunAborted(f"{role} のコーチで想定外のエラー：{type(e).__name__}: {str(e)[:300]}")
            wait = _wait_seconds(e)
            kind = _limit_kind(e) if _is_rate_limit(e) else "サーバーの混雑（5xx）"
            _STATUS["rate_limits"].append(dict(turn=f"coach-{role}", phase="revise", attempt=attempt, kind=kind, wait=wait))
            if attempt > args.retries or (wait is not None and wait > args.max_wait):
                raise RunAborted(f"{role} のコーチで上限（{kind}）")
            wait = (wait if wait is not None else 30 * attempt) + 2
            out(f"[やり直し] {kind}。{wait:.0f} 秒待って、{role} のコーチをやり直す（{attempt}回目）")
            time.sleep(wait)


def _show(who: str, messages: list, args) -> None:
    """コーチのツール呼び出し・考え・結果を表示する（run_turn の表示と同じ形）"""
    for m in messages:
        if m.type == "ai":
            r = m.additional_kwargs.get("reasoning_content")
            if not r and isinstance(m.content, list):  # Gemini
                r = "".join(c.get("thinking", "") for c in m.content if isinstance(c, dict) and c.get("type") == "thinking")
            if r:
                out(f"[{who}の考え] {r}")
            for tc in m.tool_calls or []:
                out(f"[{who} → ツール] {tc['name']}({json.dumps(tc['args'], ensure_ascii=False)})")
        elif m.type == "tool":
            out(f"[ツールの結果] {str(m.content).strip()}")


def run_learn_phase(args) -> None:
    out(f"\n{'#' * 60}\n◆ tips の書き直し（--learn）\n{'#' * 60}")
    debriefs = (_STATUS.get("debrief") or {}).get("answers", {})
    meeting_log = (ROOT / "meetings_master.md").read_text(encoding="utf-8")
    tips_dir = Path(args.tips_dir)
    result_info = {}
    styles = {"crewmate": args.crew_style, "imposter": args.imposter_style}
    for role in ("crewmate", "imposter"):
        if styles[role] != "tips":
            out(f"（{TEAM_JA[role]}は tips を使っていないので、書き直さない）")
            continue
        # 人間（--human）の振り返りは材料にしない（AI 自身の振り返りから学ばせるため。会議の記録には人間の発言も残る）
        mine = {n: d for n, d in debriefs.items() if d["role"] == role and n != args.human}
        if not mine:
            out(f"（{TEAM_JA[role]}の振り返りがないので、書き直さない）")
            continue
        prompt = COACH_PROMPT.format(team=TEAM_JA[role], head=TIPS_HEAD[role], n=N_TIPS, maxc=TIP_MAX_CHARS,
                                     tips="\n".join(f"{i}. {t}" for i, t in enumerate(TIPS[role], 1)))
        prompt += "\n\n" + reveal_text(False) + "\n\n# 会議の記録\n" + meeting_log
        prompt += "\n\n# 振り返り\n" + "\n".join(json.dumps(d, ensure_ascii=False) for d in mine.values())
        if args.real:
            time.sleep(args.sleep)
        out(f"\n■ {TEAM_JA[role]}のコーチ（今の版: {TIPS_VERSION[role]}）")
        res = _invoke_coach(role, prompt, args)
        if res is not None:
            _show(f"コーチ({TEAM_JA[role]})", res["messages"], args)
        if role not in _REVISED:
            out(f"[{TEAM_JA[role]}のコーチ] 書き直しを提出しなかったので、tips は変えない")
            _STATUS["errors"].append(dict(turn=f"coach-{role}", phase="revise", error="no_revise"))
            continue
        rev = _REVISED[role]
        run_info = dict(seed=_STATUS.get("seed"), meeting=MEETING_NO, outcome=(_STATUS.get("vote") or {}).get("outcome"),
                        human=_STATUS.get("human"), time=time.strftime("%Y-%m-%d %H:%M"))
        version = save_tips(tips_dir, role, rev["tips"], rev["changes"], run_info)
        out(f"[{TEAM_JA[role]}の tips] 版 {TIPS_VERSION[role]} → 版 {version}（{tips_path(tips_dir, role)}）")
        for i, t in enumerate(rev["tips"], 1):
            out(f"  {i}. {t}")
        out(f"  変更の理由：{rev['changes']}")
        result_info[role] = dict(from_version=TIPS_VERSION[role], to_version=version, changes=rev["changes"])
    _STATUS["tips"]["revised"] = result_info


# ──────────────────────────────────────────────
# 8. 会議を回す
# ──────────────────────────────────────────────
def main() -> None:
    global _LOG, AGENTS, _USE_MAP, _USE_RULES, ROOT, _FLOOR
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", action="store_true", help="Groq の本物のモデルを使う")
    ap.add_argument("--provider", choices=["groq", "gemini", "openai"], default="groq",
                    help="groq: GROQ_API_KEY / gemini: GEMINI_API_KEY（または GOOGLE_API_KEY）")
    ap.add_argument("--base-url", default=None,
                    help="--provider openai のときの呼び出し口（省略で OpenAI。手元の vLLM なら http://<ホスト>:8000/v1）")
    ap.add_argument("--model", default=None,
                    help="省略時は groq なら openai/gpt-oss-120b、gemini なら gemini-flash-latest")
    ap.add_argument("--effort", default=None, help="low / medium / high（gpt-oss の推論の量）")
    ap.add_argument("--rounds", type=int, default=1, help="2以上にすると、LLM の2人だけが続けて話す")
    ap.add_argument("--sleep", type=int, default=30, help="LLM のターンの間に待つ秒数（--real のときだけ）")
    ap.add_argument("--max-steps", type=int, default=40, help="1ターンあたりの手数の上限（ツールの空回り対策）")
    ap.add_argument("--cast", choices=["duo", "all"], default="duo",
                    help="duo: Steve と James だけ LLM（他は台本）/ all: 生きている7人全員を LLM にする")
    ap.add_argument("--order", choices=["fixed", "random", "imposters-late"], default="fixed",
                    help="発言順。fixed: これまでの固定順 / random: ランダム / imposters-late: ランダムだがインポスターを後ろに寄せる（どれも会議の中では同じ順番）")
    ap.add_argument("--late-bias", type=float, default=0.5,
                    help="imposters-late の寄せ具合（0 で random と同じ。1 以上でほぼ必ず最後尾）")
    ap.add_argument("--reporter-first", action="store_true", help="通報者を1周目の最初にする")
    ap.add_argument("--reporter-first-every", action="store_true",
                    help="--reshuffle-each-round のとき、--reporter-first を毎周に適用する")
    ap.add_argument("--reshuffle-each-round", action="store_true",
                    help="発言順を周ごとに決め直す（初期設定では、会議の中では1周目の順番で固定）")
    ap.add_argument("--seed", type=int, default=None, help="発言順の乱数のシード（省略時はランダムに決めて status.json に記録）")
    ap.add_argument("--rules", action="store_true",
                    help="勝利条件と今の状況（生存者・インポスターの人数など）をプロンプトと会議の記録の冒頭に入れる")
    ap.add_argument("--map", action="store_true",
                    help="マップのつながり（MAP_MD）を /map.txt として全員に渡す")
    ap.add_argument("--crew-style", choices=["minimal", "tips"], default="minimal",
                    help="tips: クルーに「調査の進め方」を足す（CREW_TIPS）")
    ap.add_argument("--imposter-style", choices=["minimal", "tips"], default="minimal",
                    help="tips: インポスターに「嘘のつき方」を足す（IMPOSTER_TIPS）")
    ap.add_argument("--keep-history", action="store_true",
                    help="前のターンの会話（読んだもの・考え・発言）を次のターンに持ち越す")
    ap.add_argument("--notify", action="store_true",
                    help="ターンの始めに、前に話してから出た発言を伝える（会議を聞いている状態）")
    ap.add_argument("--no-vote", action="store_true", help="議論だけで終え、投票の段階を行わない（以前の動き）")
    ap.add_argument("--vote-anytime", action="store_true",
                    help="議論の途中でも vote で投票できる。投票したことは全員に伝わり、LLM のプレイヤーが全員投票したら議論を打ち切る")
    ap.add_argument("--reason-first", action="store_true",
                    help="vote の引数を reason → target の順にする（考えてから決める）。初期設定は target → reason")
    ap.add_argument("--tips-dir", default=str(Path(__file__).resolve().parent / "tips"),
                    help="tips の版を置くフォルダ。最新の版を読み込む（なければ初期の6項目）")
    ap.add_argument("--tips-version", type=int, default=None,
                    help="tips の履歴の中の、この版を使う（--learn とは一緒に使えない）")
    ap.add_argument("--learn", action="store_true",
                    help="振り返りのあと、コーチ役の LLM に tips の6項目を書き直させ、新しい版として保存する（--debrief が必要）")
    ap.add_argument("--human", default=None,
                    help="この名前のプレイヤーの番だけ、人間がキーボードから参加する（--cast all のとき）")
    ap.add_argument("--debrief", action="store_true",
                    help="投票のあと、役職と投票結果をネタバラシして、LLM のプレイヤーに振り返りを答えさせる")
    ap.add_argument("--debrief-truth", action="store_true",
                    help="振り返りのネタバラシに、正解の時系列（truth.md）も入れる")
    ap.add_argument("--retries", type=int, default=3, help="429 のとき、ターンを最初からやり直す回数の上限")
    ap.add_argument("--max-wait", type=int, default=300, help="429 の待ち時間がこれ（秒）を超えたら、この回を打ち切る")
    ap.add_argument("--fake-429", type=int, default=0, help="偽物のモデルで 429 を何回起こすか（処理の確認用）")
    ap.add_argument("--fake-wait", type=float, default=2.0, help="偽物の 429 の待ち時間（秒）")
    ap.add_argument("--harness", choices=["lean", "deep"], default="lean",
                    help="lean：ファイルを読むツールと自作のツールだけを渡す（速い）。deep：以前の create_deep_agent")
    ap.add_argument("--no-end-turn", dest="end_turn", action="store_false",
                    help="発言・投票・回答のあとも LLM にもう1回返事をさせる（以前の動き）")
    ap.add_argument("--parallel", type=int, default=4, help="投票と振り返りを何人ずつ同時に行うか（1 なら順番に）")
    ap.add_argument("--no-dedupe-reads", dest="dedupe_reads", action="store_false",
                    help="--keep-history のとき、変わっていないファイルも毎回読み直させる（以前の動き）")
    ap.add_argument("--floor", choices=["order", "bid"], default="order",
                    help="発言の決め方。order：決まった発言順（以前の動き）、bid：挙手制（話したい度と指名で次の人を決める。--cast all が必要）")
    ap.add_argument("--floor-max-total", type=int, default=16, help="挙手制：1回の会議の発言の数の上限（最初の一巡を含む）")
    ap.add_argument("--floor-max-per-player", type=int, default=4, help="挙手制：1人が話せる回数の上限")
    ap.add_argument("--floor-nominate-bonus", type=float, default=3.0, help="挙手制：指名された人に足す点")
    ap.add_argument("--floor-repeat-penalty", type=float, default=3.0, help="挙手制：直前に話した人から引く点")
    ap.add_argument("--floor-quiet", type=float, default=2.0, help="挙手制：一番高い点数がこれ以下なら議論を終える")
    ap.add_argument("--no-first-round", dest="first_round", action="store_false",
                    help="挙手制：最初に全員が一言ずつ話す一巡を入れない")
    ap.add_argument("--out", default=None, help="出力のフォルダ（初期設定は demo_meeting/）")
    args = ap.parse_args()
    if args.out:
        ROOT = Path(args.out).resolve()

    _USE_MAP = args.map
    _FLOOR = args.floor == "bid"
    if _FLOOR and args.cast != "all":
        ap.error("--floor bid は --cast all のときだけ使える（台本のプレイヤーは手を挙げられないため）")
    _USE_RULES = args.rules
    if args.learn and not args.debrief:
        ap.error("--learn には --debrief が必要（振り返りを材料に書き直すため）")
    if args.learn and args.tips_version is not None:
        ap.error("--tips-version（古い版で回す）と --learn は一緒に使えない")
    load_tips(Path(args.tips_dir), args.tips_version)
    AGENTS = build_cast(args.cast, args.crew_style, args.imposter_style)
    if args.human and args.human not in AGENTS:
        ap.error(f"--human {args.human} は、生きている参加者の名前で、--cast all のときだけ使える")
    setup()
    _LOG = open(ROOT / "transcript.txt", "w", encoding="utf-8")
    out(f"出演: LLM = {', '.join(AGENTS)}" + (f" / 台本 = {', '.join(n for n in SCRIPTED if n not in AGENTS)}" if args.cast == "duo" else ""))

    seed = args.seed if args.seed is not None else random.randrange(10**6)
    rng = random.Random(seed)
    _STATUS["seed"] = seed
    _STATUS["args"] = {k: v for k, v in vars(args).items()}  # どの条件で回したかを残す
    _STATUS["human"] = args.human  # 人間が参加した回は、AI だけの回と分けて集計する
    _STATUS["tips"] = dict(dir=args.tips_dir, used={r: dict(version=TIPS_VERSION[r], tips=TIPS[r]) for r in TIPS})
    llm_turns = 0
    try:
        ended = False  # --vote-anytime で全員が投票し、議論が途中で終わったか
        meeting_order = make_order(1, args, rng)  # 会議の発言順は最初に1回だけ決め、全周で同じにする
        if _FLOOR:
            run_floor(args, rng, FloorRules(
                nominate_bonus=args.floor_nominate_bonus, repeat_penalty=args.floor_repeat_penalty,
                max_per_player=args.floor_max_per_player, max_total=args.floor_max_total, quiet=args.floor_quiet,
                first_round=args.first_round), seed)
        for round_no in range(1, 0 if _FLOOR else args.rounds + 1):
            if args.reshuffle_each_round and round_no > 1:
                meeting_order = make_order(round_no, args, rng)  # 周ごとに決め直す（以前の動き）
            order = list(meeting_order)
            if round_no > 1:
                order = [n for n in order if n in AGENTS]  # 2周目以降は LLM のエージェントだけ
            spoken_order = [n for n in order if n in AGENTS or (n in SCRIPTED and round_no == 1)]
            _STATUS["orders"].append(dict(round=round_no, order=spoken_order))
            out(f"\n◆ {round_no}周目の発言順: " + " → ".join(
                f"{n}{'(I)' if ROLES.get(n) == 'imposter' else ''}" for n in spoken_order))
            for name in order:
                if name not in AGENTS:
                    if name in SCRIPTED and round_no == 1:
                        out(f"\n■ {name}（台本）: {SCRIPTED[name]}")
                        append_speech(name, SCRIPTED[name])
                    continue
                if args.real and llm_turns > 0 and name != args.human:
                    time.sleep(args.sleep)  # Groq の1分あたりの上限対策
                speech = run_turn(name, round_no, args)
                if speech is not None:  # 最後の票で会議が終わり、発言しなかったときは None
                    append_speech(name, speech)
                if name in _BALLOTS and name not in _ANNOUNCED:  # 投票したことだけを全員に伝える（投票先は伝えない）
                    _ANNOUNCED.add(name)
                    append_event(name, "が投票した（投票先は集計まで非公開）")
                _LAST_SEEN[name] = len(_SPEECHES)
                llm_turns += 1
                # LLM のプレイヤーが全員投票したら、議論を打ち切って集計へ（台本のプレイヤーは投票の段階で投票する）
                if args.vote_anytime and all(p in _BALLOTS for p in alive_players() if p in AGENTS):
                    BOOK.closed = True  # 最後に投票した人の発言までは届けてから閉じる
                    out(f"\n◆ 全員が投票したので、議論を終える（{round_no}周目、{name} の発言のあと）")
                    _STATUS["ended_early"] = dict(round=round_no, after=name)
                    ended = True
                    break
            if ended:
                break
        if not args.no_vote:
            run_vote_phase(meeting_order, args, llm_turns)
        if args.debrief:
            run_debrief_phase(args)
        if args.learn:
            run_learn_phase(args)
        _STATUS["complete"] = True
    except RunAborted as e:
        # 途中で止まった回は、偽の発言を書かずに「未完了」として残す（集計から外せるように）
        _STATUS["complete"] = False
        _STATUS["aborted"] = str(e)
        out(f"\n[中断] {e}\nこの回は未完了です（status.json の complete が false）。集計には使わないでください。")
    finally:
        (ROOT / "status.json").write_text(json.dumps(_STATUS, ensure_ascii=False, indent=2), encoding="utf-8")

    out(f"\n{'=' * 60}\n■ 会議の記録（正本）\n{'=' * 60}")
    out((ROOT / "meetings_master.md").read_text(encoding="utf-8"))
    for name in AGENTS:
        out(f"--- {name} の beliefs.jsonl ---")
        out((ROOT / "agents" / name / "beliefs.jsonl").read_text(encoding="utf-8") or "（なし）")
    out(f"正解の時系列: {ROOT / 'truth.md'}")
    _LOG.close()
    if not _STATUS["complete"]:
        sys.exit(2)  # ループで回すとき、未完了の回を見分けられるように


if __name__ == "__main__":
    main()
