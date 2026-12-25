"""
Among Us 2 Imposter vs 5 Crewmates — Aria Agent (7 players total)

James (Red, Imposter) + Olivia (Pink, Imposter) vs
Steve (Blue), Jason (Green), Michael (Yellow), Noah (White), Ethan (Light Blue).

Usage:
    python amongus_2_imposter_6_crewmates_Aria.py --no-parallel
    python amongus_2_imposter_6_crewmates_Aria.py --preset full --no-parallel
    python amongus_2_imposter_6_crewmates_Aria.py --config configs/rq1_2v6.yaml --no-parallel

この研究で足した変更（公式実装 Lies-We-Can-See, MIT License のスクリプトを写して変更したもの）:
    --wander               LLM を使わず全員を WanderAgent（歩き回るだけ）にする
    記録係                 reset() のあと mland を RecordingEnv で包み、<ログ>/history/ に行動履歴を残す
                           （mineland/aria/recorder。試合の最後の mland.close() で truth.md を作る）
    --meeting brain        会議・投票を会議サーバー（brain/meeting_server.py）に任せる（初期設定は aria＝公式のまま）
    --brain-url            会議サーバーの場所（初期設定 http://127.0.0.1:8765）
    --brain-crew-style / --brain-imposter-style   会議サーバーの tips の有無（minimal / tips）
    --brain-tips-dir / --brain-tips-version       tips の置き場所と版（省略すると brain/tips の最新）
    10 ステップごとの表示からルール説明の全文（task_info）を外した
    試合のループで例外が起きたら、終了する前に Traceback を表示する（os._exit で消えないように）

    会議サーバーを使う例（deepagents 環境で、brain/ から先にサーバーを起動しておく）:
        python meeting_server.py --port 8765 --env-file ../scripts/.env
        python scripts/amongus_2_imposter_6_crewmates_Aria.py --no-parallel --meeting brain --model gpt-4.1-mini
"""

import os
import random
import sys
import signal
import argparse
import base64
import time
import re
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

import numpy as np
from PIL import Image
from dotenv import load_dotenv
import cv2
import yaml

import mineland
from mineland.aria import Aria, AriaConfig
from mineland.aria.config import steve_equivalent, baseline, full
from mineland.aria.llm import MODEL_CONFIGS, get_model_config
from mineland.utils import base64_to_image


# ──────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────

PRESETS = {
    "steve": steve_equivalent,
    "baseline": baseline,
    "full": full,
}

TASK_ID = "amongus_2_imposter_6_crewmates"
CHARACTERS = [
    {"name": "James",   "role": "imposter", "color": "Red",        "teammate": "Olivia"},
    {"name": "Steve",   "role": "crewmate", "color": "Blue"},
    {"name": "Jason",   "role": "crewmate", "color": "Green"},
    {"name": "Michael", "role": "crewmate", "color": "Yellow"},
    {"name": "Olivia",  "role": "imposter", "color": "Pink",       "teammate": "James"},
    {"name": "Noah",    "role": "crewmate", "color": "White"},
    {"name": "Ethan",   "role": "crewmate", "color": "Light Blue"},
    {"name": "Martin",  "role": "crewmate", "color": "Black"},
]
PLAYER_ID_MAP = {
    "James": 1, "Steve": 2, "Jason": 3, "Michael": 4,
    "Olivia": 5, "Noah": 6, "Ethan": 7, "Martin": 8,
}


def parse_arguments():
    parser = argparse.ArgumentParser(description="Among Us (2 imposter / 5 crewmate) with Aria agents")

    parser.add_argument("--config", "-c", type=str, default=None,
                        help="YAML config file (overrides other options)")
    parser.add_argument("--task", "-t", type=str, default=TASK_ID)
    parser.add_argument("--preset", type=str, default="steve",
                        choices=list(PRESETS.keys()),
                        help="Aria preset (default: steve)")
    parser.add_argument("--condition", choices=["official", "fixed", "parity", "full"], default="parity",
                        help="実験の条件。official：公式のまま／fixed：①不具合の修正だけ／parity：①＋②人間と同じ条件（既定）／"
                             "full：①＋②＋③戦略の追加。はっきり付けたオプションは条件より優先する。"
                             "mineland/aria/conditions.py を参照（Aria のエージェントの設定を選ぶ --preset とは別）")
    parser.add_argument("--model", type=str, default="gpt-4.1-mini",
                        help="LLM model name (used for crewmates, or all if --imposter-model not set)")
    parser.add_argument("--imposter-model", type=str, default=None,
                        help="LLM model name for imposters (defaults to --model)")
    parser.add_argument("--temperature", type=float, default=None,
                        help="LLM temperature for all agents (default: 0.3)")
    parser.add_argument("--imposter-temperature", type=float, default=None,
                        help="LLM temperature for imposters only (overrides --temperature)")
    parser.add_argument("--prompt-style", type=str, default=None,
                        choices=["deterministic", "minimal"],
                        help="Override prompt style from preset")
    parser.add_argument("--memory-mode", type=str, default=None,
                        choices=["none", "window", "episodic", "semantic"])
    parser.add_argument("--memory-belief-update", type=str, default="llm",
                        choices=["rule", "llm"],
                        help="How SemanticMemory updates player beliefs (only used when memory-mode=semantic)")
    parser.add_argument("--planning-mode", type=str, default=None,
                        choices=["reactive", "shortterm", "hierarchical"])
    parser.add_argument("--reflection-mode", type=str, default=None,
                        choices=["none", "post_action", "periodic", "meeting"])
    parser.add_argument("--state-mode", type=str, default=None,
                        choices=["ego", "privileged"])
    parser.add_argument("--skill-memory", action="store_true", default=None,
                        help="Enable skill memory (requires reflection != none)")
    parser.add_argument("--no-skill-memory", dest="skill_memory", action="store_false")
    parser.add_argument("--skill-memory-sources", type=str, default=None,
                        help="Comma-separated sources for skill memory entries "
                             "(e.g. 'self' or 'self,observed'). Default = preset value.")
    parser.add_argument("--planning-policy", type=str, default=None,
                        choices=["rule", "llm"],
                        help="Planning sub-policy (rule=hardcoded priority, llm=model decides)")
    parser.add_argument("--module-policy", type=str, default=None,
                        choices=["rule", "vlm"],
                        help="Kill/report module policy (rule or vlm)")
    parser.add_argument("--vlm-kill-fallback", type=int, default=None,
                        help="After N consecutive VLM defer/stalk, force rule-based kill (0=disabled)")

    # Imposter-only architectural overrides (apply on top of the shared
    # values above when the agent's role is imposter).
    parser.add_argument("--imposter-prompt-style", type=str, default=None,
                        choices=["deterministic", "minimal"])
    parser.add_argument("--imposter-memory-mode", type=str, default=None,
                        choices=["none", "window", "episodic", "semantic"])
    parser.add_argument("--imposter-memory-belief-update", type=str, default=None,
                        choices=["rule", "llm"])
    parser.add_argument("--imposter-planning-mode", type=str, default=None,
                        choices=["reactive", "shortterm", "hierarchical"])
    parser.add_argument("--imposter-reflection-mode", type=str, default=None,
                        choices=["none", "post_action", "periodic", "meeting"])
    parser.add_argument("--imposter-skill-memory", action="store_true", default=None)
    parser.add_argument("--no-imposter-skill-memory", dest="imposter_skill_memory",
                        action="store_false")
    parser.add_argument("--imposter-skill-memory-sources", type=str, default=None)
    parser.add_argument("--imposter-planning-policy", type=str, default=None,
                        choices=["rule", "llm"])
    parser.add_argument("--parallel", action="store_true", default=True)
    parser.add_argument("--no-parallel", dest="parallel", action="store_false")
    parser.add_argument("--terminal-agent", type=str, default=None)
    parser.add_argument("--agent-save-root", type=str, default=None,
                        help="Base dir for per-agent storage (trace/images/memory). "
                             "If set, agents save to <root>/<name>; else ./RQ2/<session>/<name>.")
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--async-steps", action="store_true", default=False,
                        help="探索中、行動（コード）が終わった人から次を考える（公式は全員が終わるまで待つ）。"
                             "mineland/aria/async_steps.py を参照")
    parser.add_argument("--min-think-ticks", type=int, default=100,
                        help="--async-steps のとき、前に考えてから次に考えるまでの最短の間隔（tick。20 tick ＝ 1 秒）")
    parser.add_argument("--max-ticks", type=int, default=40000,
                        help="--async-steps のとき、この tick を超えたら試合を打ち切る"
                             "（このときは --max-steps を使わない。1ステップが 5 tick になるため）")
    parser.add_argument("--realtime", action="store_true", default=False,
                        help="探索中、LLM を裏で走らせ、考え終わるのを待たずにゲームを進める（--async-steps も有効になる）。"
                             "考え終わった人から命令を送る。mineland/aria/async_steps.py を参照")
    parser.add_argument("--realtime-wait", type=float, default=0.05,
                        help="--realtime のとき、1ステップで考え終わる人を待つ最長の秒数")
    parser.add_argument("--no-vision", dest="vision", action="store_false", default=True,
                        help="全員、LLM に画面の画像を渡さない（公式の use_vision=False）。見えている人と死体は文字で渡る")
    parser.add_argument("--mission-ticks", type=int, default=1800,
                        help="タスクの時間（ボタンを押してから完了まで）。データパック・クルーへの指示を合わせる。"
                             "公式は 1800（90 秒）。mineland/aria/game_timing.py を参照")
    parser.add_argument("--kill-cooldown", type=int, default=3600,
                        help="キルの CT（試合の開始時・会議の後・キルの後）。データパック・インポスターへの説明・記録係を合わせる。"
                             "公式は 3600（3 分）")
    parser.add_argument("--crew-tasks", type=int, default=None,
                        help="クルー 1 人のタスクの数。付けると試合ごとに割り当てを作り直す（1 人のタスクは全部違う部屋・"
                             "互いに遠い場所）。データパック・タスク勝ちの数・personal message を合わせる。"
                             "付けなければ公式の固定の割り当て（3 個）。mineland/aria/crew_tasks.py を参照")
    parser.add_argument("--task-seed", type=int, default=None,
                        help="--crew-tasks の割り当ての乱数の seed（同じ seed なら同じ割り当て）。付けなければ毎回変わる")
    parser.add_argument("--fixed-roles", action="store_true", default=False,
                        help="役職を公式の配役のまま（James と Olivia がインポスター）にする。付けなければ試合ごとに 8 人から "
                             "2 人をくじでインポスターにする（どの --condition でも同じ。mineland/aria/roles.py を参照）")
    parser.add_argument("--role-seed", type=int, default=None,
                        help="役職のくじの seed（同じ seed なら同じ配役）。付けなければ毎回変わる")
    parser.add_argument("--official-sight", action="store_true", default=False,
                        help="見え方の判定（observation_utils.js）を公式のまま（向きの南北が逆・死体を狙う高さ・raycast の例外で"
                             "見える扱い）。環境変数 MINEAMONGUS_OFFICIAL_SIGHT で mineflayer に渡す")
    parser.add_argument("--no-near-corpse", action="store_true", default=False,
                        help="通報できる距離（4 ブロック）の死体を、向きを問わず見える扱いにするのをやめる。"
                             "環境変数 MINEAMONGUS_NEAR_CORPSE で mineflayer に渡す")
    parser.add_argument("--official-report", action="store_true", default=False,
                        help="死体の通報の JS を公式のまま（死体の真上まで歩けず右クリックしないことが多い）。"
                             "付けなければ 4 ブロック以内で右クリックし、成立するまで最大 3 回。mineland/aria/report_fix.py を参照")
    parser.add_argument("--no-shadow", action="store_true", default=False,
                        help="--kill-style hunt で目撃者がいたとき、尾行せずに JS を終え、公式の VLM の確認に任せる"
                             "（付けなければ 6 ブロックあけて尾行し、相手が一人になったらキル。見失ったら終わり）")
    parser.add_argument("--official-explore", action="store_true", default=False,
                        help="インポスターの探索を公式のまま（行き先を LLM と codegen に任せる）。付けなければ、タスクの場所を"
                             "巡回の候補として LLM に見せ、選んだら決まった JS で回る。mineland/aria/patrol.py を参照")
    parser.add_argument("--official-surveillance", action="store_true", default=False,
                        help="見張りの向きを公式のまま（後ろを向いた後、前を見ずにもう一度後ろを見る）。"
                             "mineland/aria/surveillance_fix.py を参照")
    parser.add_argument("--official-emergency", action="store_true", default=False,
                        help="緊急会議を開くかの判断を公式のまま（見回して何か目に留まったときだけ、画面を見て決める）にする。"
                             "mineland/aria/emergency_call.py を参照")
    parser.add_argument("--no-glance", action="store_true", default=False,
                        help="クルーが立ち止まっている間（タスク中など）に時々振り返る見回しをやめる（公式は一方を向いたまま）。"
                             "mineland/aria/crew_watch.py を参照")
    parser.add_argument("--no-follow-watch", action="store_true", default=False,
                        help="クルーに一緒にいた人の記録（同行）を見せるのをやめる（公式にはない。--condition full のときだけ入る）。"
                             "mineland/aria/crew_watch.py を参照")
    parser.add_argument("--no-room-memory", action="store_true", default=False,
                        help="探索中に自分が最近いた部屋（直近 5 部屋と、出てから何秒か）を見せるのをやめる"
                             "（公式にはない）。mineland/aria/room_memory.py を参照")
    parser.add_argument("--official-flee", action="store_true", default=False,
                        help="キルの後に逃げると決めても、すぐ同じ死体の通報を考え直す公式の動きのままにする。"
                             "mineland/aria/flee_fix.py を参照")
    parser.add_argument("--no-kill-memory", action="store_true", default=False,
                        help="インポスターに、探索中も自分のしたキル（相手・部屋・何秒前・通報されたか）を見せるのをやめる"
                             "（公式にはない）。mineland/aria/kill_memory.py を参照")
    parser.add_argument("--no-kill-witness", action="store_true", default=False,
                        help="キルを目の前で見たクルーに、誰が殺したかを知らせて通報するかを考えさせるのと、犯人の記録に"
                             "「見られたかもしれない」と書くのをやめる（公式にはない）。mineland/aria/kill_witness.py を参照")
    parser.add_argument("--no-map-hint", action="store_true", default=False,
                        help="探索中にマップの説明（部屋ごとの歩ける点・部屋のつながり・今いる部屋）を見せるのをやめる"
                             "（公式は部屋の名前だけ）。mineland/aria/map_hint.py を参照")
    parser.add_argument("--official-progress", action="store_true", default=False,
                        help="インポスターに見せるクルー全体のタスクの進み具合を、公式どおり正確な数（5/30 など）にする。"
                             "付けなければ大まかな段階（early / mid / late。本物の Among Us のタスクバーに近い）。"
                             "どちらも数は --crew-tasks に合わせて正しく数える。mineland/aria/mission_progress.py を参照")
    parser.add_argument("--official-task-bugs", action="store_true", default=False,
                        help="データパックのタスクの不具合を公式のまま残す（キルで全員のタスクが止まる・3 番 4 番が始まらない）。"
                             "付けなければ直す。mineland/aria/datapack_fixes.py を参照")
    parser.add_argument("--official-attack-ready", action="store_true", default=False,
                        help="データパックの「アタック可能」の表示を公式のまま（CT 1200 のころの数字）にする。"
                             "既定では CT に合わせ、キルの次の tick に 0 になるようにする")
    parser.add_argument("--no-kill-escape", dest="kill_escape", action="store_false", default=True,
                        help="インポスターがキルの後に現場から逃げ、しばらく近づかないようにするのをやめる。"
                             "mineland/aria/kill_site.py を参照")
    parser.add_argument("--kill-avoid-ticks", type=int, default=1800,
                        help="キルの後、この間（か次の会議まで）は現場に近づかない")
    parser.add_argument("--kill-avoid-radius", type=float, default=25.0,
                        help="キルの現場から、この距離以内を避ける。逃げ先もこれ以上離れた場所")
    parser.add_argument("--fake-task-ticks", type=int, default=200,
                        help="インポスターのタスクのふりで、ボタンを押したあとその場にいる tick。0 なら公式の 90 秒の指示のまま。"
                             "偽タスクの一覧と座標の修正はどちらでも入る。mineland/aria/fake_task.py を参照")
    parser.add_argument("--official-fake-task", action="store_true", default=False,
                        help="インポスターのタスクのふりを公式のまま（一覧が空で mission=none になる）にする")
    parser.add_argument("--official-fake-list", action="store_true", default=False,
                        help="インポスターの偽タスクを公式どおり 20 か所全部にする。付けなければ、本家の Among Us と同じく、"
                             "クルーと同じ数（--crew-tasks、なければ 3）をクルーと同じやり方で配り、ふりをした場所は一覧から消して"
                             "全部やり終えたら最初に戻す（②。mineland/aria/crew_tasks.py・fake_task.py を参照）")
    parser.add_argument("--kill-style", choices=["hunt", "vlm"], default="hunt",
                        help="hunt：狙う相手を決めたら 1 つの JS で追いかけ（GoalFollow）、振り向いて目撃者を確かめてキルする"
                             "（目撃者がいたら次は VLM の確認に任せる）。vlm：論文どおり。mineland/aria/hunt.py を参照")
    parser.add_argument("--hunt-witness-range", type=float, default=24.0,
                        help="--kill-style hunt のとき、振り向いてこの距離以内に見通しの通る人がいれば目撃者とみなす")
    parser.add_argument("--official-kill-flow", action="store_true", default=False,
                        help="尾行（vlm_stalk）の後も、公式どおり次の1回を探索に変える。mineland/aria/kill_flow.py を参照")
    parser.add_argument("--human-view", action="store_true", default=False,
                        help="人間と同じ見え方：見えている人と死体だけを使い、尾行は最後に見た位置へ、キルの前に目撃者を確かめ、"
                             "死亡は会議で知らせる。mineland/aria/human_view.py を参照")
    parser.add_argument("--human-recent-ticks", type=int, default=600,
                        help="--human-view のとき、狙う相手はこの tick 以内に見た人から選ぶ")
    parser.add_argument("--witness-range", type=float, default=None,
                        help="--human-view のとき、キルの直前にこの距離以内で見通しの通る人がいればキルしない。"
                             "既定は 24。--module-policy vlm のときは、キルするかを VLM が画面で決めるので 0（確かめない）")
    parser.add_argument("--no-llm-timing", dest="llm_timing", action="store_false", default=True,
                        help="LLM の呼び出しの回数と時間を history/system/llm_calls.jsonl に残さない")
    parser.add_argument("--no-trust", dest="trust", action="store_false", default=True,
                        help="探索中の信頼度（0〜100）を記録しない。mineland/aria/trust.py を参照")
    parser.add_argument("--trust-interval", type=int, default=600,
                        help="探索中、同じ人の信頼度を見直すのはこの tick に1回まで")
    parser.add_argument("--human-name", type=str, default=None,
                        help="人間が 1 人まざって遊ぶ（実験には使わない）。Minecraft のアカウント名。"
                             "--human-slot の枠をこの名前に差し替え、ボットはほかの 7 人だけ立てる（mineland/aria/human_play.py）")
    parser.add_argument("--human-slot", type=str, default="Steve", help="人間が使う枠（色・スロット・立ち位置）")
    parser.add_argument("--human-role", choices=["random", "crewmate", "imposter"], default="random",
                        help="人間の役職（random ならくじのまま）")
    parser.add_argument("--human-wait-sec", type=float, default=0.0,
                        help="人間がサーバーに入るのを待つ秒数。0 なら、入ってから Enter を押すまで待つ")
    parser.add_argument("--wander", action="store_true",
                        help="LLM を使わず、全員を WanderAgent（歩き回るだけ）にする")
    parser.add_argument("--meeting", choices=["aria", "brain"], default="aria",
                        help="会議・投票を誰が行うか。brain なら会議サーバー（brain/meeting_server.py）に任せる")
    parser.add_argument("--brain-url", type=str, default="http://127.0.0.1:8765", help="会議サーバーの場所")
    parser.add_argument("--brain-crew-style", choices=["minimal", "tips"], default="minimal",
                        help="会議サーバーのクルーのプロンプト（tips なら調査の進め方を足す）")
    parser.add_argument("--brain-imposter-style", choices=["minimal", "tips"], default="minimal",
                        help="会議サーバーのインポスターのプロンプト（tips なら嘘のつき方を足す）")
    parser.add_argument("--brain-tips-dir", type=str, default=None,
                        help="会議サーバーの tips の置き場所（<役職>.json。省略すると brain/tips）。"
                             "run_batch.py --evolve-role で書き直していくときは run_batch.py が付ける")
    parser.add_argument("--brain-tips-version", type=int, default=None,
                        help="tips の何番の版を使うか（省略すると最新）。書き直した版を固定して比べるときに使う")
    parser.add_argument("--max-meeting-speaks", type=int, default=3,
                        help="Per-agent speak turns in meeting (default 3 for 7 players)")
    parser.add_argument("--floor", choices=["order", "bid", "free", "qa"], default="order",
                        help="会議の発言の決め方（--meeting brain のとき）。order：決まった順番（公式）、"
                             "bid：挙手制（会議サーバーが全員の話したい度と指名で次の人を選ぶ）、"
                             "free：自由発言（全員が同時に考え、話したい人がいつでも話す。議論は --meeting-time で終わる）、"
                             "qa：質疑型（全員の証言 → 質疑のサイクル → 全員の総括 → 投票。名指しされた人は必ず答える）")
    parser.add_argument("--qa-cycles", type=int, default=3, help="質疑型：質疑のサイクルの最大の数（0 で質疑なし）")
    parser.add_argument("--qa-speakers", type=int, default=0,
                        help="質疑型：1 サイクルで話せる人数（0 なら生存者の半数）")
    parser.add_argument("--qa-max-per-player", type=int, default=2,
                        help="質疑型：質疑で 1 人が話せる回数（名指しへの回答とパスは数えない）")
    parser.add_argument("--qa-threshold", type=float, default=5.0, help="質疑型：話したい度がこれ以上の人だけが話す（0〜10）")
    parser.add_argument("--meeting-time", type=float, default=120.0,
                        help="自由発言（--floor free）：議論の時間（秒、試合の tick で数える）。過ぎたら投票へ")
    parser.add_argument("--meeting-cooldown", type=float, default=10.0,
                        help="自由発言（--floor free）：1 人が話したあと、次に話せるまでの時間（秒）")
    parser.add_argument("--meeting-writers", type=int, default=2,
                        help="自由発言（--floor free）：同時に発言を作れる人数（0 で上限なし。上限がないと、作った発言の"
                             "多くが古くなって捨てられ、API の費用がかさむ）")
    parser.add_argument("--floor-max-total", type=int, default=16, help="挙手制：1回の会議の発言の数の上限")
    parser.add_argument("--floor-max-per-player", type=int, default=4, help="挙手制：1人が話せる回数の上限")
    parser.add_argument("--floor-quiet", type=float, default=2.0, help="挙手制：一番高い点数がこれ以下なら議論を終える")
    parser.add_argument("--no-floor-last-call", dest="floor_last_call", action="store_false", default=True,
                        help="挙手制：誰も手を挙げなかったら、最後の確認をせずにすぐ議論を終える")
    parser.add_argument("--no-floor-first-round", dest="floor_first_round", action="store_false",
                        help="挙手制：最初に全員が一言ずつ話す一巡を入れない")
    parser.add_argument("--verbose", action="store_true", default=False)
    parser.add_argument("--instance-id", type=int, default=0,
                        help="Isolate concurrent games in one container: offsets ports "
                             "(server 25565+id, mineflayer 21301+id) and uses a private world dir.")

    return parser.parse_args()


args = parse_arguments()


class _EarlyTee:
    """main.log を開く前の表示（[Condition]・[Roles] など）も、開いた後で main.log に書き写す"""
    def __init__(self, stream):
        self.stream, self.lines = stream, []
    def write(self, s):
        self.lines.append(s)
        return self.stream.write(s)
    def flush(self):
        self.stream.flush()


_early_stdout = sys.stdout = _EarlyTee(sys.stdout)
# ── 実験の条件（--condition）：①②③の変更の組をまとめて決める（mineland/aria/conditions.py） ──
from mineland.aria import conditions as _conditions  # noqa: E402
_condition_rows = _conditions.apply(args, args.condition, sys.argv[1:])
print(_conditions.render(args.condition, _condition_rows))
if args.realtime:
    args.async_steps = True  # --realtime は --async-steps の進め方を、待たずに回すもの
if args.human_view:
    # --human-view は privileged の state_builder（見た人の位置を覚えておく）の上に、見え方の絞りをかける。
    # ego は位置の表と「一番近い人」を持たず、ルールのプランナーのインポスターがキルしなくなるので使わない
    if args.state_mode == "ego":
        print("[HumanView] --state-mode ego の代わりに privileged に見え方の絞りをかける")
    args.state_mode = "privileged"


def default_temperature_for_model(model: str) -> float:
    cfg = get_model_config(model)
    if cfg:
        if cfg.temperature_fixed is not None:
            return cfg.temperature_fixed
        return cfg.default_temperature
    if model.startswith("gpt-5"):
        return 1.0
    if model.startswith("qwen"):
        return 0.7
    return 0.3


def validate_model_or_exit(model: str) -> None:
    if model in MODEL_CONFIGS:
        return
    print(
        f"[ERROR] Unknown Aria model: {model}\n"
        f"Available models: {', '.join(MODEL_CONFIGS.keys())}"
    )
    sys.exit(1)


validate_model_or_exit(args.model)
if args.imposter_model:
    validate_model_or_exit(args.imposter_model)


# ──────────────────────────────────────────────────────────────
# Config resolution
# ──────────────────────────────────────────────────────────────

from mineland.aria import game_timing  # タスクの時間とキルの CT を合わせる（--mission-ticks / --kill-cooldown）


def load_personal_message(agent_name, task_id):
    """Load personal message from file."""
    path = os.path.join(os.path.dirname(__file__),
                        "personal_messages", task_id, f"{agent_name}.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


# ── 人間がまざる（--human-name）：前の試合で人間の名前に変えたデータパックを、まず元の名前に戻す（毎試合） ──
from mineland.aria import human_play as _human  # noqa: E402
_FUNCS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", game_timing.FUNCTIONS_REL)
_restored = _human.restore_datapack(_FUNCS_DIR)
if _restored:
    print(f"[Human] 前の試合の人間の名前（{_restored['name']}）を、データパックの {len(_restored['files'])} ファイルで "
          f"{_restored['slot']} に戻した")
HUMAN = None
if args.human_name and args.floor == "qa":
    raise SystemExit("[Floor] 質疑型（--floor qa）は、人間が参加する試合ではまだ使えない。--floor free にする")
if args.human_name:
    _err = _human.check_name(args.human_name, args.human_slot, [c["name"] for c in CHARACTERS])
    if _err:
        raise SystemExit(f"[Human] {_err}")
    HUMAN = {"name": args.human_name, "slot": args.human_slot}

# ── 役職のくじ（既定。--fixed-roles なら公式の James・Olivia）：personal message・タスク・データパックより先に決める ──
from mineland.aria import roles as _roles  # noqa: E402
if not args.fixed_roles:
    if args.role_seed is None:
        args.role_seed = random.randrange(10 ** 6)
    CHARACTERS = _roles.draw(CHARACTERS, seed=args.role_seed)
    print(f"[Roles] くじ（seed {args.role_seed}）：{_roles.describe(CHARACTERS)}")
else:
    print(f"[Roles] 公式の配役のまま（--fixed-roles）：{_roles.describe(CHARACTERS)}")
if HUMAN and args.human_role != "random":
    CHARACTERS = _human.force_role(CHARACTERS, HUMAN["slot"], args.human_role, seed=args.role_seed)
    print(f"[Human] 人間（{HUMAN['slot']} の枠）の役職を {args.human_role} にした：{_roles.describe(CHARACTERS)}")
PERSONAL_BASE = _roles.personal_messages(CHARACTERS, lambda n: load_personal_message(n, args.task))

# ── クルーのタスクの割り当て（--crew-tasks）：personal message を作る前に決める ──
from mineland.aria import crew_tasks  # noqa: E402
from mineland.aria.fake_task import parse_locations as _parse_locations  # noqa: E402

# 20 か所の座標は公式のインポスターの personal message（James.txt）にある
TASK_LOCATIONS = _parse_locations(load_personal_message(_roles.IMPOSTER_TEMPLATE, args.task)) or {}
CREW_TASKS = None
if args.crew_tasks is not None:
    if args.task_seed is None:
        args.task_seed = random.randrange(10 ** 6)
    if not TASK_LOCATIONS:
        raise SystemExit("[CrewTasks] インポスターの personal message にタスクの場所（All mission locations）がない")
    CREW_TASKS = crew_tasks.assign([c["name"] for c in CHARACTERS if c["role"] == "crewmate"],
                                   args.crew_tasks, TASK_LOCATIONS, seed=args.task_seed)
elif not args.fixed_roles:
    # 公式の 6 組（1 人 3 個）を今の配役に回す（インポスターになった人の組を、クルーになった人へ）
    CREW_TASKS = _roles.official_tasks(CHARACTERS, _roles.official_missions(
        lambda n: load_personal_message(n, args.task), [c["name"] for c in CHARACTERS]))
# ── インポスターの偽タスク：クルーと同じ数をクルーと同じやり方で配る（--official-fake-list なら公式の 20 か所全部） ──
IMPOSTER_FAKES = None
if not args.official_fake_list and TASK_LOCATIONS:
    if args.task_seed is None:
        args.task_seed = random.randrange(10 ** 6)
    IMPOSTER_FAKES = crew_tasks.assign_fake([c["name"] for c in CHARACTERS if c["role"] == "imposter"],
                                            args.crew_tasks or 3, TASK_LOCATIONS, seed=args.task_seed)


def build_aria_config(char: dict, model: str, preset_name: str, overrides: dict) -> AriaConfig:
    """Build AriaConfig for one character, applying overrides from YAML/CLI."""
    preset_fn = PRESETS[preset_name]
    kwargs = {
        "role": char["role"],
        "bot_name": char["name"],
        "llm_model": model,
        "vlm_model": model,
        "all_players": [{"name": c["name"], "color": c["color"]} for c in CHARACTERS],
        "player_id_map": PLAYER_ID_MAP,
        "personal_message": crew_tasks.fake_personal_message(crew_tasks.personal_message(
            game_timing.personal_message(PERSONAL_BASE.get(char["name"]), args.kill_cooldown),
            CREW_TASKS.get(char["name"]) if CREW_TASKS else None, TASK_LOCATIONS),
            IMPOSTER_FAKES.get(char["name"]) if IMPOSTER_FAKES else None, TASK_LOCATIONS),
        "teammate_imposter": char.get("teammate"),
    }
    for key, val in overrides.items():
        if val is not None:
            kwargs[key] = val
    if not args.vision:
        kwargs["use_vision"] = False   # 役職で条件がずれないよう、全員そろえる

    if kwargs.get("planning_mode") == "hierarchical":
        kwargs.setdefault("planning_policy", "llm")

    return preset_fn(**kwargs)


if args.config:
    with open(args.config, "r") as f:
        yaml_cfg = yaml.safe_load(f)
    task_id = yaml_cfg.get("task_id", TASK_ID)
    agents_yaml = yaml_cfg["agents"]
else:
    task_id = args.task
    agents_yaml = None

cli_overrides = {
    "prompt_style": args.prompt_style,
    "memory_mode": args.memory_mode,
    "memory_belief_update": args.memory_belief_update,
    "planning_mode": args.planning_mode,
    "planning_policy": args.planning_policy,
    "reflection_mode": args.reflection_mode,
    "state_mode": args.state_mode,
    "module_policy": args.module_policy,
    "use_skill_memory": args.skill_memory,
    "vlm_kill_fallback": args.vlm_kill_fallback,
    "temperature": args.temperature,
}
if args.skill_memory_sources is not None:
    cli_overrides["skill_memory_sources"] = [
        s.strip() for s in args.skill_memory_sources.split(",") if s.strip()
    ]

imposter_cli_overrides = {
    "prompt_style": args.imposter_prompt_style,
    "memory_mode": args.imposter_memory_mode,
    "memory_belief_update": args.imposter_memory_belief_update,
    "planning_mode": args.imposter_planning_mode,
    "planning_policy": args.imposter_planning_policy,
    "reflection_mode": args.imposter_reflection_mode,
    "use_skill_memory": args.imposter_skill_memory,
}
if args.imposter_skill_memory_sources is not None:
    imposter_cli_overrides["skill_memory_sources"] = [
        s.strip() for s in args.imposter_skill_memory_sources.split(",") if s.strip()
    ]


def overrides_for_role(role: str) -> dict:
    """Base overrides + imposter-specific overrides when applicable."""
    merged = dict(cli_overrides)
    if role == "imposter":
        for k, v in imposter_cli_overrides.items():
            if v is not None:
                merged[k] = v
    return merged

# ──────────────────────────────────────────────────────────────
# Logging setup
# ──────────────────────────────────────────────────────────────

run_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
if args.instance_id:
    # Keep concurrent instances from colliding on a same-second output path.
    run_time = f"{run_time}_inst{args.instance_id}"
game_session_time = run_time
# Unify run-level logs (main.log, per-agent .log, token_usage, configs) under
# --agent-save-root (RQ2/case/trial/matchup/<ts>) so copying RQ2 alone carries
# everything. Fall back to the standalone ./logs tree when no save-root is given.
log_base_dir = args.agent_save_root if args.agent_save_root else os.path.join("./logs", task_id, f"aria_{args.preset}", run_time)
os.makedirs(log_base_dir, exist_ok=True)

main_log_path = os.path.join(log_base_dir, "main.log")
main_log_file = open(main_log_path, "w", buffering=1)
sys.stdout = _early_stdout.stream
main_log_file.write("".join(_early_stdout.lines))   # ログを書き始める前に出した行

thread_local = threading.local()


class Tee:
    def __init__(self, *streams):
        self.streams = streams
    def write(self, s):
        for st in self.streams:
            st.write(s)
            st.flush()
    def flush(self):
        for st in self.streams:
            st.flush()


class ThreadAwareWriter:
    def __init__(self, default_writer, attr_name):
        self.default_writer = default_writer
        self.attr_name = attr_name
    def write(self, s):
        w = getattr(thread_local, self.attr_name, None) or self.default_writer
        return w.write(s)
    def flush(self):
        w = getattr(thread_local, self.attr_name, None) or self.default_writer
        w.flush()


default_stdout = Tee(sys.__stdout__, main_log_file)
default_stderr = Tee(sys.__stderr__, main_log_file)
sys.stdout = ThreadAwareWriter(default_stdout, "stdout_writer")
sys.stderr = ThreadAwareWriter(default_stderr, "stderr_writer")

print("Logging started.")
print("Main log file:", main_log_path)

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
api_key = os.getenv("OPENAI_API_KEY")
if api_key:
    os.environ["OPENAI_API_KEY"] = api_key


# ──────────────────────────────────────────────────────────────
# Image utils
# ──────────────────────────────────────────────────────────────

def to_hwc_rgb(arr: np.ndarray) -> np.ndarray:
    a = np.asarray(arr)
    if a.size == 0 or a.ndim < 2:
        raise ValueError(f"Invalid image shape: {a.shape}")
    if a.ndim == 3 and a.shape[-1] in (3, 4):
        a = a[..., :3]
    elif a.ndim == 3 and a.shape[0] in (3, 4):
        a = np.transpose(a, (1, 2, 0))[..., :3]
    else:
        raise ValueError(f"Unsupported shape: {a.shape}")
    if np.issubdtype(a.dtype, np.floating):
        a = (a * 255.0).clip(0, 255).astype(np.uint8) if a.max() <= 1.0 + 1e-6 else a.clip(0, 255).astype(np.uint8)
    return a.astype(np.uint8)


# ──────────────────────────────────────────────────────────────
# Create environment
# ──────────────────────────────────────────────────────────────

agents_config_raw = [
    {"name": c["name"], "role": c["role"], "color": c["color"]}
    for c in CHARACTERS
]

def free_instance_ports(instance_id: int) -> None:
    """Kill only the processes holding THIS instance's ports.

    Replaces the old name-matching pkill, which would also kill every other
    game running in the same container.
    """
    import subprocess
    ports = [25565 + instance_id, 21301 + instance_id, 25575 + instance_id]
    for port in ports:
        subprocess.run(
            f"lsof -ti tcp:{port} | xargs -r kill -9",
            shell=True, stderr=subprocess.DEVNULL,
        )
    time.sleep(2)


free_instance_ports(args.instance_id)

# ── タスクの時間とキルの CT：試合のワールドにコピーされる前に、データパックの数字を書き換える ──
_timing_hits = game_timing.patch_datapack(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", game_timing.FUNCTIONS_REL),
    args.mission_ticks, args.kill_cooldown, fix_attack_ready=not args.official_attack_ready)
print(f"[Timing] {game_timing.describe(args.mission_ticks, args.kill_cooldown)}："
      f"データパックのタスク {_timing_hits['mission']} か所・キルの CT {_timing_hits['kill_cd']} か所・"
      f"アタック可能の表示 {_timing_hits['ready']} か所を合わせた・スコアの中継 {_timing_hits['relay']} 行"
      + ("（アタック可能の表示は公式のまま・中継なし）" if args.official_attack_ready else ""))
if _timing_hits["mission"] != 20 or _timing_hits["kill_cd"] != 3 or _timing_hits["ready"] != 2 \
        or (not args.official_attack_ready and _timing_hits["relay"] != 2):
    print("[Timing] 警告：データパックの書き換えた数が想定（タスク 20・キルの CT 3・アタック可能の表示 2・中継 2）と違う")

_crew_hits = crew_tasks.patch_datapack(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", game_timing.FUNCTIONS_REL), CREW_TASKS)
if CREW_TASKS:
    _n = args.crew_tasks or crew_tasks.OFFICIAL_TASKS_PER_CREW
    print(f"[CrewTasks] クルー 1 人 {_n} 個（" + (f"seed {args.task_seed}" if args.crew_tasks else "公式の 6 組を配役に合わせて回した")
          + f"）：データパックの割り当て {_crew_hits['give']} 個・"
          f"タスク勝ちの数 {_crew_hits['win']} か所を合わせた")
    for _line in crew_tasks.describe(CREW_TASKS, TASK_LOCATIONS):
        print(f"[CrewTasks]   {_line}")
    if _crew_hits["give"] != _n * len(CREW_TASKS) or _crew_hits["win"] < 3:
        print("[CrewTasks] 警告：データパックの書き換えた数が想定と違う（give5.mcfunction・tick.mcfunction を確かめて）")
else:
    print(f"[CrewTasks] 公式の固定の割り当て（1 人 3 個）。タスク勝ちの数 {_crew_hits['win']} か所を 3 に戻した")

# ── 役職：データパックの「tag <名前> add Imposter」をくじの配役に合わせる（--fixed-roles なら James・Olivia に戻る） ──
_role_hits = _roles.patch_assign(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                              game_timing.FUNCTIONS_REL, "assign.mcfunction"), CHARACTERS)
print(f"[Roles] データパックのインポスターの行 {_role_hits['imposter']} 行を {'・'.join(_roles.imposters(CHARACTERS))} にした")
if _role_hits["imposter"] != _roles.N_IMPOSTERS or _role_hits["crew_by_name"]:
    print(f"[Roles] 警告：assign.mcfunction が想定（Imposter の行 2・名前で書いた crew の行 0）と違う "
          f"（{_role_hits}）。役職がデータパックとずれている恐れ")

# ── データパックのタスクの不具合（キルで全員のタスクが止まる・3 番 4 番が始まらない）を直す ──
from mineland.aria import datapack_fixes  # noqa: E402
_fix_hits = datapack_fixes.patch(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", game_timing.FUNCTIONS_REL),
    enable=not args.official_task_bugs)
if args.official_task_bugs:
    print("[TaskFix] データパックのタスクの不具合は公式のまま（--official-task-bugs）")
else:
    print(f"[TaskFix] 死体の処理 {_fix_hits['spawn']} 行（@a→@s）・タスクの開始 {_fix_hits['start']} ファイル（3・4 番）・"
          f"止まったタスクの後始末 {_fix_hits['tick']} 行を直した")
    _left = datapack_fixes.remaining_merged(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", game_timing.FUNCTIONS_REL, "missions", "start"))
    if _fix_hits["spawn"] != 20 or _left or _fix_hits["tick"] != 3:
        print(f"[TaskFix] 警告：想定（死体の処理 20・後始末 3・コメントにくっついたコマンドの残り 0）と違う（残り {_left}）")

# ── 見え方の判定（observation_utils.js）：mineflayer は環境変数を受け継ぐので、起動の前に決める ──
os.environ["MINEAMONGUS_OFFICIAL_SIGHT"] = "1" if args.official_sight else "0"
os.environ["MINEAMONGUS_NEAR_CORPSE"] = "0" if args.no_near_corpse else "1"
print("[Sight] 見え方の判定：" + ("公式のまま（向きの南北が逆・死体を狙う高さ 1.5・raycast の例外で見える扱い）"
                               if args.official_sight else "直した版（向き・死体の高さ 2.0・raycast の例外は見えない扱い）")
      + "／4 ブロック以内の死体は向きを問わない：" + ("入れない" if args.no_near_corpse else "入れる"))

# ── 人間がまざる：役職・タスク・時間の書き換えを元の名前で済ませたあとに、枠の名前を人間の名前に差し替える ──
if HUMAN:
    _slot, _hname = HUMAN["slot"], HUMAN["name"]
    _hfiles = _human.patch_datapack(_FUNCS_DIR, _slot, _hname)
    print(f"[Human] データパックの {len(_hfiles)} ファイルで {_slot} を {_hname} にした（{', '.join(_hfiles)}）")
    _htasks = (CREW_TASKS or {}).get(_slot) or (IMPOSTER_FAKES or {}).get(_slot)
    _hfake = not (CREW_TASKS or {}).get(_slot)
    CHARACTERS = _human.swap_characters(CHARACTERS, _slot, _hname)
    PLAYER_ID_MAP = _human.swap_keys(PLAYER_ID_MAP, _slot, _hname)
    CREW_TASKS = _human.swap_keys(CREW_TASKS, _slot, _hname)
    IMPOSTER_FAKES = _human.swap_keys(IMPOSTER_FAKES, _slot, _hname)
    PERSONAL_BASE = {k: _human.swap_text(v, _slot, _hname) for k, v in PERSONAL_BASE.items()}
    HUMAN["role"] = next(c["role"] for c in CHARACTERS if c["name"] == _hname)
    _places = {}
    for _t in (_htasks or []):
        _xyz = TASK_LOCATIONS.get(int(_t))
        _places[int(_t)] = (f"{crew_tasks._room(_xyz) or '?'} {_xyz[0]},{_xyz[1]},{_xyz[2]}" if _xyz else None)
    HUMAN["intro"] = _human.intro_lines(_hname, _slot, CHARACTERS, _htasks, _places, fake=_hfake)
    # 人間の画面：右のサイドバーに自分のタスク・上に進み具合。全員の状態（sidebar・Tab・say・名前タグ）は人間から隠す
    _hrooms = {int(_t): crew_tasks._room(TASK_LOCATIONS.get(int(_t))) for _t in (_htasks or [])}
    _hmate = next((c.get("teammate") for c in CHARACTERS if c["name"] == _hname), None)
    _hspots = {int(_t): (TASK_LOCATIONS[int(_t)][0], TASK_LOCATIONS[int(_t)][2])
               for _t in (_htasks or []) if TASK_LOCATIONS.get(int(_t))}
    _hud = _human.patch_hud(_FUNCS_DIR, _hname, HUMAN["role"], _htasks or [], _hrooms, _hmate, _hspots)
    print(f"[Human] 人間の画面：タスクのサイドバー・" + ("進み具合のバー・" if HUMAN["role"] == "crewmate" else "")
          + f"左手の地図（印 {len(_hspots)} 個）・いまいる部屋・"
          + f"ミッションの通知 {_hud['say']} 行を人間以外へ・Tab の一覧 {_hud['list']} 行を隠した")
    if _hud["say"] != 21 or _hud["list"] != 20 or not _hud["tick"] or not _hud["map"]:
        print("[Human] 警告：データパックの書き換えた数が想定（通知 21・Tab 20・tick 1・地図 1）と違う")
    # ボットは人間の枠を除いた 7 人だけ立てる
    agents_config_raw = [c for c in agents_config_raw if c["name"] != _slot]

mland = mineland.make(
    task_id=task_id,
    agents_count=len(agents_config_raw),
    agents_config=agents_config_raw,
    world_type="amongus_2im",
    headless=False,
    image_size=(360, 640),
    enable_auto_pause=False,
    instance_id=args.instance_id,
)

# ──────────────────────────────────────────────────────────────
# Initialize Aria agents
# ──────────────────────────────────────────────────────────────

agents = []
all_players = [{"name": c["name"], "color": c["color"]} for c in CHARACTERS]

print(f"\n{'='*60}")
print(f"  Initializing Aria Agents (preset={args.preset})")
print(f"{'='*60}")

for i, char in enumerate(CHARACTERS):
    if HUMAN and char["name"] == HUMAN["name"]:
        print(f"  {char['name']:10s} ({char['role']:10s}): 人間（{HUMAN['slot']} の枠）")
        continue
    if args.wander:  # LLM を使わず、歩き回るだけ
        from mineland.aria.wander_agent import WanderAgent
        agent = WanderAgent(char["name"], char["role"])
        agents.append(agent)
        print(f"  {char['name']:10s} ({char['role']:10s}): {agent.config.summary()}")
        continue
    role_overrides = overrides_for_role(char["role"])
    if agents_yaml and i < len(agents_yaml):
        agent_yaml = agents_yaml[i]
        default_model = args.imposter_model if (args.imposter_model and char["role"] == "imposter") else args.model
        model = agent_yaml.get("model", default_model)
        preset = agent_yaml.get("preset", args.preset)
        skip_keys = {"name", "role", "color", "model", "preset"}
        per_agent_overrides = {k: v for k, v in agent_yaml.items() if k not in skip_keys}
        for k, v in role_overrides.items():
            if v is not None:
                per_agent_overrides[k] = v
        if char["role"] == "imposter" and args.imposter_temperature is not None:
            per_agent_overrides["temperature"] = args.imposter_temperature
    else:
        model = (args.imposter_model or args.model) if char["role"] == "imposter" else args.model
        preset = args.preset
        per_agent_overrides = dict(role_overrides)

    if per_agent_overrides.get("temperature") is None:
        per_agent_overrides["temperature"] = default_temperature_for_model(model)

    if char["role"] == "imposter" and args.imposter_temperature is not None:
        per_agent_overrides["temperature"] = args.imposter_temperature

    if args.agent_save_root:
        agent_save_path = os.path.join(args.agent_save_root, char['name'])
    else:
        agent_save_path = f"./RQ2/{game_session_time}/{char['name']}"

    try:
        config = build_aria_config(char, model, preset, per_agent_overrides)
        config.save_path = agent_save_path
        agent = Aria(config)
        agents.append(agent)
        print(f"  {char['name']:10s} ({char['role']:10s}): {config.summary()}")
    except Exception as e:
        print(f"  [ERROR] Failed to create {char['name']}: {e}")
        sys.exit(1)

print(f"\n  Total: {len(agents)} Aria agents initialized\n")

# ──────────────────────────────────────────────────────────────
# Reset environment
# ──────────────────────────────────────────────────────────────

if HUMAN:
    print(f"\n{'='*60}\n  [Human] Minecraft Java 版 1.19 で <VM の IP>:25565 に {HUMAN['name']} で入ってください")
    for _line in HUMAN["intro"]:
        print(f"  {_line}")
    if args.human_wait_sec > 0 or not sys.stdin.isatty():
        _w = args.human_wait_sec or 60.0
        print(f"  {_w:g} 秒待ってから試合を始める\n{'='*60}", flush=True)
        time.sleep(_w)
    else:
        input(f"  入ったら Enter を押すと試合が始まる\n{'='*60}\n")

obs = mland.reset()
agents_count = len(obs)
agents_name = [obs[i]["name"] for i in range(agents_count)]
active_agents = min(agents_count, len(agents))
ROLE_OF = {c["name"]: c["role"] for c in CHARACTERS}   # ボットの番号（agents_name の順）と CHARACTERS の順はずれうる（人間がまざるとき）
if HUMAN and getattr(mland, "server_manager", None) is not None:
    mland.server_manager.execute(f"function mypack:{_human.SETUP_FN}")
    for _cmd in _human.tellraw_commands(HUMAN["name"], HUMAN["intro"]):
        mland.server_manager.execute(_cmd)
    print(f"[Human] {HUMAN['name']} に役職とタスクをゲームの中で知らせた")

# ── 記録係：各エージェントの行動履歴を <ログ>/history/agents/<名前>/history.log に書く ──
from mineland.aria.recorder import RecordingEnv, RunHistory
from mineland.aria.recorder.recorder import RecorderConfig

history_dir = os.path.abspath(os.path.join(log_base_dir, "history"))
_conditions.save(os.path.join(history_dir, "system", "condition.json"), args.condition, _condition_rows, sys.argv[1:])
mland = RecordingEnv(
    mland,
    RunHistory(history_dir, roles={c["name"]: c["role"] for c in CHARACTERS}),
    names=agents_name[:active_agents],
    agents=agents[:active_agents],
    config=RecorderConfig(cooldown_ticks=args.kill_cooldown,
                          kill_witness=not args.no_kill_witness and not args.wander),
)
mland.record(obs)  # reset() の観測（スタート地点）も記録する
mland.history.write_system(0, "roles", ("役職のくじ" + (f"（seed {args.role_seed}）" if args.role_seed is not None else "")
                           if not args.fixed_roles else "公式の配役（--fixed-roles）") + "：" + _roles.describe(CHARACTERS),
                           {"seed": args.role_seed, "fixed": bool(args.fixed_roles),
                            "imposters": _roles.imposters(CHARACTERS)})
if CREW_TASKS:
    mland.history.write_system(0, "crew_tasks", f"crew tasks (seed {args.task_seed}): "
                               + "; ".join(crew_tasks.describe(CREW_TASKS, TASK_LOCATIONS)),
                               {"seed": args.task_seed, "tasks": CREW_TASKS})
if IMPOSTER_FAKES:
    mland.history.write_system(0, "fake_tasks", "imposter fake tasks: " + "; ".join(
        f"{n}: {crew_tasks.describe_fake(ms, TASK_LOCATIONS)}" for n, ms in IMPOSTER_FAKES.items()),
        {"seed": args.task_seed, "fakes": IMPOSTER_FAKES})
    for _n, _ms in IMPOSTER_FAKES.items():   # 本人の history.log にも（会議サーバーが読むので、会議の嘘も一覧と合う）
        mland.history.write_line(_n, 0, "fake_tasks", "偽タスクとして配られた（こなしたふりをする場所）："
                                 + crew_tasks.describe_fake(_ms, TASK_LOCATIONS), data={"fakes": _ms})
    for _n, _ms in IMPOSTER_FAKES.items():
        print(f"[FakeTask] {_n} の偽タスク：{crew_tasks.describe_fake(_ms, TASK_LOCATIONS)}")
if args.llm_timing:
    # 計画の 0：LLM の呼び出しの回数と時間を history/system/llm_calls.jsonl・decisions.jsonl に残す
    from mineland.aria import llm_timing
    if llm_timing.install(os.path.join(history_dir, "system"), lambda: mland._last_tick):
        print(f"[LLMTiming] LLM の呼び出しを記録する（集計: python -m mineland.aria.llm_timing {history_dir}）")
print(f"[Recorder] 行動履歴: {history_dir}")
if not args.vision:
    print("[Vision] 全員、LLM に画面の画像を渡さない（--no-vision、公式の use_vision=False）")

# ── タスクの時間：クルーのタスクの指示の「90 秒」を --mission-ticks に合わせる ──
if not args.wander:
    game_timing.install_mission_plan(agents[:active_agents], args.mission_ticks)

# ── インポスターのタスクのふり：mineland/aria/fake_task.py ──
if not args.official_fake_task and not args.wander:
    from mineland.aria import fake_task
    _faked = fake_task.install(agents[:active_agents], fake_task.FakeTaskConfig(stay_ticks=args.fake_task_ticks,
                                                                                cycle=IMPOSTER_FAKES is not None))
    print(f"[FakeTask] {', '.join(_faked) or '誰も'} のタスクのふりを直す（"
          + ("配られた偽タスクから選び、ふりをした場所は消して全部終えたら最初に戻す、" if IMPOSTER_FAKES
             else "偽タスクの 20 か所から選ぶ、")
          + (f"ボタンの前に {args.fake_task_ticks} tick）" if args.fake_task_ticks > 0 else "立ち止まりは公式どおり 1800 tick）"))

# ── 人間と同じ見え方（--human-view）：mineland/aria/human_view.py ──
if args.human_view and not args.wander:
    from mineland.aria import human_view
    if args.witness_range is None:
        # キルするかの判断は一か所に：VLM のキルは画面で目撃者を見て決めるので、JS では確かめ直さない
        args.witness_range = 0.0 if args.module_policy == "vlm" else 24.0
    human_view.install(agents[:active_agents], human_view.HumanViewConfig(
        recent_ticks=args.human_recent_ticks, witness_range=args.witness_range))
    print(f"[HumanView] 見えている人と死体だけを使う（狙うのは {args.human_recent_ticks} tick 以内に見た人、"
          + (f"目撃者の確認 {args.witness_range:.0f} ブロック）" if args.witness_range > 0
             else "目撃者の確認は JS ではしない）")
          + "。LLM に見せる位置は記憶の古さで書き分け、探索の JS には記憶の座標を渡す")

# ── キルの流れ：尾行の後に探索へ変えない（mineland/aria/kill_flow.py） ──
if not args.official_kill_flow and not args.wander:
    from mineland.aria import kill_flow
    _kf = kill_flow.install(agents[:active_agents])
    print(f"[KillFlow] {', '.join(_kf) or '誰も'}：尾行の後は探索に変えない（目撃者・遠すぎ・見失ったときは公式どおり）")

# ── 狩りの JS（--kill-style hunt）：mineland/aria/hunt.py ──
if args.kill_style == "hunt" and not args.wander:
    from mineland.aria import hunt
    _hunters = hunt.install(agents[:active_agents], hunt.HuntConfig(witness_range=args.hunt_witness_range,
                                                                    shadow=not args.no_shadow))
    print(f"[Hunt] {', '.join(_hunters) or '誰も'}：狙う相手を GoalFollow で追い、振り向いて "
          f"{args.hunt_witness_range:.0f} ブロック以内に誰もいなければキル"
          + ("（目撃者がいたら次は VLM の確認）" if args.no_shadow
             else "（目撃者がいたら 6 ブロックあけて尾行し、一人になったらキル。見失ったら終わり）"))

# ── 見張りの向き（mineland/aria/surveillance_fix.py） ──
from mineland.aria import surveillance_fix  # noqa: E402
if surveillance_fix.install(enable=not args.official_surveillance):
    print("[Surveillance] " + ("見張りの向きは公式のまま（--official-surveillance）" if args.official_surveillance
                               else "見張りは後ろを見てから元の向きに戻って前を見る"))
else:
    print("[Surveillance] 警告：見張りの向きの表（_SCAN_DIRS）が想定と違うので触らなかった")

# ── 緊急会議を開く判断（mineland/aria/emergency_call.py） ──
if not args.official_emergency and not args.wander:
    from mineland.aria import emergency_call
    _ec = emergency_call.install(agents[:active_agents], history_dir)
    print(f"[Emergency] {', '.join(_ec)}：緊急会議を開くかを、自分の信頼度・前の会議・自分の記録も見て決める"
          "（信頼度が大きく下がったときも考える。1 人 1 回まで）" if _ec else
          "[Emergency] 警告：公式の緊急会議の判断が想定と違うので触らなかった")
else:
    print("[Emergency] 緊急会議を開く判断は公式のまま")

# ── クルーの警戒：見回しと、つけられていることへの気づき（mineland/aria/crew_watch.py） ──
if not args.wander and not (args.no_glance and args.no_follow_watch):
    from mineland.aria import crew_watch
    _watchers = crew_watch.install(agents[:active_agents],
                                   crew_watch.WatchConfig(glance=not args.no_glance, follow=not args.no_follow_watch),
                                   store=getattr(mland, "history", None))
    print(f"[Watch] {', '.join(_watchers) or '誰も'}："
          + "・".join(([] if args.no_glance else ["立ち止まって 2 秒たったら 3 秒ごとに 90° 振り返る"])
                      + ([] if args.no_follow_watch else ["同じ人と 12 ブロック以内で 15 秒以上一緒にいて、その間に 20 ブロック"
                                                          "歩いていたら、その事実（時間・距離・相手の位置）を LLM に見せ、"
                                                          "history.log に「同行」として残す（どう受け取るかは LLM が決める）"])))

# ── インポスターに見せるタスクの進み具合（mineland/aria/mission_progress.py） ──
if not args.wander:
    from mineland.aria import mission_progress
    _mp = mission_progress.install(agents[:active_agents], args.crew_tasks, exact=args.official_progress)
    print(f"[Progress] {', '.join(_mp) or '誰も'}：クルー全体のタスクの進み具合を "
          + ("正確な数で見せる（--official-progress）" if args.official_progress
             else "大まかな段階（early / mid / late）で見せる")
          + f"（全体はクルーの数 × {args.crew_tasks or 3} 個）")

# ── 探索中のマップの説明（mineland/aria/map_hint.py） ──
if not args.no_map_hint and not args.wander:
    from mineland.aria import map_hint
    _mh = map_hint.install(agents[:active_agents])
    print(f"[MapHint] {', '.join(_mh) or '誰も'}：探索中にマップの説明（部屋ごとの歩ける点・つながり・今いる部屋）を見せる")
else:
    print("[MapHint] マップの説明は見せない（公式どおり部屋の名前だけ）")
# 自分が最近いた部屋（mineland/aria/room_memory.py）。[MAP] の後に出るよう、map_hint の後に付ける
if not args.no_room_memory and not args.wander:
    from mineland.aria import room_memory
    _rm = room_memory.install(agents[:active_agents])
    print(f"[RoomMemory] {', '.join(_rm) or '誰も'}：探索中に自分が最近いた部屋（直近 {room_memory.MAX_ROOMS} 部屋と、"
          "出てから何秒か）を見せる")
else:
    print("[RoomMemory] 最近いた部屋は見せない")
# 自分のしたキル（mineland/aria/kill_memory.py。インポスターだけ。事実だけで、どう動くかは書かない）
if not args.no_kill_memory and not args.wander:
    from mineland.aria import kill_memory
    _km = kill_memory.install(agents[:active_agents], history_dir, mland.body_owner)
    print(f"[KillMemory] {', '.join(_km) or '誰も'}：探索中も自分のしたキル（相手・部屋・何秒前・通報されたか）と、見えている死体が自分のキルのものかを見せる")
else:
    print("[KillMemory] 自分のしたキルは見せない（公式どおり）")

# ── インポスターの探索：タスクの場所を巡回する（mineland/aria/patrol.py） ──
if not args.official_explore and not args.wander:
    from mineland.aria import patrol
    _patrollers = patrol.install(agents[:active_agents], log_path=os.path.join(history_dir, "system", "patrol.jsonl"))
    print(f"[Patrol] {', '.join(_patrollers) or '誰も'}：探索の行き先の候補に、タスクの場所 3 か所（最近クルーを見た・"
          "しばらく見ていない・近い・相棒のいない場所）を見せる。選んだら決まった JS で巡回（記録は system/patrol.jsonl）")

# ── 死体の通報の JS（mineland/aria/report_fix.py） ──
if not args.official_report:
    from mineland.aria import report_fix
    report_fix.install(agents=agents[:active_agents])
    print("[Report] 通報の JS を直す：足の高さで死体に近づき、3.5 ブロック以内で REPORT を右クリック（成立するまで最大 3 回）")
else:
    print("[Report] 通報の JS は公式のまま（--official-report）")

# ── キルの後の「逃げる」が通報で打ち消されるのを直す（mineland/aria/flee_fix.py） ──
if not args.official_flee and not args.wander:
    from mineland.aria import flee_fix
    _ff = flee_fix.install(agents[:active_agents], mland.body_owner)
    print(f"[FleeFix] {', '.join(_ff) or '誰も'}：キルの後に逃げると決めたら、死体から {flee_fix.LEFT_RADIUS:.0f} ブロック離れるか "
          f"{flee_fix.HOLD_TICKS} tick たつまで、その死体の通報は考えない（最初の 10% の自己通報はそのまま）。"
          "相方のキルの死体は、自分のキルと取り違えずに通報するかを考える")
else:
    print("[FleeFix] キルの後の動きは公式のまま")

# ── キルを目の前で見たクルー（mineland/aria/kill_witness.py） ──
kill_witness_hub = None
if not args.no_kill_witness and not args.wander:
    from mineland.aria import kill_witness
    kill_witness_hub = kill_witness.install(agents[:active_agents], history_dir, mineland.Action)
    mland.add_sight_listener(kill_witness_hub.on_sight)
    print(f"[KillWitness] {', '.join(kill_witness_hub.by_name) or '誰も'}：犯人と被害者の両方が見えていたキルは、誰が殺したかを記録し、"
          "すぐ通報するかを考えさせる。犯人の記録には、見えていたクルーを「見られたかもしれない」と書く")
else:
    print("[KillWitness] キルの目撃は知らせない（公式どおり）")

# ── キルの後：現場から逃げ、しばらく近づかない（mineland/aria/kill_site.py） ──
if args.kill_escape and not args.wander:
    from mineland.aria import kill_site
    from mineland.aria import hunt as _hunt_mod
    _ks = kill_site.install(agents[:active_agents],
                            kill_site.KillSiteConfig(avoid_ticks=args.kill_avoid_ticks,
                                                     avoid_radius=args.kill_avoid_radius,
                                                     kill_cooldown=args.kill_cooldown),
                            hunt_outcome=_hunt_mod.last_outcome)
    print(f"[KillSite] {', '.join(_ks) or '誰も'}：キルの後は現場から {args.kill_avoid_radius:.0f} ブロック以上離れ、"
          f"{args.kill_avoid_ticks} tick か次の会議まで近づかない（キルは「アタック可能」の 1→0 で知る）")
    if args.official_attack_ready and args.kill_cooldown > 1200:
        print("[KillSite] 警告：--official-attack-ready だと、キルから「アタック可能」が 0 になるまで遅れるので、"
              "狩りの JS 以外のキルの検知が遅れる")

# ── 探索中の信頼度：mineland/aria/trust.py（会議中の信頼度は会議サーバーが書く） ──
trust_tracker = None
if args.trust and not args.wander:
    from mineland.aria.trust import TrustTracker
    from mineland.aria.llm import create_chat_openai

    def _trust_llm(name):
        cfg = agents[agents_name.index(name)].config
        return create_chat_openai(model_name=cfg.llm_model, max_tokens=400, temperature=0.2,
                                  response_format={"type": "json_object"}, api_base=getattr(cfg, "api_base", None))

    def _known_dead(name):
        sb = getattr(agents[agents_name.index(name)], "state_builder", None)
        return set(getattr(sb, "_dead_players", ()) or ())

    trust_tracker = TrustTracker(history_dir, agents_name[:active_agents], {c["name"]: c["role"] for c in CHARACTERS},
                                 _trust_llm, known_dead=_known_dead,
                                 is_alive=lambda n: agent_alive.get(n, True), interval_ticks=args.trust_interval)
    print(f"[Trust] 探索中の信頼度を記録する（同じ人は {args.trust_interval} tick に1回まで、"
          f"agents/<名前>/trust.txt）")

# ── 会議サーバー：会議・投票を deepagents のエージェントに任せる（--meeting brain のとき） ──
brain_bridge = None
if args.meeting == "brain" and not args.wander:
    from mineland.aria.brain_meeting import install_brain

    brain_bridge = install_brain(
        agents[:active_agents], url=args.brain_url,
        run_id=os.path.basename(os.path.normpath(log_base_dir)), history_root=history_dir, recording_env=mland,
        humans=[{"name": HUMAN["name"], "role": HUMAN["role"]}] if HUMAN else None,
        options={"crew_style": args.brain_crew_style, "imposter_style": args.brain_imposter_style,
                 "tips_dir": os.path.abspath(args.brain_tips_dir) if args.brain_tips_dir else None,
                 "tips_version": args.brain_tips_version,
                 "task_sec": args.mission_ticks / 20,
                 "floor": args.floor, "floor_max_total": args.floor_max_total,
                 "floor_max_per_player": args.floor_max_per_player, "floor_quiet": args.floor_quiet,
                 "floor_first_round": args.floor_first_round, "floor_last_call": args.floor_last_call,
                 "free_time": args.meeting_time, "free_cooldown": args.meeting_cooldown,
                 "free_max_writers": args.meeting_writers,
                 "qa_cycles": args.qa_cycles, "qa_speakers": args.qa_speakers,
                 "qa_max_per_player": args.qa_max_per_player, "qa_threshold": args.qa_threshold},
    )
if args.meeting == "brain" and brain_bridge is None and not args.wander:
    print(f"\n{'!'*60}\n  会議サーバー（{args.brain_url}）につながらなかった。この試合の会議は Aria のまま行う\n"
          f"  （会議サーバーを先に立ててから試合を始める）\n{'!'*60}\n")

# ── 会議の発言と投票を必ず残す：mineland/aria/meeting_log.py（history/system/meetings.md） ──
if not args.wander:
    from mineland.aria import meeting_log
    meeting_log.install(agents[:active_agents], history_dir, lambda: mland._last_tick,
                        lambda: meeting_log.meeting_no_from(mland), bridge=brain_bridge)

if args.floor in ("bid", "free", "qa") and brain_bridge is None:
    print(f"[Floor] {dict(bid='挙手制', free='自由発言', qa='質疑型')[args.floor]}は --meeting brain で会議サーバーにつながったときだけ使える。"
          "この試合は決まった順番で話す")
if args.floor == "free" and brain_bridge is not None:
    if args.parallel:
        print("[Floor] 自由発言は --no-parallel のときだけ使える（--parallel では公式の会議のまま）")
    else:
        print(f"[Floor] 自由発言：議論 {args.meeting_time:g} 秒、話したあと {args.meeting_cooldown:g} 秒は話せない。"
              f"同時に発言を作れるのは {args.meeting_writers or '何'} 人まで。全員が言うことがなくなったら早めに投票へ")

if args.floor == "qa" and brain_bridge is not None:
    if args.parallel:
        print("[Floor] 質疑型は --no-parallel のときだけ使える（--parallel では公式の会議のまま）")
    else:
        print(f"[Floor] 質疑型：証言 → 質疑（最大 {args.qa_cycles} サイクル、1 サイクル "
              f"{args.qa_speakers or '生存者の半数'} 人まで、1 人 {args.qa_max_per_player} 回まで）→ 総括 → 投票")

# ── 行動の JS が 30 秒で打ち切られるときのログ（mineland/aria/js_watch.py）。ほかの包みを全部付けた後に付ける ──
if not args.wander:
    from mineland.aria import js_watch
    js_watch.install(agents[:active_agents])
    print("[JSTimeout] 行動の JS が 29 秒たっても終わらなければ、誰の・どのモードの・何の JS か（running / superseded / "
          "aborted）をログに出す")

print("agents_count:", agents_count)
print("agents_name:", agents_name)

viewer_wait = agents_count * 1 + 3
print(f"Waiting {viewer_wait}s for viewers to initialize...")
time.sleep(viewer_wait)

agent_log_files = {}
main_log_lock = threading.Lock()
agent_log_locks = {}
for name in agents_name[:active_agents]:
    path = os.path.join(log_base_dir, f"{name}.log")
    agent_log_files[name] = open(path, "w", buffering=1)
    agent_log_locks[name] = threading.Lock()

# Frames follow --agent-save-root too: RQ2/.../<ts>/<agent>/images/frame_NNN.png
# (alongside that agent's memory), so RQ2 is a self-contained per-match/step dataset.
save_base_dir = args.agent_save_root if args.agent_save_root else os.path.join("./frames", task_id, f"aria_{args.preset}", run_time)
os.makedirs(save_base_dir, exist_ok=True)
agent_frame_dirs = {}
for name in agents_name[:active_agents]:
    d = os.path.join(save_base_dir, name, "images") if args.agent_save_root else os.path.join(save_base_dir, name)
    os.makedirs(d, exist_ok=True)
    agent_frame_dirs[name] = d

code_info = [None] * agents_count
task_info = None
done = False
event = None
agent_alive = {name: True for name in agents_name[:active_agents]}
meeting_speaker_idx = 0
MAX_MEETING_SPEAKS = args.max_meeting_speaks
meeting_speak_counts = {name: 0 for name in agents_name[:active_agents]}
floor_failed = False  # 挙手制で会議サーバーに聞けなかった会議は、決まった順番に戻す
free_queue = {}       # 自由発言：会議サーバーから受け取って、まだチャットに流していない発言（名前 → [発言]）
prev_phase = 0
# Voting state: armed when all have spoken (timer set to 750), tally injected
# once every alive agent's vote_module._has_voted is True. Reset on next
# meeting_start.
vote_phase_armed = False
vote_result_injected = False
dead_players_at_last_meeting = set()

INITIAL_CREW_COUNT = sum(1 for c in CHARACTERS if c["role"] == "crewmate")
MISSIONS_PER_CREW = args.crew_tasks or 3      # --crew-tasks（公式は 3 の決め打ち）


def sync_global_mission_progress():
    """Aggregate crewmates' pending missions and inject into imposters' state.

    割り当てがまだ届いていないクルーは、その人の分だけ MISSIONS_PER_CREW 個残っているとみなす
    （公式は 1 人でも届いていなければ全員分を「最初の数」に戻していた）。見せる行は mineland/aria/mission_progress.py が
    1 人のタスクの数に合わせて書き直す。
    """
    from mineland.aria.mission_progress import remaining_of
    total_pending = remaining_of([getattr(ag, "state_builder", None) for ag in agents
                                  if getattr(ag, "state_builder", None) is not None], MISSIONS_PER_CREW)
    for ag in agents:
        sb = getattr(ag, "state_builder", None)
        if sb is not None and sb.role == "imposter":
            sb.set_global_mission_progress(
                remaining=total_pending, initial_crew=INITIAL_CREW_COUNT,
            )


def extract_report_from_observations(observations, player_names):
    """Return (reporter, victim) from reliable server broadcast messages.

    This is intentionally kept in orchestration, not env_adapter, so meeting
    structured events still fire exactly once.
    """
    names = set(player_names)
    patterns = [
        re.compile(r"\b([A-Za-z0-9_]+)\s+reported\s+([A-Za-z0-9_]+)'s body!?"),
        re.compile(r"\b([A-Za-z0-9_]+)\s+reported\s+([A-Za-z0-9_]+)\s+body!?"),
    ]
    for ob in observations:
        events = getattr(ob, "event", None) or []
        for ev in events:
            msg = ev.get("message", "") if isinstance(ev, dict) else getattr(ev, "message", "")
            if not msg or "reported" not in msg:
                continue
            for pat in patterns:
                m = pat.search(msg)
                if not m:
                    continue
                reporter, victim = m.group(1), m.group(2)
                if reporter in names and victim in names:
                    return reporter, victim
    return None, None


def _event_field(event, key, default=None):
    if isinstance(event, dict):
        return event.get(key, default)
    return getattr(event, key, default)


def dedupe_events(events):
    """Preserve first-seen order while dropping duplicate Mineflayer events."""
    seen = set()
    deduped = []
    for event in events:
        key = (
            _event_field(event, "tick"),
            _event_field(event, "type"),
            _event_field(event, "message"),
            _event_field(event, "position"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(event)
    return deduped


def tally_and_inject_vote_result(agents_, agent_alive_, meeting_no, tick):
    """Tally intended vote targets and inject a provisional vote_result.

    The authoritative outcome is the server tellraw result parsed by
    env_adapter. This synthetic result is a fallback for runs where that
    tellraw is missing; StateBuilder will overwrite it when server_tellraw
    arrives.
    """
    from mineland.aria.env_adapter import GameEvent

    tally = {}
    skip_count = 0
    voter_lines = []
    for ag in agents_:
        name = ag.bot_name
        if not agent_alive_.get(name, True):
            continue
        vm = getattr(ag, "vote_module", None)
        if vm is None or not getattr(vm, "_has_voted", False):
            continue
        target = vm._last_vote_target
        voter_lines.append(f"  {name} → {target}")
        if not target or target == "skip":
            skip_count += 1
        else:
            tally[target] = tally.get(target, 0) + 1

    print(f"[VoteTally:provisional] meeting #{meeting_no} tick={tick}")
    for line in voter_lines:
        print(line)
    print(f"  Total: {tally} | skip={skip_count}")

    if not tally:
        ejected, role, skipped = None, None, True
    else:
        top_name = max(tally, key=lambda n: tally[n])
        top_count = tally[top_name]
        tied_with_skip = (skip_count >= top_count)
        tied_with_other = sum(1 for n, c in tally.items() if c == top_count) > 1
        if tied_with_skip or tied_with_other:
            ejected, role, skipped = None, None, True
        else:
            ejected = top_name
            skipped = False
            ejected_role = None
            for ag in agents_:
                if ag.bot_name == ejected:
                    ejected_role = ag.role
                    break
            role = ejected_role

    msg = (f"(orchestration provisional) vote_result: "
           f"ejected={ejected} role={role} skipped={skipped}")
    for ag in agents_:
        sb = getattr(ag, "state_builder", None)
        if sb is None:
            continue
        sb._process_event(GameEvent(
            type="vote_result", message=msg,
            data={
                "ejected": ejected,
                "ejected_role": role,
                "skipped": skipped,
                "source": "orchestration_tally",
                "authoritative": False,
            },
        ))
    return ejected, role, skipped


# ──────────────────────────────────────────────────────────────
# Agent execution helpers
# ──────────────────────────────────────────────────────────────

class ThreadSafeWriter:
    def __init__(self, agent_name, step_i):
        self.agent_name = agent_name
        self.step_i = step_i
        self.prefix = f"[step={step_i:03d}][{agent_name}] "
        self.show = (args.terminal_agent is None or agent_name == args.terminal_agent)

    def write(self, s):
        if not s or s == "\n":
            return
        lines = s.rstrip("\n").split("\n")
        for line in lines:
            full = f"{self.prefix}{line}\n"
            with agent_log_locks.get(self.agent_name, main_log_lock):
                f = agent_log_files.get(self.agent_name)
                if f:
                    f.write(full)
                    f.flush()
            with main_log_lock:
                main_log_file.write(full)
                main_log_file.flush()
            if self.show:
                sys.__stdout__.write(full)
                sys.__stdout__.flush()

    def flush(self):
        pass


def run_agent_reasoning(idx, step_i, cur_obs, cur_code_info, cur_done, cur_task_info, save_frame=True):
    agent_name = agents_name[idx]
    writer = ThreadSafeWriter(agent_name, step_i)
    thread_local.stdout_writer = writer
    thread_local.stderr_writer = writer

    # Tag this agent's LLM calls with the env step index for prompt tracing.
    from mineland.aria.llm import set_current_step
    set_current_step(step_i)

    # Save the EXACT image fed to this agent's LLM this step, keyed by step_i, so
    # frame_{step}.png aligns 1:1 with game.log / state_timeline step. Only agents
    # that actually reason (input went to the LLM) get a frame for that step.
    if save_frame:  # --async-steps でコードが動いている間（LLM を使わない）は画像を残さない
        try:
            _img = to_hwc_rgb(cur_obs[idx]["rgb"])
            Image.fromarray(_img).save(
                os.path.join(agent_frame_dirs[agent_name], f"frame_{step_i:03d}.png"))
        except Exception:
            pass

    try:
        if args.llm_timing:
            from mineland.aria import llm_timing
            with llm_timing.decision(agent_name, _obs_tick(cur_obs[idx]), save_frame) as _dec:
                action = agents[idx].run(
                    cur_obs[idx], cur_code_info[idx], cur_done, cur_task_info,
                    verbose=args.verbose,
                )
                _dec["mode"] = str(getattr(agents[idx], "_last_mode", "") or "")
        else:
            action = agents[idx].run(
                cur_obs[idx], cur_code_info[idx], cur_done, cur_task_info,
                verbose=args.verbose,
            )
        return {"idx": idx, "action": action}
    except Exception as e:
        print(f"[ERROR] {agent_name} reasoning failed: {e}")
        import traceback
        traceback.print_exc()
        return {"idx": idx, "action": None}
    finally:
        thread_local.stdout_writer = None
        thread_local.stderr_writer = None


def _get_obs_val(o, key):
    val = getattr(o, key, None)
    if val is None and isinstance(o, dict):
        val = o.get(key)
    return val


def _is_meeting_talk(obs_list):
    for i in range(active_agents):
        if agent_alive.get(agents_name[i], True):
            return (_get_obs_val(obs_list[i], 'phase') == 1 and
                    _get_obs_val(obs_list[i], 'talk') == 1)
    return False


def _apply_meeting_dead_context(new_dead_since_last_meeting):
    """Ensure each StateBuilder sees every death before the current meeting.

    The server report names only the body that was found. The orchestration
    layer separately tracks every player who became ghost since the previous
    meeting. Because the report event may already be consumed before that list
    is attached, patch StateBuilder directly as well.
    """
    if not new_dead_since_last_meeting:
        return
    new_dead = sorted(set(new_dead_since_last_meeting))
    for agent in agents:
        sb = getattr(agent, "state_builder", None)
        if sb is None:
            continue
        existing = list(getattr(sb, "current_meeting_new_dead", []) or [])
        merged = sorted(set(existing) | set(new_dead))
        sb.current_meeting_new_dead = merged
        for dead_name in merged:
            if hasattr(sb, "_dead_players"):
                sb._dead_players.add(dead_name)
        print(f"[MeetingContext:{agent.bot_name}] deaths_since_previous_meeting={merged}")


# ──────────────────────────────────────────────────────────────
# Main game loop
# ──────────────────────────────────────────────────────────────

game_start_time = time.time()
_disconnect_detected = False

# --async-steps：探索中は、行動が終わった人から次を考える（mineland/aria/async_steps.py）
async_stepper = None
if args.async_steps:
    from mineland.aria.async_steps import AsyncStepper
    async_stepper = AsyncStepper(active_agents, min_think_ticks=args.min_think_ticks, dedupe=dedupe_events)
    if kill_witness_hub is not None:
        async_stepper.urgent = lambda i: kill_witness_hub.urgent(agents_name[i])
    async_pool = ThreadPoolExecutor(max_workers=max(1, active_agents))
    print(f"[Async] 行動が終わった人から次を考える（最短の間隔 {args.min_think_ticks} tick、"
          f"{args.max_ticks} tick で打ち切り"
          f"{'、考え終わるのを待たない（--realtime）' if args.realtime else ''}）")


def _obs_tick(o):
    try:
        return int(_get_obs_val(o, "tick") or 0)
    except (TypeError, ValueError):
        return 0


def _async_explore_step(step_i):
    """--async-steps の探索の1ステップ（5 tick）。コードが動いている人は RESUME、終わった人だけが考える"""
    global event, done, task_info  # obs と code_info は中身を入れ替える
    active = [agent_alive.get(agents_name[i], True) or ROLE_OF.get(agents_name[i]) == "crewmate"
              for i in range(active_agents)]
    async_stepper.collect(obs)  # 直前の step() の観測のイベント（まだ誰も run() に渡していない）をためる
    chosen = async_stepper.choose(obs, code_info, active)
    futures = {}
    for idx, thinks in chosen.items():
        async_stepper.take_events(idx, obs)
        futures[async_pool.submit(run_agent_reasoning, idx, step_i, obs, code_info, done, task_info,
                                  thinks)] = idx
    actions_map, thinkers = {}, []
    for future in as_completed(futures):
        idx = futures[future]
        try:
            result = future.result()
        except Exception as e:
            print(f"[ERROR] Reasoning: {e}")
            result = None
        action = result["action"] if result else None
        async_stepper.done(idx, action, _obs_tick(obs[idx]), chosen[idx])
        if action is not None:
            actions_map[idx] = action
            if chosen[idx] and int(getattr(action, "type", 0) or 0) == 1:
                thinkers.append(agents_name[idx])
    if thinkers:
        print(f"[Async] tick {_obs_tick(obs[0])}: {', '.join(sorted(thinkers))} が次の行動を決めた")
    batch_actions = [actions_map.get(idx) or mineland.Action.no_op(1)[0] for idx in range(agents_count)]
    new_obs, new_ci, new_ev, new_done, new_ti = mland.step(batch_actions)
    for idx in range(active_agents):
        obs[idx] = new_obs[idx]
        code_info[idx] = new_ci[idx]
    event, done, task_info = new_ev, new_done, new_ti


def _realtime_explore_step(step_i):
    """--realtime の探索の1ステップ。run() を裏で走らせ、考え終わった人の行動だけを送って、待たずに step() する"""
    global event, done, task_info
    active = [agent_alive.get(agents_name[i], True) or ROLE_OF.get(agents_name[i]) == "crewmate"
              for i in range(active_agents)]
    async_stepper.collect(obs)
    chosen = async_stepper.choose(obs, code_info, active)  # 裏で考え中の人は選ばない
    snap_obs, snap_ci = list(obs), list(code_info)          # 次の step() で obs が入れ替わっても、この観測で考える
    for idx, thinks in chosen.items():
        async_stepper.take_events(idx, snap_obs)
        fut = async_pool.submit(run_agent_reasoning, idx, step_i, snap_obs, snap_ci, done, task_info, thinks)
        async_stepper.start(idx, fut, thinks, _obs_tick(snap_obs[idx]))
    got = async_stepper.harvest(args.realtime_wait)
    actions_map = {i: a for i, a in got.items() if a is not None}
    thinkers = [agents_name[i] for i, a in actions_map.items()
                if int(getattr(a, "type", 0) or 0) == 1 and str(getattr(a, "code", "") or "").strip()]
    if thinkers:
        busy = sorted(agents_name[i] for i in async_stepper.pending)
        print(f"[Realtime] tick {_obs_tick(obs[0])}: {', '.join(sorted(thinkers))} が次の行動を始めた"
              f"{'（考え中: ' + ', '.join(busy) + '）' if busy else ''}")
    batch_actions = [actions_map.get(idx) or mineland.Action.no_op(1)[0] for idx in range(agents_count)]
    new_obs, new_ci, new_ev, new_done, new_ti = mland.step(batch_actions)
    for idx in range(active_agents):
        obs[idx] = new_obs[idx]
        code_info[idx] = new_ci[idx]
    event, done, task_info = new_ev, new_done, new_ti


def _all_exploring(obs_list):
    phases = [_get_obs_val(obs_list[i], "phase") for i in range(active_agents)
              if obs_list[i] is not None and agent_alive.get(agents_name[i], True)]
    return bool(phases) and all(p == 0 for p in phases)


try:
    for step_i in range(10 ** 9 if args.async_steps else args.max_steps):
        if args.async_steps and step_i > 0 and _obs_tick(obs[0]) > args.max_ticks:
            print(f"[Async] {args.max_ticks} tick を超えたので打ち切る")
            break
        if step_i > 0 and step_i % (200 if args.async_steps else 10) == 0:
            print(f"step: {step_i}")  # task_info にはルール説明の全文が入っているので出さない

        # Disconnect detection: any obs slot None → a bot dropped (mineflayer
        # flipped mineland_is_active=false on end/kicked/error). End the run
        # and mark as INVALID so it can be re-run.
        if step_i > 0:
            dropped = [agents_name[i] for i in range(active_agents) if obs[i] is None]
            if dropped:
                print(f"\n{'='*60}\n  DISCONNECT detected: {', '.join(dropped)} — ending game (INVALID)\n{'='*60}\n")
                _disconnect_detected = True
                break

        # --realtime：探索が終わった（会議が始まった）ら、裏で考え中の人を待ち、その行動は使わない
        if trust_tracker is not None and step_i > 0:
            _exploring = _all_exploring(obs)
            if step_i == 1:
                trust_tracker.start(_obs_tick(obs[0]))
            if not _exploring and trust_tracker._pending:
                trust_tracker.drain()   # 会議の前に、探索中の信頼度を書き終えておく
            trust_tracker.poll(_obs_tick(obs[0]), _exploring)

        if args.realtime and step_i > 0 and async_stepper.pending and not _all_exploring(obs):
            _dropped = async_stepper.drain()
            print(f"[Realtime] 探索が終わったので、考え中だった {', '.join(agents_name[i] for i in _dropped)} の行動を捨てた")

        if step_i == 0:
            actions = mineland.Action.no_op(agents_count)
            obs, code_info, event, done, task_info = mland.step(action=actions)
        else:
            for idx in range(active_agents):
                name = agents_name[idx]
                ghost_val = _get_obs_val(obs[idx], 'ghost')
                if ghost_val == 1 and agent_alive.get(name, True):
                    print(f"\n{'='*60}\n  {name} has DIED (ghost=1)\n{'='*60}\n")
                    agent_alive[name] = False
                    if args.human_view:
                        # 人間と同じく、その場で知っているのは本人とキルした本人だけ。ほかの人には会議で配る
                        from mineland.aria import human_view
                        human_view.mark_dead(human_view.who_knows_death(agents[:active_agents], name), name)
                    else:
                        for other in agents[:active_agents]:
                            sb = getattr(other, "state_builder", None)
                            if sb is not None and hasattr(sb, "_dead_players"):
                                sb._dead_players.add(name)

            all_spoke_done = all(
                meeting_speak_counts.get(agents_name[i], 0) >= MAX_MEETING_SPEAKS
                for i in range(active_agents)
                if agent_alive.get(agents_name[i], True)
            )

            if (args.floor in ("free", "qa") and brain_bridge is not None and not floor_failed and not args.parallel
                    and _is_meeting_talk(obs) and not all_spoke_done):
                # 自由発言（--floor free）：全員の判断と発言は会議サーバーの裏で進む。毎 step、今のチャットと tick を送り、
                # できた発言をその人のボットにチャットさせる。LLM を待たずに step を進める
                for _i in range(active_agents):
                    _sb = getattr(agents[_i], "state_builder", None)
                    if _sb is None:
                        continue
                    try:
                        _sb.update(agents[_i].env_adapter.parse_obs(obs[_i]))
                    except Exception as _e:
                        if args.verbose:
                            print(f"[Meeting] state_builder drain failed for {agents_name[_i]}: {_e}")
                _req = next((i for i in range(active_agents) if agent_alive.get(agents_name[i], True)), 0)
                if args.floor == "qa":
                    # 質疑型：流していない発言が残っている間は、次を聞かない
                    _fr = ({"messages": [], "done": False} if any(free_queue.values())
                           else brain_bridge.qa_poll(agents[_req].state_builder, agents_name[_req]))
                else:
                    _fr = brain_bridge.free_poll(agents[_req].state_builder, agents_name[_req])
                if _fr is None:
                    floor_failed = True   # 次の step から、この会議は決まった順番で話す
                else:
                    for _m in _fr["messages"]:
                        free_queue.setdefault(_m["speaker"], []).append(_m["message"])
                actions = mineland.Action.no_op(agents_count)
                for _i in range(active_agents):
                    _n = agents_name[_i]
                    if not free_queue.get(_n) or not agent_alive.get(_n, True):
                        continue
                    _ci = code_info[_i]
                    _running = (_ci.get("is_running", False) if isinstance(_ci, dict)
                                else getattr(_ci, "is_running", False)) if _ci is not None else False
                    if _running:
                        continue   # 前の発言（長い発言を分けて流している途中）が終わってから
                    actions[_i] = mineland.Action(type=mineland.Action.NEW,
                                                  code=brain_bridge.free_speech_code(agents[_i], free_queue[_n].pop(0)))
                obs, code_info, event, done, task_info = mland.step(actions)
                if _fr is not None and _fr.get("done") and not any(free_queue.values()):
                    for _n in meeting_speak_counts:
                        meeting_speak_counts[_n] = MAX_MEETING_SPEAKS
                    for _ in range(2):
                        obs, code_info, event, done, task_info = mland.step(mineland.Action.no_op(agents_count))
                    print(f"[Meeting] {'質疑型' if args.floor == 'qa' else '自由発言'}の議論が終わった（{_fr.get('reason')}）— VOTE transition")
                    mland.server_manager.execute("scoreboard players set meeting meeting_timer 750")
                    for agent in agents:
                        if hasattr(agent, 'state_builder'):
                            agent.state_builder._force_all_spoke = True
                    vote_phase_armed = True
                    vote_result_injected = False

            elif not args.parallel and _is_meeting_talk(obs) and not all_spoke_done:
                # 挙手制（--floor bid）：次に話す人を会議サーバーに聞く。議論が終わったら全員の発言の数を上限にして投票へ
                floor_pick = None
                if args.floor == "bid" and brain_bridge is not None and not floor_failed:
                    _req = next((i for i in range(active_agents) if agent_alive.get(agents_name[i], True)), 0)
                    _fr = brain_bridge.floor_next(agents[_req].state_builder, agents_name[_req])
                    if _fr is None:
                        floor_failed = True
                    elif _fr.get("done"):
                        for _n in meeting_speak_counts:
                            meeting_speak_counts[_n] = MAX_MEETING_SPEAKS
                        floor_pick = -1
                    else:
                        floor_pick = agents_name.index(_fr["speaker"])

                if floor_pick is None:
                    attempts = 0
                    while attempts < active_agents:
                        name_candidate = agents_name[meeting_speaker_idx % active_agents]
                        alive = agent_alive.get(name_candidate, True)
                        has_turns = meeting_speak_counts.get(name_candidate, 0) < MAX_MEETING_SPEAKS
                        if alive and has_turns:
                            break
                        meeting_speaker_idx += 1
                        attempts += 1
                    idx = meeting_speaker_idx % active_agents
                    agent_name = agents_name[idx]
                    meeting_speak_counts[agent_name] += 1
                    print(f"[Meeting] step {step_i}, speaker={agent_name} (count={meeting_speak_counts[agent_name]}/{MAX_MEETING_SPEAKS})")
                elif floor_pick >= 0:
                    idx = floor_pick
                    meeting_speaker_idx = idx
                    agent_name = agents_name[idx]
                    print(f"[Meeting] step {step_i}, speaker={agent_name}（挙手制）")
                else:
                    idx = None  # 挙手制で議論が終わった。誰も話さず、下で投票に進む

                # Drain pending events into every non-speaker's state_builder
                # before this step (mineflayer clears its event buffer on the
                # next mland.step()). Without this, broadcast events like
                # `(SERVER) X reported Y's body!` would only be processed by
                # whichever agent happens to be speaking that step — others
                # would never fire meeting_start.
                for _i in range(active_agents):
                    if idx is not None and _i == idx:
                        continue
                    _ag = agents[_i]
                    _sb = getattr(_ag, "state_builder", None)
                    if _sb is None:
                        continue
                    try:
                        _gs = _ag.env_adapter.parse_obs(obs[_i])
                        _sb.update(_gs)
                    except Exception as _e:
                        if args.verbose:
                            print(f"[Meeting] state_builder drain failed for {agents_name[_i]}: {_e}")

                actions = mineland.Action.no_op(agents_count)
                if idx is not None:
                    result = run_agent_reasoning(idx, step_i, obs, code_info, done, task_info)
                    action = result["action"] if result else None
                    if action is not None:
                        actions[idx] = action
                    if brain_bridge is not None and brain_bridge.prefetched.pop(agent_name, None) is not None:
                        print(f"[Floor] {agent_name} は会議サーバーの発言を使わなかった（会議の記録には残っている）")
                obs, code_info, event, done, task_info = mland.step(actions)

                all_spoke_now = all(
                    meeting_speak_counts.get(agents_name[i], 0) >= MAX_MEETING_SPEAKS
                    for i in range(active_agents)
                    if agent_alive.get(agents_name[i], True)
                )
                if all_spoke_now:
                    for _ in range(2):
                        obs, code_info, event, done, task_info = mland.step(mineland.Action.no_op(agents_count))
                    print(f"[Meeting] All agents reached {MAX_MEETING_SPEAKS} speaks — VOTE transition")
                    mland.server_manager.execute("scoreboard players set meeting meeting_timer 750")
                    for agent in agents:
                        if hasattr(agent, 'state_builder'):
                            agent.state_builder._force_all_spoke = True
                    vote_phase_armed = True
                    vote_result_injected = False

                meeting_speaker_idx += 1

            elif async_stepper is not None and _all_exploring(obs):
                if args.realtime:
                    _realtime_explore_step(step_i)
                else:
                    _async_explore_step(step_i)

            else:
                print(f"[Sync] step {step_i}, reasoning for {active_agents} agents")

                actions_map = {}
                with ThreadPoolExecutor(max_workers=active_agents) as executor:
                    futures = {}
                    for idx in range(active_agents):
                        name = agents_name[idx]
                        alive = agent_alive.get(name, True)
                        is_crewmate = ROLE_OF.get(agents_name[idx]) == "crewmate"
                        if alive or is_crewmate:
                            future = executor.submit(
                                run_agent_reasoning, idx, step_i, obs, code_info, done, task_info
                            )
                            futures[future] = idx

                    for future in as_completed(futures):
                        try:
                            result = future.result()
                            if result:
                                actions_map[result['idx']] = result['action']
                        except Exception as e:
                            print(f"[ERROR] Reasoning: {e}")
                            import traceback
                            traceback.print_exc()

                batch_actions = [
                    actions_map.get(idx) or mineland.Action.no_op(1)[0]
                    for idx in range(agents_count)
                ]
                new_obs, new_ci, new_ev, new_done, new_ti = mland.step(batch_actions)
                accumulated_events = [[] for _ in range(active_agents)]
                for idx in range(active_agents):
                    accumulated_events[idx].extend(getattr(new_obs[idx], "event", []) or [])

                resume_tick = 0
                while True:
                    still_running = any(
                        (new_ci[idx].get("is_running", False)
                         if isinstance(new_ci[idx], dict)
                         else getattr(new_ci[idx], "is_running", False))
                        for idx in range(active_agents)
                        if agent_alive.get(agents_name[idx], True) or ROLE_OF.get(agents_name[idx]) == "crewmate"
                    )
                    if not still_running:
                        break
                    resume_actions = [mineland.Action(type=mineland.Action.RESUME, code="")
                                      for _ in range(agents_count)]
                    new_obs, new_ci, new_ev, new_done, new_ti = mland.step(resume_actions)
                    for idx in range(active_agents):
                        accumulated_events[idx].extend(getattr(new_obs[idx], "event", []) or [])
                    resume_tick += 1
                    if new_done:
                        break

                print(f"[Sync] action complete after {resume_tick} resume(s)")

                for idx in range(active_agents):
                    new_obs[idx].event = dedupe_events(accumulated_events[idx])
                    obs[idx] = new_obs[idx]
                    code_info[idx] = new_ci[idx]
                event = new_ev
                done = new_done
                task_info = new_ti

            phase_detected = None
            for idx in range(active_agents):
                p = getattr(obs[idx], 'phase', None)
                if p is not None:
                    phase_detected = p
                    break

            # Inject vote_result as soon as every alive agent has cast a vote
            # — bypasses unreliable broadcast parsing of meeting_show_results /
            # meeting_reveal_result tellraw output.
            if vote_phase_armed and not vote_result_injected:
                all_voted = all(
                    getattr(getattr(ag, "vote_module", None), "_has_voted", False)
                    for ag in agents
                    if agent_alive.get(ag.bot_name, True)
                )
                if all_voted:
                    sb_any = next((getattr(ag, "state_builder", None) for ag in agents
                                   if getattr(ag, "state_builder", None) is not None), None)
                    meeting_no = getattr(sb_any, "_meeting_count", 0) if sb_any else 0
                    tick_now = getattr(sb_any, "tick", 0) if sb_any else 0
                    tally_and_inject_vote_result(agents, agent_alive, meeting_no, tick_now)
                    dead_players_at_last_meeting = {
                        n for n, alive in agent_alive.items() if not alive
                    }
                    vote_result_injected = True

            if phase_detected == 1 and prev_phase == 0:
                print(f"\n{'='*60}\n  MEETING PHASE DETECTED\n{'='*60}\n")

                _dead_now = {n for n, alive in agent_alive.items() if not alive}
                _new_dead_since_last_meeting = sorted(_dead_now - dead_players_at_last_meeting)
                dead_players_at_last_meeting = set(_dead_now)

                # Drain pending broadcast events into every agent's state_builder
                # BEFORE the no_op step below — that step calls mineflayer's
                # clearEvents() and would wipe the `(SERVER) X reported Y's body!`
                # message that fires meeting_start. Without this, only agents
                # who happened to run agent.run() on the right step would
                # process the broadcast.
                for _i in range(active_agents):
                    _ag = agents[_i]
                    _sb = getattr(_ag, "state_builder", None)
                    if _sb is None:
                        continue
                    try:
                        _gs = _ag.env_adapter.parse_obs(obs[_i])
                        for _event in _gs.events:
                            if _event.type == "meeting_start":
                                _event.data["new_dead_since_last_meeting"] = list(_new_dead_since_last_meeting)
                        _sb.update(_gs)
                    except Exception as _e:
                        if args.verbose:
                            print(f"[Meeting] phase-transition drain failed for {agents_name[_i]}: {_e}")

                meeting_speaker_idx = 0
                meeting_speak_counts = {name: 0 for name in agents_name[:active_agents]}
                floor_failed = False
                free_queue = {}
                vote_phase_armed = False
                vote_result_injected = False
                for agent in agents:
                    if hasattr(agent, 'state_builder'):
                        agent.state_builder._force_all_spoke = False
                        agent.state_builder.speech_counts = {}
                    if hasattr(agent, 'meeting_module'):
                        agent.meeting_module._speech_count = 0
                    if hasattr(agent, 'vote_module'):
                        agent.vote_module._has_voted = False
                        agent.vote_module._last_vote_target = None

                int_actions = mineland.Action.no_op(agents_count)
                int_obs, int_ci, int_ev, int_done, int_ti = mland.step(int_actions)
                for i in range(active_agents):
                    obs[i] = int_obs[i]
                    code_info[i] = int_ci[i]
                event = int_ev
                done = int_done
                task_info = int_ti

                # meeting_start event (with reporter/victim/trigger) is now
                # fired by env_adapter from the (SERVER) broadcast — confirmed
                # 100% reliable across runs. Orchestration does not duplicate
                # the inject (would cause meeting_start_index to change twice
                # → VoteModule would reset _has_voted twice → double-voting).
                # Just track new dead since last meeting for our own bookkeeping.
                if _new_dead_since_last_meeting:
                    print(f"  [Meeting] new dead since last: {_new_dead_since_last_meeting}")
                    _apply_meeting_dead_context(_new_dead_since_last_meeting)

                dead_agents = [n for n, alive in agent_alive.items() if not alive]
                if dead_agents:
                    print(f"  [Meeting] Dead players: {dead_agents}")
                    for dead_name in dead_agents:
                        for agent in agents:
                            if hasattr(agent, 'state_builder'):
                                agent.state_builder._dead_players.add(dead_name)

            prev_phase = phase_detected if phase_detected is not None else prev_phase

            sync_global_mission_progress()

        # Frames are now saved inside run_agent_reasoning, keyed by the step's
        # actual LLM-input image (post-action save removed to fix step misalignment).
        for idx in range(active_agents):
            game_end_val = None
            ao = obs[idx]
            if hasattr(ao, 'scoreboard'):
                sb = ao.scoreboard
                game_end_val = getattr(sb, 'game_end', None)
                if game_end_val is None and isinstance(sb, dict):
                    game_end_val = sb.get('game_end')
            elif isinstance(ao, dict):
                game_end_val = ao.get('scoreboard', {}).get('game_end')

            if game_end_val == 1:
                print(f"\n  GAME END detected (agent={agents_name[idx]})")
                done = True
                break

        if done:
            print(f"done at step {step_i}")
            break

except BaseException:
    # finally の最後の os._exit で Traceback が消えないように、先に表示する
    import traceback
    traceback.print_exc()
    raise
finally:
    if trust_tracker is not None:
        try:
            print(f"[Trust] 探索中に信頼度を見直した回数: {trust_tracker.summary()}")
            trust_tracker.close()
        except Exception:
            pass
    if async_stepper is not None:
        try:
            print(f"[Async] 考えた回数: {async_stepper.summary(agents_name[:active_agents])}"
                  f"{f'、会議などで捨てた行動 {async_stepper.dropped}' if args.realtime else ''}")
            async_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
    elapsed = time.time() - game_start_time
    elapsed_str = f"{int(elapsed // 60)}m {int(elapsed % 60)}s"

    try:
        winner = None
        try:
            winner, _ = mland.sim.server_manager.get_game_result()
        except Exception:
            pass

        # Log file fallback — only match authoritative "<Server>" messages,
        # not player chat that may contain "imposter win" in conversation.
        if not winner:
            try:
                with open(main_log_path, 'r', errors='ignore') as f:
                    for line in f:
                        low = line.lower()
                        if '<server>' not in low:
                            continue
                        # Require the game-server entity as speaker
                        speaker_idx = low.find('<server>')
                        msg = low[speaker_idx + len('<server>'):]
                        if 'crew mission win' in msg:
                            winner = 'crewmate_mission'
                            break
                        elif 'crew win' in msg or 'crewmate win' in msg or 'crewmates win' in msg:
                            winner = 'crewmate'
                            break
                        elif 'imposter win' in msg or 'imposters win' in msg:
                            winner = 'imposter'
                            break
            except Exception:
                pass

        result_map = {
            'imposter': 'IMPOSTER WIN',
            'crewmate': 'CREWMATE WIN',
            'crewmate_mission': 'CREWMATE MISSION WIN',
        }
        if _disconnect_detected:
            result_str = 'INVALID (DISCONNECT)'
        else:
            result_str = result_map.get(winner, 'TIMEOUT IMPOSTER WIN')

        # 連続で回す仕組み（run_batch.py）が読む、試合の結果
        try:
            import json as _json
            try:
                _final_tick = int(_obs_tick(obs[0]))
            except Exception:
                _final_tick = None
            with open(os.path.join(history_dir, "system", "result.json"), "w", encoding="utf-8") as _f:
                _json.dump({"result": result_str, "winner": winner, "steps": step_i + 1,
                            "wall_sec": round(elapsed, 1), "final_tick": _final_tick,
                            "max_ticks": args.max_ticks, "condition": args.condition,
                            "role_seed": args.role_seed, "task_seed": args.task_seed,
                            "imposters": [c["name"] for c in CHARACTERS if c["role"] == "imposter"],
                            # 会議を誰が行ったか。brain のつもりで会議サーバーにつながらなかった・Aria に戻った回数は、
                            # 集計（mineland/aria/batch.py）で「Aria の混ざった試合」として除く
                            "meeting": args.meeting if not args.wander else "none",
                            "brain": ({"connected": brain_bridge is not None,
                                       "fallbacks": dict(getattr(brain_bridge, "fallback_kinds", {}) or {})}
                                      if args.meeting == "brain" and not args.wander else None),
                            # 人間がまざった試合（実験の集計からは除く）
                            "human": ({k: HUMAN[k] for k in ("name", "slot", "role")} if HUMAN else None)},
                           _f, ensure_ascii=False, indent=1)
        except Exception as _e:
            print(f"[Result] result.json を書けなかった（{type(_e).__name__}: {_e}）")

        print(f"\n{'='*60}")
        print(f"  RESULT: {result_str}")
        print(f"  Steps : {step_i + 1}")
        print(f"  Time  : {elapsed_str}")
        print(f"{'='*60}\n")
    except Exception as e:
        print(f"[warn] {e}")

    try:
        summary_path = os.path.join(log_base_dir, "aria_configs.txt")
        with open(summary_path, "w") as f:
            for agent in agents:
                f.write(f"{agent.config.summary()}\n")
        print(f"Aria configs saved to: {summary_path}")
    except Exception:
        pass

    try:
        from mineland.aria.llm import get_token_summary
        cost_summary = get_token_summary(show_cost=True)
        print(f"\n{cost_summary}")
        cost_path = os.path.join(log_base_dir, "token_usage.txt")
        with open(cost_path, "w") as f:
            f.write(cost_summary)
        print(f"Token usage saved to: {cost_path}")
    except Exception as e:
        print(f"[warn] token summary: {e}")

    # 試合の費用（探索側 ＋ 会議サーバー）を history/system/cost.json に残す（run_batch.py の --max-cost と集計が読む）
    try:
        from mineland.aria.cost import write_game_cost
        _c = write_game_cost(history_dir)
        print(f"[Cost] 探索 ${_c['explore']['cost']:.4f} ＋ 会議サーバー ${_c['meeting']['cost']:.4f} ＝ ${_c['total']:.4f}"
              + ("（値段の分からないモデルがある）" if _c.get("unknown_models") else ""))
    except Exception as e:
        print(f"[warn] cost.json: {type(e).__name__}: {e}")

    sys.stdout = sys.__stdout__
    sys.stderr = sys.__stderr__

    for f in agent_log_files.values():
        try:
            f.close()
        except Exception:
            pass
    try:
        main_log_file.close()
    except Exception:
        pass

    try:
        # 片付けで止まってプロセスが残らないように、時間を区切る（mineland/aria/shutdown.py）
        from mineland.aria.shutdown import close_with_timeout
        how = close_with_timeout(mland, timeout=60.0, log=lambda m: print(m, flush=True))
        print(f"Finished ({how}). Logs: {log_base_dir}", flush=True)
    except Exception:
        pass

    os._exit(0)
