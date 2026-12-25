"""会議の頭脳サーバー（試合の会議を deepagents のエージェントに任せる）。

試合側（mineland 環境の Aria エージェント）が、会議で発言・投票するときに HTTP でここに問い合わせる。
各プレイヤーの deepagents は、記録係（mineland/aria/recorder）が書いた自分のフォルダを "/" として読む。

    <history_root>/agents/<名前>/          （どれも1行1件のテキスト。本人は書き換えられない。エージェントには読むツールだけを渡す）
      history.log    記録係が書く行動と目撃の記録
      meetings.log   このサーバーが書く会議の記録
      trust.txt      各プレイヤーへの信頼度（0〜100）。trust.jsonl はその記録。
                     探索中は試合側（mineland/aria/trust.py）が、会議中はこのサーバーが書く：
                     会議の始め（全員、ツールなしの短い呼び出し）・speak のとき・vote のとき（ツールの trust）
      beliefs.jsonl  options.trust = false のときだけ使う、以前の update_belief の疑いの記録
      map.txt        マップのつながり（use_map のとき）
    <history_root>/system/brain/<名前>.jsonl   各ターンの中身（プロンプト・ツールの呼び出し・発言・時間）。エージェントには見せない
    <history_root>/system/brain/meetings_master.md   会議の記録の正本

エンドポイント:
    POST /game/start      試合の始めに1回。記録のフォルダ・プレイヤーと役職・モデル・条件を渡す
    POST /meeting/speak   発言の番。会議の状況（会議の番号・生存者・死亡者・通報者・ここまでのチャット）を渡すと、発言を返す
    POST /meeting/vote    投票の番。票を返す（全員から同時に来てもよい）
    POST /meeting/floor   挙手制（options.floor = "bid"）の次の発言。全員の話したい度を聞いて話す人を選び、その人の発言を返す。
                          話したい人がいなくなったら done を返す（試合側は投票に進む）
    POST /meeting/free    自由発言（options.floor = "free"）。試合側が毎 step 呼ぶ（すぐ返る）。今のチャットと tick を受け取り、
                          裏で全員が同時に「話すかどうか」（話したい度、短い呼び出し）→ 話すなら発言のターン、を進める。
                          できあがった発言を返し、議論が終わったら done（時間切れ free_time 秒、または全員が
                          最新の発言を見て「今は言うことがない」と決めた）。話したあと free_cooldown 秒は話せない。
                          作っている間にほかの人の発言が free_stale 件以上来たら、その発言は捨てて、もう一度考える。
                          同時に発言を作れるのは free_max_writers 人まで。捨てた発言のターンは、本人の会話の記憶にも残さない。
                          時間は試合の tick で数える。判断の記録は system/brain/free.jsonl
    POST /meeting/result  投票の結果などを会議の記録に書き足す
    POST /coach           数試合ぶんの記録（要約の文章）を読ませて、tips_dir の tips を書き直し、新しい版として保存する
                          （run_batch.py --evolve-role。モデルは省略すると、最後に /game/start した試合のもの）
    GET  /health

1試合の中で会議が何回あっても、各エージェントの会話の記憶（keep_history）と信頼度は持ち越す。
モデルは、試合側から渡された呼び出し先（Aria と同じ URL・モデル名・温度）を使う。--fake なら偽物のモデル（API なし）。

起動（deepagents 環境で、brain/ から）:
    python meeting_server.py --port 8765                  # 本物のモデル（試合側から渡された呼び出し先）
    python meeting_server.py --port 8765 --fake           # 偽物のモデル（流れの確認用）
    python meeting_server.py --env-file ../scripts/.env   # API キーを .env から読む（省略しても ../scripts/.env があれば読む）
    ※ API キーは試合側からは渡さない（モデル名・呼び出し先・温度だけを Aria から受け取る）
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import FastAPI, HTTPException
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel, Field

import core
import emergency
import prompt_render
import qa_floor

HISTORY_FILE = core.trust_store.HISTORY_FILE      # 記録係が書く行動と目撃の記録（1行1件）
MEETINGS_FILE = core.trust_store.MEETINGS_FILE    # このサーバーが書く会議の記録（1行1件）

app = FastAPI(title="MineAmongUs meeting brain")
FAKE = os.environ.get("BRAIN_FAKE", "") in ("1", "true", "yes")


# ──────────────────────────────────────────────
# 受け取るデータ・返すデータの形
# ──────────────────────────────────────────────
class PlayerInfo(BaseModel):
    name: str
    role: Literal["crewmate", "imposter"]


class ModelSpec(BaseModel):
    """Aria と同じ呼び出し先。provider=openai なら OpenAI 互換の呼び出し口なら何でも（OpenAI・OpenRouter・手元の vLLM）"""
    provider: Literal["openai", "groq", "gemini"] = "openai"
    name: Optional[str] = None
    base_url: Optional[str] = None
    temperature: Optional[float] = None
    effort: Optional[str] = None
    extra_body: Optional[dict] = None   # Aria の ChatOpenAI の extra_body（手元の Qwen の考える処理の切り替えなど）


class GameOptions(BaseModel):
    crew_style: Literal["minimal", "tips"] = "minimal"
    imposter_style: Literal["minimal", "tips"] = "minimal"
    use_map: bool = True          # /map.md を渡す（全員が知っている情報）
    rules: bool = True            # ルールと今の状況をプロンプトに入れる
    emergency: bool = True        # 緊急会議なら、そのことと開いた人を全員に知らせ、開いた人に最初に理由を話させる（emergency.py）
    keep_history: bool = True     # 前のターン・前の会議の会話を覚えている
    notify: bool = True           # 前に話してから出た発言をプロンプトで知らせる
    reason_first: bool = False    # 投票で理由を先に書かせる
    harness: Literal["lean", "deep"] = "lean"
    end_turn: bool = True
    dedupe_reads: bool = True
    # 費用の節約（12/23）。両方とも以前の動きに戻すときは embed_records=False, bid_effort=None
    embed_records: bool = True    # 行動履歴・信頼度・前の会議・マップをターンの初めに渡す（読むためだけの LLM 呼び出しをなくす）
    bid_effort: Optional[str] = "low"   # 話したい度を聞くときの考える量（考えるモデルで、試合が effort を決めていないときだけ）
    max_steps: int = 40           # 1ターンあたりの手数の上限
    retries: int = 3              # 429・混雑のとき、ターンを最初からやり直す回数
    max_wait: float = 60.0        # 429 の待ち時間がこれ（秒）を超えたらあきらめる（会議は実際の時間で進むため）
    tips_dir: Optional[str] = None
    tips_version: Optional[int] = None   # tips_dir の何番の版を使うか（省略すると最新。評価で版を固定するとき）
    imposter_tips_version: Optional[int] = None   # インポスターの版（省略すると tips_version と同じ番号）
    # 挙手制（core.FloorRules）。floor = "order" なら試合側が決めた順番で話す（以前の動き）
    floor: Literal["order", "bid", "free", "qa"] = "order"
    floor_nominate_bonus: float = 3.0
    floor_repeat_penalty: float = 3.0
    floor_max_per_player: int = 4
    floor_max_total: int = 16
    floor_quiet: float = 2.0
    floor_first_round: bool = True
    floor_last_call: bool = True
    # 自由発言（floor = "free"）。時間は試合の tick で数える（20 tick = 1 秒）
    free_time: float = 120.0       # 議論の時間（秒）。過ぎたら投票へ
    free_cooldown: float = 10.0    # 話したあと、次に話せるまでの時間（秒）
    free_threshold: float = 5.0    # 話したい度がこれ以上なら話す（0〜10）
    free_stale: int = 2            # 発言を作っている間にほかの人の発言がこの数以上来たら、その発言は捨てる（0 で捨てない）
    free_max_writers: int = 2      # 同時に発言を作れる人数（0 で上限なし＝以前の動き）。上限の間は新しく話したい度を聞かない。
                                   # 何人も同時に作ると、ほとんどが古くなって捨てられ、API の費用の 4 割ほどがそこで消えていたため
    free_quiet_end: bool = True    # 全員が最新の発言を見て「今は言うことがない」と決めたら、時間の前でも投票へ
    # 質疑型（floor = "qa"。qa_floor.py）
    qa_cycles: int = 3             # 質疑のサイクルの最大の数（0 で質疑なし）
    qa_speakers: int = 0           # 1 サイクルで話せる人数（0 なら生存者の半数。切り捨て、最低 1 人）
    qa_max_per_player: int = 2     # 質疑で 1 人が話せる回数（名指しへの回答とパスは数えない）
    qa_threshold: float = 5.0      # 話したい度がこれ以上の人だけが話す（0〜10）
    task_sec: float = 60.0         # 1 つのタスクの秒数（試合の --mission-ticks）。タスクの説明のある版（v9 から）だけが使う
    # 信頼度（mineland/aria/trust_store.py）。false なら以前の update_belief（疑い 0.0〜1.0）を使う
    trust: bool = True
    # 人間のプレイヤー（試合側の --human-name）。プレイヤーとして数え、チャットの発言は会議の記録に入れるが、
    # このサーバーは代わりに話さない・投票しない・信頼度を聞かない
    humans: list[str] = Field(default_factory=list)

    def tips_roles(self) -> dict[str, Optional[int]]:
        """tips を渡す役職 → 使う版（None なら最新）"""
        imp = self.imposter_tips_version if self.imposter_tips_version is not None else self.tips_version
        return {r: v for r, st, v in (("crewmate", self.crew_style, self.tips_version),
                                      ("imposter", self.imposter_style, imp)) if st == "tips"}

    def floor_rules(self) -> "core.FloorRules":
        return core.FloorRules(nominate_bonus=self.floor_nominate_bonus, repeat_penalty=self.floor_repeat_penalty,
                               max_per_player=self.floor_max_per_player, max_total=self.floor_max_total,
                               quiet=self.floor_quiet, first_round=self.floor_first_round,
                               last_call=self.floor_last_call)


class StartRequest(BaseModel):
    run_id: str
    history_root: str                 # 記録係の RunHistory の run_dir（agents/ と system/ がある）
    players: list[PlayerInfo]
    model: Optional[ModelSpec] = None
    options: GameOptions = Field(default_factory=GameOptions)


class ChatLine(BaseModel):
    speaker: str
    message: str
    tick: Optional[int] = None


class MeetingState(BaseModel):
    """試合側から送る、発言・投票の時点の状況"""
    run_id: str
    agent: str = ""                               # 自分の名前（/meeting/floor では空でよい。話す人はサーバーが選ぶ）
    meeting: Optional[int] = None                 # 何回目の会議か（1 から。省略すると今の会議）
    tick: int = 0
    alive: list[str] = Field(default_factory=list)   # 生存者（投票先の候補。自分も含む）
    dead: list[str] = Field(default_factory=list)    # 死亡者（キルされた人）
    ejected: dict[str, str] = Field(default_factory=dict)  # 追放された人 → 役職（"crewmate" / "imposter" / ""）
    reporter: Optional[str] = None                # 通報した人（緊急会議なら押した人）
    body: Optional[str] = None                    # 見つかった死体
    body_room: Optional[str] = None
    chat: list[ChatLine] = Field(default_factory=list)  # この会議のここまでのチャット（全員分）
    model: Optional[ModelSpec] = None             # 省略すると /game/start のモデル
    # 試合がまだ /game/start していないとき、これがあれば自動で始める
    history_root: Optional[str] = None
    players: Optional[list[PlayerInfo]] = None
    # 古い骨組みとの互換（使わない）
    role: Optional[str] = None
    step: int = 0
    notes: list[str] = Field(default_factory=list)


class SpeakResponse(BaseModel):
    message: str                # チャットに流す発言（空なら発言しない）
    thought: str = ""           # speak を通さない文章（他のプレイヤーには見せない）
    elapsed_sec: float = 0.0
    calls: int = 0              # LLM の呼び出し回数
    error: Optional[str] = None


class VoteResponse(BaseModel):
    vote: str                   # 生存者の名前 か "skip"（投票しなかったら "skip"）
    reason: str = ""
    thought: str = ""
    elapsed_sec: float = 0.0
    calls: int = 0
    error: Optional[str] = None


class FloorResponse(BaseModel):
    done: bool = False          # 話したい人がいない・発言の上限に達した → 投票に進む
    speaker: str = ""           # 次に話した人（試合側はこの人のボットにチャットさせる）
    message: str = ""           # その人の発言（空なら発言しなかった）
    nominated: str = ""         # その人が指名した人
    reason: str = ""            # 話す人の決め方（「最初の一巡」「挙手」）か、終わった理由
    bids: dict = Field(default_factory=dict)    # 名前 → {"want", "reason", "sec"}
    scores: dict = Field(default_factory=dict)  # 名前 → 点数
    elapsed_sec: float = 0.0
    calls: int = 0
    error: Optional[str] = None


class FreeLine(BaseModel):
    speaker: str
    message: str


class FreeResponse(BaseModel):
    """自由発言：試合側が毎 step 聞きに来る。できあがった発言を返し、議論が終わったら done"""
    messages: list[FreeLine] = Field(default_factory=list)   # 今回チャットに流す発言（できた順）
    done: bool = False
    reason: str = ""
    left_sec: float = 0.0          # 議論の残り時間（秒）
    thinking: list[str] = Field(default_factory=list)       # 考え中の人
    preparing: bool = False        # 会議の始めの準備中（信頼度の見直し・プロンプトの展開）。まだ誰も考え始めていない


class CoachRequest(BaseModel):
    role: Literal["crewmate", "imposter"]
    tips_dir: str                     # この版の履歴（<役職>.json）を読み書きする
    digest: str                       # 数試合ぶんの記録（mineland/aria/evolve.py の digest）
    n_games: int = 1
    names: list[str] = Field(default_factory=list)   # tips に入れてはいけないプレイヤーの名前
    run_info: dict = Field(default_factory=dict)     # 版の履歴に残す情報（バッチの名前・どの試合から作ったか）
    model: Optional[ModelSpec] = None
    max_steps: int = 12
    retries: int = 3


class CoachResponse(BaseModel):
    ok: bool
    from_version: int
    to_version: Optional[int] = None
    tips: list[str] = Field(default_factory=list)
    changes: str = ""
    elapsed_sec: float = 0.0
    calls: int = 0
    usage: dict = Field(default_factory=dict)   # モデル → {"input", "output", "calls"}（run_batch.py が費用に足す）
    error: Optional[str] = None


class ResultRequest(BaseModel):
    run_id: str
    meeting: Optional[int] = None
    text: str                   # 例「James が追放された（インポスターだった）」「誰も追放されなかった」


# ──────────────────────────────────────────────
# 試合の状態
# ──────────────────────────────────────────────
SPEECH_HARD_MAX = 600  # 試合側の CHAT_HARD_MAX と同じ。これを超える極端に長い発言だけ切る（試合側も同じく切って流す）


def cap_speech(text: str) -> str:
    text = " ".join(str(text or "").replace("\\", " ").split())
    return text if len(text) <= SPEECH_HARD_MAX else text[:SPEECH_HARD_MAX - 1] + "…"


def _squash(text: str) -> str:
    """発言どうしを比べるときの形（空白を除く。分けて流した発言をつなぎ直すと、区切りの空白が消えるため）"""
    return "".join(text.split())


def split_joined(incoming: list[tuple[str, str]], known: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """同じ人が続けて話した別々の発言（質疑で答えた直後に自分の番が来たときなど）は、merge_chat で 1 つにつながる。
    このサーバーが作った発言（known）をつないだものなら、元の発言に分け直す"""
    left: dict[str, list[str]] = {}
    for w, t in known:
        left.setdefault(w, []).append(t)
    out = []
    for w, t in incoming:
        rest, own = _squash(t), left.get(w, [])
        while rest and own and rest.startswith(_squash(own[0])):
            rest = rest[len(_squash(own[0])):]
            out.append((w, own.pop(0)))
        if rest and own and _squash(own[0]).startswith(rest):
            continue        # 次の発言の途中まで届いたところ。全体は「まだ届いていない発言」として残る
        if rest:
            out.append((w, t if rest == _squash(t) else rest))
    return out


def merge_chat(chat: list[tuple[str, str]], players: Optional[list[str]] = None) -> list[tuple[str, str]]:
    """試合側から届いたチャットを、会議の記録に書く形にする（古い試合側から送られても崩れないように、ここでも行う）。

    プレイヤーでない話し手（SERVER など）の行を除き、2重に届いた同じ発言は1つにし、
    長い発言を数回に分けて流した分（同じ人の発言が続いたもの）は1つにつなぐ。
    """
    keep = set(players) if players else None
    out: list[tuple[str, str]] = []
    last = None
    for who, msg in chat:
        msg = " ".join(str(msg).split())
        if not msg or (keep is not None and who not in keep) or (who, msg) == last:
            continue
        last = (who, msg)
        if out and out[-1][0] == who and _squash(out[-1][1]) != _squash(msg):
            out[-1] = (who, out[-1][1] + msg)
        elif not (out and out[-1] == (who, msg)):
            out.append((who, msg))
    return out


@dataclass
class Meeting:
    no: int
    header: str
    chat: list[tuple[str, str]] = field(default_factory=list)   # (話した人, 発言)
    results: list[str] = field(default_factory=list)
    noms: dict = field(default_factory=dict)      # (話した人, 発言を詰めたもの) → 指名した人（挙手制）
    floor: dict = field(default_factory=dict)     # 挙手制の進み具合（counts・last・nominee・queue・total）
    free: Any = None                              # 自由発言の進み具合（FreeFloor）
    qa: Any = None                                # 質疑型の進み具合（qa_floor.QaState）
    dead: Optional[set] = None                    # この会議までに死亡が分かった人（まだ聞いていなければ None）
    emergency: Any = None                         # 緊急会議なら emergency.Emergency（通報の会議なら None）
    start_unknown: bool = False                   # 通報か緊急会議か分からないと、もう警告したか
    start_tick: Optional[int] = None              # 会議サーバーがこの会議を知った tick


class Game:
    def __init__(self, req: StartRequest):
        self.run_id = req.run_id
        self.root = Path(req.history_root).resolve()
        self.roles = {p.name: p.role for p in req.players}
        self.players = [p.name for p in req.players]
        self.model = req.model or ModelSpec()
        self.opts = req.options
        self.book = core.TurnBook()
        self.histories: dict[str, list] = {}
        self.read_cache: dict[str, dict[str, str]] = {}
        self.last_seen: dict[tuple[str, int], int] = {}
        self.turns: dict[tuple[str, int], int] = {}
        self.meetings: list[Meeting] = []
        self.lock = threading.Lock()
        self.floor_lock = threading.Lock()   # 挙手制の次の発言は、1つずつ決める
        self.agent_locks = {n: threading.Lock() for n in self.players}
        self.trust_lock = threading.Lock()
        self.trust_started: set = set()      # 会議の始めの信頼度を聞き終えた会議の番号
        tips_dir = Path(self.opts.tips_dir) if self.opts.tips_dir else Path(__file__).resolve().parent / "tips"
        tips, self.tips_versions = core.load_tips_file(tips_dir, None, self.opts.tips_roles())
        self.tips_text = {r: core.render_tips(r, tips[r]) for r in tips}
        (self.root / "system" / "brain").mkdir(parents=True, exist_ok=True)
        # この試合で会議サーバーが使ったトークン（試合側が終わりに読み、cost.json に足す。mineland/aria/cost.py）
        self.usage = core.UsageCounter(self.root / "system" / "brain" / "usage.json")
        # 同じものを使いみち（speak・vote・bid・trust）ごとに数えたもの（どこに費用がかかっているかを見る）
        self.usage_kinds = core.UsageCounter(self.root / "system" / "brain" / "usage_kinds.json")
        # この試合で使ったプロンプトの版（brain/prompts/ の中身のハッシュ。文面を変えた試合と変える前の試合を見分ける）
        (self.root / "system" / "brain" / "prompts.json").write_text(json.dumps(
            {"version": core.prompts_hash(), "dir": str(core.prompts_dir()),
             **({"qa_version": prompt_render.qa_hash()} if self.opts.floor == "qa" else {}),
             "files": sorted(p.relative_to(core.prompts_dir()).as_posix() for p in core.prompts_dir().rglob("*.poml"))},
            ensure_ascii=False, indent=1), encoding="utf-8")
        for n in self.players:
            d = self.agent_dir(n)
            d.mkdir(parents=True, exist_ok=True)
            for fname in (HISTORY_FILE, "beliefs.jsonl", MEETINGS_FILE, core.trust_store.TRUST_TXT):
                (d / fname).touch()
            if self.opts.use_map:
                (d / core.trust_store.MAP_FILE).write_text(core.MAP_MD, encoding="utf-8")

    def agent_dir(self, name: str) -> Path:
        return self.root / "agents" / name

    def teammate(self, name: str) -> str:
        return next((p for p in self.players if p != name and self.roles.get(p) == "imposter"), "")

    # ── 会議の記録 ──
    def meeting_for(self, st: MeetingState) -> Meeting:
        with self.lock:
            no = st.meeting or (self.meetings[-1].no if self.meetings else 1)
            while len(self.meetings) < no:
                n = len(self.meetings) + 1
                if n == no and st.body:
                    where = f"{st.body_room} で " if st.body_room else ""
                    head = f"会議{n}（tick {st.tick} 開始。{st.reporter or '誰か'} が {where}{st.body} の死体を通報）"
                elif n == no and st.reporter:
                    head = f"会議{n}（tick {st.tick} 開始。{st.reporter} が緊急会議を開いた）"
                else:
                    head = f"会議{n}"
                self.meetings.append(Meeting(no=n, header=head))
            m = self.meetings[no - 1]
            m.dead = (m.dead or set()) | set(st.dead)
            self._note_emergency(m, st)
            # 試合側のチャットを正とし、サーバーが返したのにまだチャットに届いていない発言は後ろに残す
            incoming = merge_chat([(c.speaker, c.message) for c in st.chat], self.players)
            if m.qa is not None:
                incoming = split_joined(incoming, m.chat)
            seen = {(w, _squash(t)) for w, t in incoming}
            pending = [x for x in m.chat if (x[0], _squash(x[1])) not in seen]
            if incoming:
                m.chat = incoming + pending
            return m

    def render_meetings(self, meetings: Optional[list[Meeting]] = None) -> str:
        parts = []
        for m in (self.meetings if meetings is None else meetings):
            lines = [m.header]
            for i, (who, text) in enumerate(m.chat, 1):
                lines.append(f"会議{m.no} #{i} {who}：{' '.join(str(text).split())}")
                nom = m.noms.get((who, _squash(text)))
                if nom:
                    lines.append(f"会議{m.no} 指名：{who} が {nom} を指名した")
            lines += [f"会議{m.no} 結果：{r}" for r in m.results]
            parts.append("\n".join(lines))
        return "\n\n".join(parts) + "\n"

    def _note_emergency(self, m: Meeting, st: MeetingState) -> None:
        """通報者も死体も分からない会議なら、記録係の記録から緊急会議かを調べる（あとから通報だと分かれば取り消す）"""
        if not self.opts.emergency:
            return
        if m.start_tick is None:
            m.start_tick = st.tick
        if st.body or st.reporter:
            m.emergency = None
        elif m.emergency is None and st.tick - m.start_tick > emergency.RETRY_TICKS:
            if not m.start_unknown:
                m.start_unknown = True
                print(f"!! [会議{m.no}] 通報の会議か緊急会議か、記録から分からなかった（tick {m.start_tick}）。"
                      "開いた人に理由を話させる処理は動かない", flush=True)
        elif m.emergency is None:
            try:
                m.emergency = emergency.find(self.root / "system", self.players, st.tick)
            except Exception as e:  # noqa: BLE001  調べられなくても会議は続ける
                print(f"[会議{m.no}] 緊急会議かを調べられなかった（{type(e).__name__}: {e}）", flush=True)
            if m.emergency:
                who = m.emergency.opener
                m.header = f"会議{m.no}（tick {m.emergency.tick} 開始。" + (f"{who} が緊急会議を開いた）" if who else "緊急会議）")
                print(f"[会議{m.no}] 緊急会議（開いた人：{who or '分からない'}。理由：{m.emergency.reason or '分からない'}）",
                      flush=True)

    def new_dead(self, m: Meeting, st: MeetingState) -> Optional[list[str]]:
        """前の会議のあとに死亡が分かった人。前の会議の様子を聞いていなければ、死亡者がいないときだけ [] を返す"""
        dead = {p for p in st.dead if p not in st.ejected}
        if m.no == 1 or not dead:
            return sorted(dead)
        before = self.meetings[m.no - 2].dead
        return None if before is None else sorted(dead - before)

    def emergency_text(self, name: str, st: MeetingState, guide: bool = True) -> str:
        """緊急会議なら、その事実（全員に同じ文）と、クルーには進め方。それ以外の会議では空"""
        no = st.meeting or len(self.meetings)
        if not 1 <= no <= len(self.meetings) or not self.meetings[no - 1].emergency:
            return ""
        m = self.meetings[no - 1]
        new = self.new_dead(m, st)
        text = emergency.facts(m.emergency, new, first=no == 1)
        if guide and self.roles[name] != "imposter":
            text += emergency.crew_guide(m.emergency, name, new)
        return text

    def sync_meetings(self, name: str) -> None:
        """本人の meetings.log を最新にする（ターンの初めに呼ぶ）"""
        with self.lock:
            text = self.render_meetings()
        (self.agent_dir(name) / MEETINGS_FILE).write_text(text, encoding="utf-8")
        self.sync_master()

    def sync_master(self) -> None:
        """会議の記録の正本（system/brain/meetings_master.md）を最新にする"""
        with self.lock:
            text = self.render_meetings()
            (self.root / "system" / "brain" / "meetings_master.md").write_text(text, encoding="utf-8")

    def log_turn(self, name: str, rec: dict) -> None:
        with self.lock:
            with open(self.root / "system" / "brain" / f"{name}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


GAMES: dict[str, Game] = {}
_GAMES_LOCK = threading.Lock()
LAST_MODEL: Optional[ModelSpec] = None   # 最後に /game/start した試合のモデル（/coach でモデルを省略したとき使う）
_COACH_LOCK = threading.Lock()           # 同じ tips_dir を2人で同時に書き直さないように


def get_game(st: MeetingState) -> Game:
    with _GAMES_LOCK:
        g = GAMES.get(st.run_id)
        if g is None and st.history_root and st.players:
            g = GAMES[st.run_id] = Game(StartRequest(run_id=st.run_id, history_root=st.history_root,
                                                     players=st.players, model=st.model))
    if g is None:
        raise HTTPException(404, f"試合 {st.run_id} は /game/start されていない")
    if st.agent and st.agent not in g.roles:
        raise HTTPException(400, f"{st.agent} はこの試合のプレイヤーではない")
    if st.agent and st.agent in g.opts.humans:
        raise HTTPException(400, f"{st.agent} は人間のプレイヤーなので、このサーバーは代わりに話さない・投票しない")
    return g


# ──────────────────────────────────────────────
# 1ターン
# ──────────────────────────────────────────────
def system_prompt(g: Game, name: str, st: MeetingState, phase: str) -> str:
    """そのターンの system。版に wording.json があれば、最後に言い換えをかける（投票の文への差し替えのあと）"""
    return core.reword(g.roles[name], _system_prompt(g, name, st, phase))


def _system_prompt(g: Game, name: str, st: MeetingState, phase: str) -> str:
    rules = ""
    if g.opts.rules:
        dead = [p for p in st.dead if p not in st.ejected]
        ej = {p: core.ROLE_JA.get(r, "役職不明") for p, r in st.ejected.items()}
        rules = core.game_state_text(g.players, g.roles, dead, ej)
        note = core.task_note(g.opts.task_sec)
        rules += "\n" + note + "\n" if note else ""
    rules += g.emergency_text(name, st)
    if g.roles[name] == "imposter":
        text = core.imposter_prompt(name, g.teammate(name), g.opts.imposter_style, g.tips_text["imposter"],
                                    g.opts.use_map, rules, trust=g.opts.trust)
    else:
        text = core.crew_prompt(name, g.opts.crew_style, g.tips_text["crewmate"], g.opts.use_map, rules,
                                trust=g.opts.trust)
    if phase == "vote":
        return text.replace(core.SPEAK_RULE, core.VOTE_RULE)
    if g.opts.floor == "bid":
        return text + core.FLOOR_RULE
    if g.opts.floor == "qa":
        return text + "\n" + qa_floor.text("rule")
    return text + core.FREE_RULE if g.opts.floor == "free" else text


def real_model(g: Game, spec: ModelSpec, kind: str):
    """本物のモデル。呼び出しのトークンは、この試合の usage（system/brain/usage.json と usage_kinds.json）に数える"""
    return core.make_real_model(spec.provider, spec.name, spec.effort, base_url=spec.base_url,
                                temperature=spec.temperature, extra_body=spec.extra_body,
                                callbacks=[g.usage.handler(spec.name or "unknown"), g.usage_kinds.handler(kind)])


def make_model(g: Game, name: str, st: MeetingState, phase: str, qa: str = ""):
    if FAKE:
        return FakeBrainModel(owner=name, phase=phase, others=[p for p in (st.alive or g.players) if p != name],
                              floor=g.opts.floor == "bid", trust=g.opts.trust, qa=qa, callbacks=[g.usage.handler("fake"), g.usage_kinds.handler(phase)])
    spec = st.model or g.model
    return real_model(g, spec, phase)


def records_text(g: Game, name: str, m: Meeting) -> str:
    """本人の記録のうち、まだ渡していないもの（行動履歴・今の信頼度・前の会議・マップ・この会議の始まり方）。
    渡したものは read_cache に覚える（読み直しても「変わっていない」で済み、捨てたターンでは一緒に巻き戻る）"""
    cache = g.read_cache.setdefault(name, {}) if g.opts.keep_history else {}
    d = g.agent_dir(name)
    out = []

    def give(key: str, title: str, text: str) -> None:
        old = cache.get(key)
        if not text.strip() or text == old:
            return
        cache[key] = text
        if old and text.startswith(old):
            title, text = f"{title}（前に渡したあとに増えた行）", text[len(old):]
        if not key.startswith("#meeting"):   # 会議の記録（ほかの人の発言）は言い換えない
            text = core.reword(g.roles[name], text)
        out.append(f"【{title}】\n{text.strip()}")

    def read(fname: str) -> str:
        p = d / fname
        return p.read_text(encoding="utf-8") if p.is_file() else ""

    give(f"#head{m.no}", "この会議の始まり方", m.header)
    give("/" + HISTORY_FILE, f"/{HISTORY_FILE}", read(HISTORY_FILE))
    if g.opts.trust:   # 変えたときの記録（後ろの部分）は長いので渡さない
        give("#trust", f"/{core.trust_store.TRUST_TXT} の今の信頼度",
             read(core.trust_store.TRUST_TXT).split("\n変えたときの記録")[0])
    with g.lock:
        before = [(x.no, g.render_meetings([x])) for x in g.meetings if x.no < m.no]
    for no, text in before:
        give(f"#meeting{no}", f"/{MEETINGS_FILE} の会議{no}", text)
    if g.opts.use_map:
        give("/" + core.trust_store.MAP_FILE, f"/{core.trust_store.MAP_FILE}", read(core.trust_store.MAP_FILE))
    if not out:
        return "\n（あなたの記録は、前に渡したものから変わっていない）"
    return ("\n\nあなたの記録を渡しておく。これで記録は確かめられるので、同じものをツールで読み直さなくてよい。\n"
            + "\n\n".join(out) + "\n")


def run_turn(g: Game, name: str, st: MeetingState, phase: str, head: Optional[str] = None,
             commit: bool = True, qa: str = "") -> dict:
    """phase="speak" なら発言、"vote" なら票を決める。会議の記録を書き、本人の deepagents を1ターン動かす。
    commit=False なら発言を会議の記録に足さない（自由発言で、古くなった発言を捨てられるように。足すのは呼んだ側）。
    qa は質疑型の会議の番の種類（testimony・ask・answer・summary）。発言に付いた項目を qa に入れて返す"""
    with g.agent_locks[name]:
        m = g.meeting_for(st)
        g.sync_meetings(name)
        turn_no = g.turns.get((name, m.no), 0) + 1
        g.turns[(name, m.no)] = turn_no
        if phase == "vote":
            prompt = f"会議{m.no}の議論が終わった。投票の時間です。あなた（{name}）の投票先を vote ツールで決めて。"
        elif head:  # 挙手制の呼びかけ
            prompt = head
        else:
            prompt = f"会議{m.no}・あなた（{name}）の{turn_no}回目の番です。発言して。"
        if (phase != "vote" and m.emergency and m.emergency.opener == name
                and not any(who == name for who, _ in m.chat)):
            prompt += "\n" + emergency.opener_note(m.emergency)
        cache_before = dict(g.read_cache.get(name, {}))
        if g.opts.embed_records:
            prompt += records_text(g, name, m)
        if g.opts.notify:
            start = g.last_seen.get((name, m.no), 0)
            new = [(i, who, t) for i, (who, t) in enumerate(m.chat, 1) if i > start and who != name]
            head = "これまでの発言：" if start == 0 else "あなたが前に話してから、次の発言があった："
            if new:
                prompt += "\n" + head + "\n" + "\n".join(f"{i}. {who}：{t}" for i, who, t in new)
            else:
                prompt += "\n（まだ誰も発言していない）" if start == 0 else "\n（あなたが前に話してから、新しい発言はない）"

        alive = st.alive or [p for p in g.players if p not in st.dead and p not in st.ejected]
        belief_path = g.agent_dir(name) / "beliefs.jsonl"

        def check(target: str):
            if target not in g.players:
                return f"エラー：{target} というプレイヤーはいない。候補: {', '.join(p for p in g.players if p != name)}"
            if target in st.dead and target not in st.ejected:
                return f"エラー：{target} はもう死んでいる。"
            if target in st.ejected:
                return f"エラー：{target} はもう追放されている。"
            return None

        nominees = alive if g.opts.floor == "bid" else None
        if g.opts.trust:
            tctx = core.TrustCtx(root=g.root, owner=name, targets=[p for p in alive if p != name], meeting=m.no,
                                 tick=st.tick, mate=g.teammate(name) if g.roles[name] == "imposter" else "")
            if phase == "vote":
                tools = [core.make_vote(name, alive, g.book, g.opts.reason_first, trust=tctx)]
            elif qa:
                tools = [core.make_qa_speak(name, g.book, qa, [p for p in alive if p != name], trust=tctx)]
            else:
                tools = [core.make_speak(name, g.book, nominees, trust=tctx)]
        elif phase == "vote":
            tools = [core.make_vote(name, alive, g.book, g.opts.reason_first),
                     core.make_update_belief(name, belief_path, check)]
        elif qa:
            tools = [core.make_qa_speak(name, g.book, qa, [p for p in alive if p != name]),
                     core.make_update_belief(name, belief_path, check)]
        else:
            tools = [core.make_speak(name, g.book, nominees),
                     core.make_update_belief(name, belief_path, check)]
        tools = core.reword_tools(g.roles[name], tools)
        done = (lambda: name in g.book.voted) if phase == "vote" else (lambda: name in g.book.spoken)  # noqa: E731
        middleware = []
        if g.opts.end_turn:
            middleware.append(core.make_end_turn(done, f"{name}_{phase}"))
        if g.opts.keep_history and g.opts.dedupe_reads:
            middleware.append(core.make_read_cache(name, g.agent_dir(name),
                                                   lambda: g.read_cache.setdefault(name, {})))
        prev = list(g.histories.get(name, [])) if g.opts.keep_history else []
        cache_snap = dict(g.read_cache.get(name, {}))

        t0 = time.time()
        result, error, timer = None, None, core.TurnTimer()
        for attempt in range(1, g.opts.retries + 2):
            g.book.spoken.pop(name, None)
            g.book.nominated.pop(name, None)
            g.book.qa.pop(name, None)
            g.book.voted.pop(name, None)
            g.book.acted_at.pop(name, None)
            g.read_cache[name] = dict(cache_snap)
            agent = core.build_agent(model=make_model(g, name, st, phase, qa), tools=tools,
                                     system_prompt=system_prompt(g, name, st, phase), root=g.agent_dir(name),
                                     permissions=core.FACT_FILES_DENY, middleware=middleware,
                                     harness=g.opts.harness)
            timer = core.TurnTimer()
            try:
                result = agent.invoke({"messages": prev + [{"role": "user", "content": prompt}]},
                                      config={"recursion_limit": g.opts.max_steps, "callbacks": [timer]})
                break
            except Exception as e:  # noqa: BLE001  エラーでも試合は止めない（発言なし・skip として返す）
                if core.is_recursion(e):
                    error = "手数切れ"
                    break
                if not (core.is_rate_limit(e) or core.is_overloaded(e)) or attempt > g.opts.retries:
                    error = f"{type(e).__name__}: {str(e)[:200]}"
                    break
                wait = core.wait_seconds(e)
                if wait is not None and wait > g.opts.max_wait:
                    error = f"上限（待ち時間 {wait:.0f} 秒）"
                    break
                time.sleep((wait if wait is not None else 5 * attempt) + 1)

        msgs = result["messages"] if result else []
        if not result:   # このターンは記憶に残らないので、渡した・読んだ記録も渡していないことにする
            g.read_cache[name] = cache_before
        if result and g.opts.keep_history:
            g.histories[name] = list(msgs)
        thought = "\n".join(_text_of(x.content) for x in msgs[len(prev):]
                            if isinstance(x, AIMessage) and _text_of(x.content).strip())
        speech = g.book.spoken.pop(name, "") if phase != "vote" else ""
        ballot = g.book.voted.pop(name, None) if phase == "vote" else None
        nominated = g.book.nominated.pop(name, "") if speech else ""
        meta = g.book.qa.pop(name, None) or {}
        if speech and commit:
            with g.lock:
                m.chat.append((name, cap_speech(speech)))
                if nominated:
                    m.noms[(name, _squash(cap_speech(speech)))] = nominated
            g.sync_master()
        with g.lock:
            g.last_seen[(name, m.no)] = len(m.chat)
        elapsed = time.time() - t0
        g.log_turn(name, dict(
            time=time.strftime("%H:%M:%S"), meeting=m.no, turn=turn_no, phase=phase, tick=st.tick, prompt=prompt,
            steps=[_step(x) for x in msgs[len(prev):]], speech=speech, nominated=nominated, ballot=ballot, thought=thought,
            elapsed_sec=round(elapsed, 2), calls=timer.calls, error=error,
        ))
        what = "（パス）" if meta.get("act") == "pass" else (f"票 → {ballot['target']}" if ballot else "票なし") if phase == "vote" else (speech or "（発言なし）")
        print(f"[会議{m.no}] {name}（{g.roles[name]}）{'投票' if phase == 'vote' else f'{turn_no}回目'}："
              f"{what}  ／ {elapsed:.1f} 秒・LLM {len(timer.calls)} 回" + (f"・エラー {error}" if error else ""),
              flush=True)
        if nominated:
            print(f"[会議{m.no}] {name} → {nominated} を指名", flush=True)
        return dict(speech=speech, ballot=ballot, thought=thought, elapsed=elapsed, calls=len(timer.calls), error=error,
                    nominated=nominated, qa=meta)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return str(content)


def _step(m) -> dict:
    if isinstance(m, AIMessage):
        return {"ai": _text_of(m.content), "tool_calls": [{"name": t["name"], "args": t["args"]} for t in m.tool_calls]}
    if isinstance(m, ToolMessage):
        return {"tool": m.name, "result": str(m.content)[:500]}
    return {m.type: _text_of(m.content)[:500]}


# ──────────────────────────────────────────────
# 会議の始めの信頼度
# ──────────────────────────────────────────────
def start_trust(g: Game, st: MeetingState) -> None:
    """会議の最初の呼び出しで1回だけ、生きている全員に信頼度を見直させる（同時に、ツールなしの短い呼び出し）"""
    if not g.opts.trust:
        return
    m = g.meeting_for(st)
    with g.trust_lock:
        if m.no in g.trust_started:
            return
        g.trust_started.add(m.no)
        t0 = time.time()
        alive = [p for p in (st.alive or [x for x in g.players if x not in st.dead and x not in st.ejected])
                 if p in g.roles and p not in g.opts.humans]
        dead = [p for p in st.dead if p not in st.ejected]
        situation = (f"会議{m.no}が始まった（tick {st.tick}）。"
                     + (f"{st.reporter} が{' ' + st.body_room + ' で' if st.body_room else ''} {st.body} の死体を通報した。"
                        if st.body and st.reporter else (f"{st.reporter} が緊急会議を開いた。" if st.reporter else ""))
                     + g.emergency_text("", st, guide=False)
                     + (f"ここまでに死亡が分かっている人: {', '.join(dead)}。" if dead else ""))

        def ask(p):
            mate = g.teammate(p) if g.roles[p] == "imposter" else ""
            targets = [x for x in alive if x != p]
            d = g.agent_dir(p)
            prev = core.trust_store.latest(d)
            if not prev:
                prev = core.trust_store.initial(p, g.players, g.roles[p], mate)
            prev = {t: prev.get(t, core.trust_store.NEUTRAL) for t in targets}
            hist = (d / HISTORY_FILE).read_text(encoding="utf-8") if (d / HISTORY_FILE).exists() else ""
            system, user = core.trust_start_messages(p, g.roles[p], mate, hist, prev, targets, situation)
            trust, reasons, sec = core.ask_trust(trust_model(g, p, st), system, user)
            if trust is None:
                trust, reasons = dict(prev), {}
            if mate and mate in targets:
                trust[mate] = 100
            values, why, _ = core.trust_store.validate(trust, reasons, targets, prev, strict=False)
            core.trust_store.record(g.root, p, st.tick, "meeting_start", values, why, meeting=m.no)
            return p, len(why)

        with ThreadPoolExecutor(max_workers=max(1, len(alive))) as ex:
            changed = dict(ex.map(ask, alive))
        print(f"[会議{m.no}] 会議の始めの信頼度：" + "、".join(f"{p} {n} 人を変えた" for p, n in changed.items())
              + f"（{time.time() - t0:.1f} 秒）", flush=True)


class FakeTrustModel:
    """偽物のモデルの信頼度（API なし）"""

    def __init__(self, name: str, others: list):
        self.name, self.others = name, others

    def invoke(self, messages):
        return AIMessage(content=json.dumps({"trust": {o: 40 for o in self.others},
                                             "reasons": {o: "偽物" for o in self.others}}, ensure_ascii=False))


def trust_model(g: Game, name: str, st: MeetingState):
    if FAKE:
        return FakeTrustModel(name, [p for p in (st.alive or g.players) if p != name])
    spec = st.model or g.model
    return real_model(g, spec, "trust")


# ──────────────────────────────────────────────
# エンドポイント
# ──────────────────────────────────────────────
@app.get("/health")
def health() -> dict:
    return {"ok": True, "fake": FAKE, "games": list(GAMES)}


@app.post("/game/start")
def game_start(req: StartRequest) -> dict:
    g = Game(req)
    with _GAMES_LOCK:
        GAMES[req.run_id] = g
    global LAST_MODEL
    if req.model is not None:
        LAST_MODEL = req.model
    if g.opts.floor == "qa":
        threading.Thread(target=_warm_qa, daemon=True).start()
    print(f"[試合開始] {req.run_id}：{', '.join(f'{p.name}（{p.role}）' for p in req.players)} ／ "
          f"モデル {'偽物' if FAKE else (g.model.name or '指定なし')}（考える量 {g.model.effort or 'モデルの既定'}、"
          f"話したい度は {bid_spec(g.model, g.opts.bid_effort).effort or 'モデルの既定'}） ／ 記録 {g.root}", flush=True)
    styled = [r for r, st in (("crewmate", g.opts.crew_style), ("imposter", g.opts.imposter_style)) if st == "tips"]
    if styled:
        print(f"[試合開始] tips：{'・'.join(f'{r} 版 {g.tips_versions[r]}' for r in styled)}"
              f"（{g.opts.tips_dir or 'brain/tips'}）", flush=True)
    return {"ok": True, "run_id": req.run_id, "players": g.players}


@app.post("/meeting/speak", response_model=SpeakResponse)
def speak(st: MeetingState) -> SpeakResponse:
    g = get_game(st)
    if not st.agent:
        raise HTTPException(400, "agent（話す人の名前）がない")
    start_trust(g, st)
    r = run_turn(g, st.agent, st, "speak")
    return SpeakResponse(message=r["speech"], thought=r["thought"], elapsed_sec=round(r["elapsed"], 2),
                         calls=r["calls"], error=r["error"])


@app.post("/meeting/vote", response_model=VoteResponse)
def vote(st: MeetingState) -> VoteResponse:
    g = get_game(st)
    if not st.agent:
        raise HTTPException(400, "agent（投票する人の名前）がない")
    start_trust(g, st)
    r = run_turn(g, st.agent, st, "vote")
    b = r["ballot"] or {}
    m = g.meeting_for(st)
    if m.qa is not None and b:
        plan = m.qa.plans.get(st.agent, "")
        qa_log(g, m, kind="vote", who=st.agent, to=b.get("target"), plan=plan, reason=b.get("reason", ""),
               kept=None if plan in ("", "undecided") else plan == b.get("target"))
    target = b.get("target") or "skip"
    alive = st.alive or g.players
    if target != "skip" and target not in alive:  # 念のため（ツールの時点で弾いている）
        target = "skip"
    return VoteResponse(vote=target, reason=b.get("reason", ""), thought=r["thought"],
                        elapsed_sec=round(r["elapsed"], 2), calls=r["calls"],
                        error=r["error"] or (None if b else "投票しなかった"))


class FakeBidModel:
    """偽物のモデルの話したい度（API なし）。名前とこれまでの発言の数から決まる"""

    def __init__(self, name: str, salt: str):
        self.name, self.salt = name, salt

    def invoke(self, messages):
        n = str(getattr(messages[-1], "content", "")).count("\n")
        r = random.Random(f"{self.salt}:{self.name}:{n}")
        return AIMessage(content=json.dumps({"want": r.choice([0, 1, 3, 5, 6, 8, 9]), "reason": "偽物"},
                                            ensure_ascii=False))


def bid_model(g: Game, name: str, st: MeetingState):
    if FAKE:
        return FakeBidModel(name, f"{g.run_id}:{st.meeting}")
    return real_model(g, bid_spec(st.model or g.model, g.opts.bid_effort), "bid")


def bid_spec(spec: ModelSpec, effort: Optional[str]) -> ModelSpec:
    """話したい度を聞くときの設定。考える量を指定できる OpenAI のモデルだけ、考える量を減らす（ほかは渡すとエラーになりうる）"""
    if (not effort or spec.effort or spec.base_url or spec.provider != "openai"
            or not re.match(r"(gpt-[5-9]|o\d)", spec.name or "")):
        return spec
    return spec.model_copy(update={"effort": effort})


def _warm_qa() -> None:
    """質疑型の文を試合の始めに展開しておく。書き間違いがあれば、会議の前に画面で分かる"""
    try:
        qa_floor.warm()
        print(f"[質疑型] 文の版 {prompt_render.qa_hash()}（brain/prompts/qa/）を読み込んだ", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"!! [質疑型] brain/prompts/qa/ の文を展開できない。直して会議サーバーを立て直す：{e}", flush=True)


@app.post("/meeting/floor", response_model=FloorResponse)
def floor(st: MeetingState) -> FloorResponse:
    """挙手制の次の発言。最初の一巡のあとは、全員の話したい度を同時に聞いて話す人を選び、その人を1ターン動かす"""
    g = get_game(st)
    rules = g.opts.floor_rules()
    t0 = time.time()
    start_trust(g, st)
    if g.opts.floor == "qa":
        with g.floor_lock:
            return qa_next(g, st, t0)
    with g.floor_lock:
        m = g.meeting_for(st)
        alive = [p for p in (st.alive or [x for x in g.players if x not in st.dead and x not in st.ejected])
                 if p in g.roles and p not in g.opts.humans]
        f = m.floor
        if not f:  # この会議の最初の呼び出し。最初の一巡の順番を決める（通報者が先、あとは会議ごとに決まった乱数）
            opener = st.reporter or (m.emergency.opener if m.emergency else None)
            rest = sorted(p for p in alive if p != opener)
            random.Random(f"{g.run_id}:{m.no}").shuffle(rest)
            order = ([opener] if opener in alive else []) + rest
            f.update(counts={p: 0 for p in alive}, last=None, nominee=None, nominated_by=None, total=0,
                     queue=order if rules.first_round else [])
        bids, scores, why = {}, {}, ""
        speaker = None
        while f["queue"] and speaker is None:
            cand = f["queue"].pop(0)
            if cand in alive:
                speaker, why = cand, "最初の一巡"
        if speaker is None:
            cands = [p for p in alive if f["counts"].get(p, 0) < rules.max_per_player]
            if f["total"] >= rules.max_total or not cands:
                return _floor_done(g, m, f"発言の数が上限（{rules.max_total}）に達した" if cands else "全員が発言の上限に達した", t0)
            with g.lock:
                lines = [f"{who}：{t}" for who, t in m.chat]

            def bid_round(last_call: bool):
                def ask(p):
                    nb = f["nominated_by"] if p == f["nominee"] else None
                    notes = (core.trust_notes(g.agent_dir(p)) if g.opts.trust
                             else core.belief_notes(g.agent_dir(p) / "beliefs.jsonl"))
                    hist = g.agent_dir(p) / HISTORY_FILE
                    history_md = hist.read_text(encoding="utf-8") if hist.exists() else ""
                    system, user = core.bid_messages(p, g.roles[p], lines, f["counts"].get(p, 0), nb, g.teammate(p),
                                                     notes, history_md=history_md, last_call=last_call,
                                                     situation=g.emergency_text(p, st))
                    return p, core.ask_bid(bid_model(g, p, st), system, user)

                with ThreadPoolExecutor(max_workers=max(1, len(cands))) as ex:
                    got = dict(ex.map(ask, cands))
                bids = {p: dict(want=w, reason=r, sec=sec) for p, (w, r, sec) in got.items()}
                speaker, scores = core.choose_speaker({p: got[p][0] for p in cands}, f["counts"], f["last"],
                                                      f["nominee"], rules,
                                                      random.Random(f"{g.run_id}:{m.no}:{f['total']}:{int(last_call)}"))
                rec = dict(time=time.strftime("%H:%M:%S"), meeting=m.no, no=f["total"] + 1, last=f["last"],
                           nominee=f["nominee"], speaker=speaker, last_call=last_call, bids=bids, scores=scores,
                           sec=round(time.time() - t0, 2))
                with g.lock, open(g.root / "system" / "brain" / "floor.jsonl", "a", encoding="utf-8") as fp:
                    fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
                print(f"[会議{m.no}] {'最後の確認' if last_call else '挙手'}：" + "、".join(
                    f"{p} {'×' if got[p][0] is None else int(got[p][0])}" + ("（指名）" if p == f["nominee"] else "")
                    for p in cands) + f" → {speaker or '話したい人がいない'}（{rec['sec']} 秒）", flush=True)
                return speaker, bids, scores

            speaker, bids, scores = bid_round(False)
            why = "挙手"
            # 誰も手を挙げなかったら、終える前に一度だけ「最後の確認」で聞き直す（話した人が出たら、次に静かになったときにまた聞く）
            if speaker is None and rules.last_call and f.get("last_call_at") != f["total"]:
                f["last_call_at"] = f["total"]
                speaker, bids, scores = bid_round(True)
                why = "最後の確認で挙手"
            if speaker is None:
                return _floor_done(g, m, "話したい人がいなくなった", t0, bids, scores)

        head = (f"会議{m.no}。最初の一巡で、あなた（{speaker}）の番です。発言して。" if why == "最初の一巡" else
                f"会議{m.no}。" + ("議論を終える前の最後の確認で手を挙げた人の中から、" if why == "最後の確認で挙手"
                                    else "手を挙げた人の中から、") + f"あなた（{speaker}）が次に話す人に選ばれた。"
                + (f"{f['nominated_by']} があなたを指名していた。" if speaker == f["nominee"] else "") + "発言して。")
        r = run_turn(g, speaker, st.model_copy(update={"agent": speaker}), "speak", head=head)
        f["counts"][speaker] = f["counts"].get(speaker, 0) + 1
        f["total"] += 1
        f["last"] = speaker
        nom = r.get("nominated") or ""
        f["nominee"], f["nominated_by"] = (nom or None), (speaker if nom else None)
    return FloorResponse(speaker=speaker, message=r["speech"], nominated=nom, reason=why, bids=bids, scores=scores,
                         elapsed_sec=round(time.time() - t0, 2), calls=r["calls"], error=r["error"])


def _floor_done(g: Game, m: Meeting, why: str, t0: float, bids: Optional[dict] = None,
                scores: Optional[dict] = None) -> FloorResponse:
    print(f"[会議{m.no}] 議論を終える：{why}", flush=True)
    return FloorResponse(done=True, reason=why, bids=bids or {}, scores=scores or {},
                         elapsed_sec=round(time.time() - t0, 2))


# ──────────────────────────────────────────────
# 質疑型（floor = "qa"）。流れと文面は qa_floor.py
# ──────────────────────────────────────────────
def qa_log(g: Game, m: Meeting, **rec) -> None:
    with g.lock:
        m.qa.seq += 1
        row = dict(meeting=m.no, seq=m.qa.seq, time=time.strftime("%H:%M:%S"), **rec)
        with open(g.root / "system" / "brain" / "qa.jsonl", "a", encoding="utf-8") as fp:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")


def _qa_bids(g: Game, m: Meeting, st: MeetingState, alive: list[str], slots: int) -> dict[str, dict]:
    """サイクルの初めに、全員の話したい度と、誰に何を聞きたいかを同時に聞く"""
    q = m.qa
    with g.lock:
        lines = [f"{who}：{t}" for who, t in m.chat]
    cands = [p for p in alive if q.turns.get(p, 0) < g.opts.qa_max_per_player]

    def ask(p: str):
        targets = [x for x in alive if x != p]
        notes = (core.trust_notes(g.agent_dir(p)) if g.opts.trust
                 else core.belief_notes(g.agent_dir(p) / "beliefs.jsonl"))
        hist = g.agent_dir(p) / HISTORY_FILE
        system, user = core.bid_messages(p, g.roles[p], lines, sum(1 for w, _ in m.chat if w == p), None, g.teammate(p),
                                         notes, history_md=hist.read_text(encoding="utf-8") if hist.exists() else "",
                                         situation=g.emergency_text(p, st),
                                         tasks=core.task_note(g.opts.task_sec) if g.opts.rules else "")
        more = ("\n" + qa_floor.text("bid", topics="／".join(qa_floor.TOPICS)),
                "\n\n" + qa_floor.text("bid_state", cycle=q.cycle, cycles=g.opts.qa_cycles, slots=slots,
                                       targets=", ".join(targets), questions=qa_floor.questions_text(q.questions)))
        raw = {}

        class Keep:      # ask_bid は話したい度と理由だけを返すので、元の返事を取っておいて相手と種類を読む
            def __init__(self, inner):
                self.inner = inner

            def invoke(self, messages):
                r = self.inner.invoke(messages)
                raw["text"] = _text_of(getattr(r, "content", r))
                return r
        want, why, sec = core.ask_bid(Keep(bid_model(g, p, st)), system + more[0], user + more[1])
        to, topic = qa_floor.parse_plan(raw.get("text", ""), targets)
        return p, dict(want=want, reason=why, to=to, topic=topic, sec=sec)

    with ThreadPoolExecutor(max_workers=max(1, len(cands))) as ex:
        return dict(ex.map(ask, cands))


def qa_next(g: Game, st: MeetingState, t0: float) -> FloorResponse:
    """質疑型の会議の次の発言を 1 つ返す。全員の総括が終わったら done"""
    m = g.meeting_for(st)
    alive = [p for p in (st.alive or [x for x in g.players if x not in st.dead and x not in st.ejected])
             if p in g.roles and p not in g.opts.humans]
    o = g.opts
    if m.qa is None:
        q = m.qa = qa_floor.QaState()
        first = st.reporter or (m.emergency.opener if m.emergency else None)
        rest = sorted(p for p in alive if p != first)
        random.Random(f"{g.run_id}:{m.no}:testimony").shuffle(rest)
        q.order = ([first] if first in alive else []) + rest
        if m.emergency and m.emergency.opener in alive:
            q.opener = m.emergency.opener
    q = m.qa

    def turn(who: str, kind: str, head: str, commit: bool = True) -> dict:
        return run_turn(g, who, st.model_copy(update={"agent": who}), "speak", head=head, commit=commit, qa=kind)

    def reply(who: str, text: str, why: str, r: Optional[dict] = None, bids: Optional[dict] = None) -> FloorResponse:
        r = r or {}
        return FloorResponse(speaker=who, message=cap_speech(text), nominated=(r.get("qa") or {}).get("to", ""), reason=why,
                             bids=bids or {}, elapsed_sec=round(time.time() - t0, 2), calls=r.get("calls", 0),
                             error=r.get("error"))

    def end_qa(why: str) -> None:
        q.stage, q.in_cycle, q.reason = "summary", False, why
        qa_log(g, m, kind="qa_end", cycle=q.cycle, reason=why)
        print(f"[会議{m.no}] 質疑を終える：{why}", flush=True)

    while True:
        # 0. 緊急会議を開いた人の理由
        if q.opener:
            who, q.opener = q.opener, ""
            r = turn(who, "testimony", qa_floor.text("opening", no=m.no, name=who))
            qa_log(g, m, kind="opening", who=who, text=r["speech"], sec=round(r["elapsed"], 2), error=r["error"])
            if r["speech"]:
                q.order = [p for p in q.order if p != who]
                return reply(who, r["speech"], "会議を開いた理由", r)
            continue    # 作れなかったら、ほかの人と一緒に証言する

        # 1. 証言：同時に書いてためておき、1 つずつ流す
        if q.stage == "testimony":
            if q.order:
                who_all = [p for p in q.order if p in alive]
                q.order = []
                with ThreadPoolExecutor(max_workers=max(1, len(who_all))) as ex:
                    rs = list(ex.map(lambda p: turn(p, "testimony", qa_floor.text("testimony", no=m.no, name=p, body=st.body or "",
                                                                                    imposter=g.roles[p] == "imposter"),
                                                    commit=False), who_all))
                q.outbox = list(zip(who_all, rs))
            while q.outbox:
                who, r = q.outbox.pop(0)
                text = cap_speech(r["speech"]) if r["speech"] else ""
                qa_log(g, m, kind="testimony", who=who, text=text, sec=round(r["elapsed"], 2), error=r["error"])
                if text:
                    with g.lock:
                        m.chat.append((who, text))
                    g.sync_master()
                    return reply(who, text, "証言", r)
            q.stage = "qa"
            if o.qa_cycles <= 0:
                end_qa("質疑なしの設定")

        # 2. 質疑
        if q.pending:
            ask, q.pending = q.pending, None
            who = ask["to"]
            if who in alive:
                r = turn(who, "answer", qa_floor.text("answer", no=m.no, name=who, asker=ask["who"], question=ask["text"]))
                qa_log(g, m, kind="answer", cycle=q.cycle, who=who, to=ask["who"], question=ask["no"], text=r["speech"],
                       sec=round(r["elapsed"], 2), error=r["error"])
                if r["speech"]:
                    ask["answered"] = True
                    return reply(who, r["speech"], f"{ask['who']} への回答", r)
            continue
        if q.stage == "qa" and not q.in_cycle:
            if q.cycle >= o.qa_cycles:
                end_qa(f"最大の {o.qa_cycles} サイクルが終わった")
                continue
            q.cycle += 1
            q.slots = max(1, o.qa_speakers or len(alive) // 2)
            q.bids = _qa_bids(g, m, st, alive, q.slots)
            q.cands = qa_floor.rank(q.bids, q.turns, o.qa_threshold, o.qa_max_per_player,
                                    random.Random(f"{g.run_id}:{m.no}:{q.cycle}"))
            q.passes, q.spoke, q.in_cycle = 0, False, True
            qa_log(g, m, kind="bids", cycle=q.cycle, slots=q.slots, order=list(q.cands), bids=q.bids)
            print(f"[会議{m.no}] 質疑 {q.cycle} サイクル目：" + "、".join(
                f"{p} {'×' if b['want'] is None else int(b['want'])}" + (f"→{b['to']}" if b["to"] else "")
                for p, b in q.bids.items()) + f" ／ 順番 {'・'.join(q.cands) or 'なし'}（{q.slots} 人まで）", flush=True)
            if not q.cands:
                end_qa("話したい人がいなくなった")
                continue
        if q.stage == "qa":
            q.cands = [p for p in q.cands if p in alive]
            if q.slots <= 0 or not q.cands or q.passes >= qa_floor.PASS_LIMIT:
                q.in_cycle = False
                if not q.spoke:
                    end_qa("番が来た全員が話さなかった")
                continue
            who = q.cands.pop(0)
            r = turn(who, "ask", qa_floor.text(
                "ask", no=m.no, name=who, cycle=q.cycle, cycles=o.qa_cycles, questions=qa_floor.questions_text(q.questions)))
            meta, bid = r["qa"], q.bids.get(who, {})
            rec = dict(kind="ask", cycle=q.cycle, who=who, act=meta.get("act") or "error", to=meta.get("to", ""),
                       topic=meta.get("topic", ""), text=r["speech"], want=bid.get("want"),
                       planned={k: bid.get(k) for k in ("reason", "to", "topic")}, sec=round(r["elapsed"], 2),
                       error=r["error"])
            if not r["speech"]:
                if meta.get("act") == "pass":
                    q.passes += 1
                    rec["why"] = meta.get("why", "")
                qa_log(g, m, **rec)
                continue        # 枠は減らさず、次に高い人へ
            q.passes, q.spoke = 0, True
            q.slots -= 1
            q.turns[who] = q.turns.get(who, 0) + 1
            if meta.get("act") == "question":
                rec["nth"] = 1 + sum(1 for x in q.questions if (x["to"], x["topic"]) == (meta["to"], meta["topic"]))
                rec["no"] = len(q.questions) + 1
                ask = dict(no=rec["no"], who=who, to=meta["to"], topic=meta["topic"], text=r["speech"], answered=False)
                q.questions.append(ask)
                q.pending = ask
            qa_log(g, m, **rec)
            return reply(who, r["speech"], f"質疑 {q.cycle} サイクル目", r, bids=q.bids)

        # 3. 総括
        if q.stage == "summary":
            if q.summary is None:
                q.summary = sorted(alive)
                random.Random(f"{g.run_id}:{m.no}:summary").shuffle(q.summary)
            q.summary = [p for p in q.summary if p in alive]
            if q.summary:
                who = q.summary.pop(0)
                r = turn(who, "summary", qa_floor.text("summary", no=m.no, name=who, left=len(q.summary)))
                q.plans[who] = r["qa"].get("plan", "")
                qa_log(g, m, kind="summary", who=who, place=len(q.plans), text=r["speech"], plan=q.plans[who],
                       sec=round(r["elapsed"], 2), error=r["error"])
                if r["speech"]:
                    return reply(who, r["speech"], "総括", r)
                continue
            q.stage = "done"
        return _floor_done(g, m, f"全員の総括が終わった（質疑は {q.cycle} サイクル。{q.reason}）", t0)


# ──────────────────────────────────────────────
# 自由発言（floor = "free"）
# ──────────────────────────────────────────────
TICKS_PER_SEC = 20
OPENER_WAIT_TICKS = 30 * TICKS_PER_SEC   # 緊急会議で、開いた人の最初の発言を待つ上限
OPENER_TRIES = 2                         # その発言を作れなかったとき、何回まで試すか


@dataclass
class FreeAgent:
    busy: bool = False
    seen: int = -1               # 最後に「話すかどうか」を決めたときの、ほかの人の発言の数（-1 はまだ決めていない）
    last_post: Optional[int] = None   # 最後に話した tick
    posts: int = 0
    passed: bool = False         # 最後の判断が「今は言うことがない」だった


@dataclass
class FreeFloor:
    start_tick: int
    deadline: int
    cooldown: int
    tick: int
    alive: list
    agents: dict = field(default_factory=dict)     # 名前 → FreeAgent
    outbox: list = field(default_factory=list)     # (話した人, 発言)。試合側がまだ受け取っていない
    writers: int = 0             # いま発言を作っている人数（free_max_writers と比べる）
    done: bool = False
    reason: str = ""
    ready: bool = False          # 会議の始めの信頼度を聞き終えた
    ready_tick: Optional[int] = None   # それを試合側が最初に聞きに来た tick
    opener_tries: int = 0        # 緊急会議を開いた人に、最初の発言を頼んだ回数
    lock: Any = field(default_factory=threading.Lock)


def _others(m: Meeting, name: str) -> int:
    return sum(1 for who, _ in m.chat if who != name)


def free_log(g: Game, rec: dict) -> None:
    with g.lock, open(g.root / "system" / "brain" / "free.jsonl", "a", encoding="utf-8") as fp:
        fp.write(json.dumps(dict(time=time.strftime("%H:%M:%S"), **rec), ensure_ascii=False) + "\n")


def _waiting_opener(m: Meeting, ff: FreeFloor) -> str:
    """緊急会議で、開いた人がまだ理由を話していなければその人の名前。話した・話せない・待ちすぎたなら空（全員が話せる）"""
    who = m.emergency.opener if m.emergency else ""
    if who not in ff.alive or ff.agents[who].posts or any(w == who for w, _ in m.chat):
        return ""
    if ff.ready_tick is not None and ff.tick - ff.ready_tick >= OPENER_WAIT_TICKS:
        return ""
    return who if ff.opener_tries < OPENER_TRIES or ff.agents[who].busy else ""


def free_worker(g: Game, m: Meeting, ff: FreeFloor, name: str, st: MeetingState, opening: bool = False) -> None:
    """1人分：話したい度を聞き、高ければ発言を作る。作っている間に話が進みすぎたら、その発言は捨てる。
    opening は緊急会議を開いた人の最初の発言（話したい度は聞かず、捨てない）"""
    a = ff.agents[name]
    t0 = time.time()
    writing = False
    try:
        with g.lock:
            seen = _others(m, name)
            lines = [f"{who}：{t}" for who, t in m.chat]
        notes = (core.trust_notes(g.agent_dir(name)) if g.opts.trust
                 else core.belief_notes(g.agent_dir(name) / "beliefs.jsonl"))
        hist = g.agent_dir(name) / HISTORY_FILE
        history_md = hist.read_text(encoding="utf-8") if hist.exists() else ""
        system, user = core.bid_messages(name, g.roles[name], lines, a.posts, None, g.teammate(name), notes,
                                         history_md=history_md, free=True, situation=g.emergency_text(name, st))
        want, why, bid_sec = ((10, "緊急会議を開いた理由を話す", 0.0) if opening else
                              core.ask_bid(bid_model(g, name, st), system, user))
        if want is None or want < g.opts.free_threshold or ff.done:
            with ff.lock:
                a.seen, a.passed = seen, True
            free_log(g, dict(meeting=m.no, tick=ff.tick, who=name, act="pass", want=want, reason=why,
                             sec=round(time.time() - t0, 2)))
            print(f"[会議{m.no}] {name}：黙る（話したい度 {want}）", flush=True)
            return
        with ff.lock:
            limit = g.opts.free_max_writers
            if limit and ff.writers >= limit:
                # 同時に話したい人が重なった（a.seen は変えないので、枠が空いたらもう一度話したい度を聞く）
                waiting = True
            else:
                waiting, writing = False, True
                ff.writers += 1
        if waiting:
            free_log(g, dict(meeting=m.no, tick=ff.tick, who=name, act="wait", want=want, reason=why,
                             sec=round(time.time() - t0, 2)))
            return
        head = (f"会議{m.no}。自由に話せる議論の途中で、あなた（{name}）は今話すことにした"
                f"（理由：{why}）。発言して。")
        memory = snapshot_memory(g, name, m.no)
        r = run_turn(g, name, st.model_copy(update={"agent": name, "tick": ff.tick, "chat": []}), "speak", head=head,
                     commit=False)
        text = cap_speech(r["speech"]) if r["speech"] else ""
        with g.lock:
            moved = _others(m, name) - seen
        stale = not opening and g.opts.free_stale > 0 and moved >= g.opts.free_stale
        if not text or stale or ff.done:
            why_drop = "発言なし" if not text else ("時間切れ" if ff.done else f"作っている間に {moved} 件の発言があった")
            if text:
                # 誰にも聞こえていない発言を、本人が「言った」と思い込まないように、このターンを記憶から外す
                restore_memory(g, name, m.no, memory)
            with ff.lock:
                if not text:
                    a.seen, a.passed = seen, True
            free_log(g, dict(meeting=m.no, tick=ff.tick, who=name, act="drop", want=want, reason=why_drop,
                             text=text, sec=round(time.time() - t0, 2)))
            print(f"[会議{m.no}] {name}：発言を捨てた（{why_drop}）", flush=True)
            return
        with g.lock:
            m.chat.append((name, text))
            seen_now = _others(m, name)
        g.sync_master()
        with ff.lock:
            ff.outbox.append((name, text))
            a.seen, a.passed = seen_now, False
            a.last_post, a.posts = ff.tick, a.posts + 1
        free_log(g, dict(meeting=m.no, tick=ff.tick, who=name, act="speak", want=want, reason=why, text=text,
                         sec=round(time.time() - t0, 2), bid_sec=round(bid_sec, 2)))
    except Exception as e:  # noqa: BLE001  1人の失敗で会議は止めない（その人は黙ったことにする）
        with ff.lock:
            a.passed = True
        print(f"[会議{m.no}] {name}：自由発言でエラー（{type(e).__name__}: {e}）", flush=True)
    finally:
        with ff.lock:
            a.busy = False
            if writing:
                ff.writers -= 1


def snapshot_memory(g: Game, name: str, meeting_no: int) -> tuple:
    """ターンの前の、本人の会話の記憶・ファイルを読んだ記録・最後に見た発言の数"""
    with g.lock:
        hist = g.histories.get(name)
        return (list(hist) if hist is not None else None, dict(g.read_cache.get(name, {})),
                g.last_seen.get((name, meeting_no)))


def restore_memory(g: Game, name: str, meeting_no: int, snap: tuple) -> None:
    """snapshot_memory の状態に戻す（捨てた発言のターンをなかったことにする。ターンの記録 system/brain/<名前>.jsonl には残る）。
    ファイルを読んだ記録も戻すのは、記憶から消えた中身を「前と同じ」と返さないため"""
    hist, cache, seen = snap
    with g.lock:
        if hist is None:
            g.histories.pop(name, None)
        else:
            g.histories[name] = hist
        g.read_cache[name] = cache
        if seen is None:
            g.last_seen.pop((name, meeting_no), None)
        else:
            g.last_seen[(name, meeting_no)] = seen


def prewarm_prompts(g: Game, st: MeetingState, alive: list[str]) -> None:
    """会議の始めに、生きている全員の発言のターンと話したい度の system プロンプトを先に展開しておく。
    プロンプトは brain/prompts/ の POML を展開して作り、初めての組み合わせは 1 回 0.7 秒ほどかかるため、
    最初の発言が遅れないように（2 回目からは prompt_render が使い回す）"""
    def one(p: str) -> None:
        try:
            system_prompt(g, p, st, "speak")
            core.bid_messages(p, g.roles[p], [], 0, None, g.teammate(p), "", free=g.opts.floor == "free")
        except Exception as e:  # noqa: BLE001  先に展開できなくても、ターンの中で展開する
            print(f"[会議] {p} のプロンプトを先に展開できなかった（{type(e).__name__}: {e}）", flush=True)
    with ThreadPoolExecutor(max_workers=max(1, len(alive))) as ex:
        list(ex.map(one, alive))


def _free_prepare(g: Game, ff: FreeFloor, st: MeetingState) -> None:
    try:
        warm = threading.Thread(target=prewarm_prompts, args=(g, st, list(ff.alive)), daemon=True)
        warm.start()
        start_trust(g, st)
        warm.join()
    finally:
        ff.ready = True


@app.post("/meeting/free", response_model=FreeResponse)
def free(st: MeetingState) -> FreeResponse:
    """自由発言。試合側が毎 step 呼ぶ（すぐ返る）。話す人の判断と発言は裏のスレッドで進み、できた発言をここで渡す"""
    g = get_game(st)
    m = g.meeting_for(st)
    alive = [p for p in (st.alive or [x for x in g.players if x not in st.dead and x not in st.ejected])
             if p in g.roles and p not in g.opts.humans]
    with g.floor_lock:
        ff = m.free
        if ff is None:
            ff = m.free = FreeFloor(start_tick=st.tick, deadline=st.tick + int(g.opts.free_time * TICKS_PER_SEC),
                                    cooldown=int(g.opts.free_cooldown * TICKS_PER_SEC), tick=st.tick, alive=alive,
                                    agents={p: FreeAgent() for p in alive})
            threading.Thread(target=_free_prepare, args=(g, ff, st), daemon=True).start()
            print(f"[会議{m.no}] 自由発言を始める（{g.opts.free_time:g} 秒・クールダウン {g.opts.free_cooldown:g} 秒・"
                  f"{len(alive)} 人）", flush=True)
    with ff.lock:
        ff.tick = max(ff.tick, st.tick)
        ff.alive = [p for p in alive if p in ff.agents]
        if not ff.done and ff.tick >= ff.deadline:
            ff.done, ff.reason = True, "時間切れ"
        with g.lock:
            others = {p: _others(m, p) for p in ff.alive}
        if (not ff.done and g.opts.free_quiet_end and ff.ready and not ff.outbox
                and all(not ff.agents[p].busy and ff.agents[p].seen == others[p] for p in ff.alive)
                and any(ff.agents[p].passed for p in ff.alive)):
            ff.done, ff.reason = True, "全員が今は言うことがないと決めた"
        start = []
        if ff.ready and ff.ready_tick is None:
            ff.ready_tick = ff.tick
        opener = _waiting_opener(m, ff)
        full = bool(g.opts.free_max_writers) and ff.writers >= g.opts.free_max_writers
        if not ff.done and ff.ready and not full:
            for p in ([opener] if opener else ff.alive):
                a = ff.agents[p]
                if opener:   # 緊急会議：開いた人が理由を話すまで、ほかの人は待つ
                    if not a.busy:
                        a.busy = True
                        ff.opener_tries += 1
                        start.append(p)
                    continue
                cool = a.last_post is not None and ff.tick - a.last_post < ff.cooldown
                if not a.busy and not cool and a.seen < others[p]:
                    a.busy = True
                    start.append(p)
        out, ff.outbox = list(ff.outbox), []
        if ff.done and not getattr(ff, "_announced", False):
            ff._announced = True
            print(f"[会議{m.no}] 議論を終える：{ff.reason}", flush=True)
            free_log(g, dict(meeting=m.no, tick=ff.tick, who="", act="end", reason=ff.reason))
        resp = FreeResponse(messages=[FreeLine(speaker=w, message=t) for w, t in out], done=ff.done, reason=ff.reason,
                            left_sec=max(0.0, (ff.deadline - ff.tick) / TICKS_PER_SEC),
                            thinking=sorted(p for p in ff.alive if ff.agents[p].busy), preparing=not ff.ready)
    for p in start:
        threading.Thread(target=free_worker, args=(g, m, ff, p, st, bool(opener)), daemon=True).start()
    return resp


@app.post("/meeting/result")
def meeting_result(req: ResultRequest) -> dict:
    g = GAMES.get(req.run_id)
    if g is None:
        raise HTTPException(404, f"試合 {req.run_id} は /game/start されていない")
    with g.lock:
        if not g.meetings:
            raise HTTPException(400, "まだ会議がない")
        m = g.meetings[(req.meeting or g.meetings[-1].no) - 1]
        if req.text not in m.results:
            m.results.append(req.text)
    for n in g.players:
        g.sync_meetings(n)
    return {"ok": True}


@app.post("/coach", response_model=CoachResponse)
def coach(req: CoachRequest) -> CoachResponse:
    """数試合ぶんの記録から、tips_dir の req.role の tips を書き直す。書き直しを提出しなければ版は変えない（ok=False）"""
    tips_dir = Path(req.tips_dir).resolve()
    with _COACH_LOCK:
        tips, versions = core.load_tips_file(tips_dir, None)
        cur, ver = tips[req.role], versions[req.role]
        prompt = core.coach_games_prompt(req.role, cur, ver, req.digest, req.n_games)
        work = tips_dir / "coach" / f"{req.role}_v{ver}"   # コーチのエージェントの "/"（読ませるファイルは置かない）
        work.mkdir(parents=True, exist_ok=True)
        spec = req.model or LAST_MODEL
        if not FAKE and (spec is None or not spec.name):
            raise HTTPException(400, "コーチのモデルが決まらない（まだ試合が /game/start していないので、model を渡す）")
        book = core.TurnBook()
        usage = core.UsageCounter()
        model_key = "fake" if FAKE else (spec.name or "unknown")
        tools = [core.make_revise_tips(req.role, book, req.names)]
        team = core.ROLE_JA[req.role]
        t0 = time.time()
        result, error, timer = None, None, core.TurnTimer()
        for attempt in range(1, req.retries + 2):
            book.revised.pop(req.role, None)
            model = (FakeCoachModel(role=req.role, callbacks=[usage.handler(model_key)]) if FAKE else
                     core.make_real_model(spec.provider, spec.name, spec.effort, base_url=spec.base_url,
                                          temperature=spec.temperature, extra_body=spec.extra_body,
                                          callbacks=[usage.handler(model_key)]))
            agent = core.build_agent(model=model, tools=tools, system_prompt=f"あなたは Among Us の{team}のコーチ。",
                                     root=work, middleware=[core.make_end_turn(lambda: req.role in book.revised,
                                                                               f"coach_{req.role}")])
            timer = core.TurnTimer()
            try:
                result = agent.invoke({"messages": [{"role": "user", "content": prompt}]},
                                      config={"recursion_limit": req.max_steps, "callbacks": [timer]})
                break
            except Exception as e:  # noqa: BLE001
                if core.is_recursion(e):
                    error = "手数切れ"
                    break
                if not (core.is_rate_limit(e) or core.is_overloaded(e)) or attempt > req.retries:
                    error = f"{type(e).__name__}: {str(e)[:200]}"
                    break
                wait = core.wait_seconds(e)
                time.sleep(min(wait if wait is not None else 10 * attempt, 120) + 1)
        msgs = result["messages"] if result else []
        rev = book.revised.get(req.role)
        new_ver = None
        if rev:
            info = dict(req.run_info, time=time.strftime("%Y-%m-%d %H:%M"), n_games=req.n_games,
                        model=None if FAKE else spec.name)
            new_ver = core.save_tips(tips_dir, req.role, rev["tips"], rev["changes"], info, based_on=ver)
        elif error is None:
            error = "書き直しを提出しなかった"
        elapsed = time.time() - t0
        rec = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), role=req.role, from_version=ver, to_version=new_ver,
                   run_info=req.run_info, prompt=prompt, steps=[_step(x) for x in msgs], revised=rev, error=error,
                   elapsed_sec=round(elapsed, 2), calls=timer.calls, usage=usage.usage)
        (work / "turn.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if rev:
        print(f"[コーチ] {team}の tips：版 {ver} → 版 {new_ver}（{req.n_games} 試合から、{elapsed:.0f} 秒）", flush=True)
        for i, t in enumerate(rev["tips"], 1):
            print(f"  {i}. {t}", flush=True)
        print(f"  変更の理由：{rev['changes']}", flush=True)
    else:
        print(f"[コーチ] {team}の tips は変えなかった（{error}）", flush=True)
    return CoachResponse(ok=bool(rev), from_version=ver, to_version=new_ver, tips=rev["tips"] if rev else cur,
                         changes=rev["changes"] if rev else "", elapsed_sec=round(elapsed, 2),
                         calls=len(timer.calls), usage=usage.usage, error=None if rev else error)


# ──────────────────────────────────────────────
# 偽物のモデル（API なしで流れを確かめる用）
# ──────────────────────────────────────────────
class FakeBrainModel(BaseChatModel):
    """発言：記録を読み、1人を評価し、（書き込みが禁止されていることも確かめて）発言する。投票：skip に入れる"""
    owner: str = ""
    phase: str = "speak"
    others: list = []
    floor: bool = False   # 挙手制なら、発言に指名をつける
    trust: bool = True    # 信頼度を speak・vote に付ける
    qa: str = ""          # 質疑型の番の種類

    @property
    def _llm_type(self) -> str:
        return "fake-brain"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        last_h = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
        k = sum(1 for m in messages[last_h:] if isinstance(m, AIMessage))  # このターンの何手目か
        target = self.others[0] if self.others else self.owner
        trust = {o: 30 for o in self.others}
        why = {o: "偽物の理由" for o in self.others}
        if self.phase == "vote":
            script = [("vote", dict({"target": "skip", "reason": "偽物の票"},
                                    **({"trust": trust, "reasons": why} if self.trust else {})))]
        elif self.qa:
            args = dict({"text": f"{self.owner} の{self.qa}（偽物のモデルの発言 {len(messages)}）"},
                        **({"trust": trust, "reasons": why} if self.trust else {}))
            if self.qa == "ask":
                args.update(act="question", to=target, topic="目撃")
            if self.qa == "summary":
                args["plan"] = "skip"
            script = [("speak", args)]
        elif self.trust:
            script = [("read_file", {"file_path": "/" + HISTORY_FILE}),
                      ("read_file", {"file_path": "/" + MEETINGS_FILE}),
                      ("write_file", {"file_path": "/" + HISTORY_FILE, "content": "書き換えてみる"}),
                      ("speak", {"text": "信頼度を付け忘れた発言", "trust": {}}),   # エラーになり、出し直す
                      ("speak", dict({"text": f"{self.owner} です。記録を確かめた（偽物のモデルの発言）",
                                      "trust": trust, "reasons": why},
                                     **({"nominate": target} if self.floor and target != self.owner else {})))]
        else:
            script = [("read_file", {"file_path": "/" + HISTORY_FILE}),
                      ("read_file", {"file_path": "/" + MEETINGS_FILE}),
                      ("write_file", {"file_path": "/" + HISTORY_FILE, "content": "書き換えてみる"}),
                      ("update_belief", {"target": target, "suspicion": 0.4, "stance": "neutral", "reason": "偽物"}),
                      ("speak", dict({"text": f"{self.owner} です。記録を確かめた（偽物のモデルの発言）"},
                                     **({"nominate": target} if self.floor and target != self.owner else {})))]
        if k >= len(script):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="おわり"))])
        name, args = script[k]
        msg = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"{self.owner}_{k}", "type": "tool_call"}],
                        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110})
        return ChatResult(generations=[ChatGeneration(message=msg)])


class FakeCoachModel(BaseChatModel):
    """コーチ：拒否される書き直し（名前入り、名前が記録になければ5項目）を出したあと、正しい6項目を出す"""
    role: str = "crewmate"

    @property
    def _llm_type(self) -> str:
        return "fake-coach"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        k = sum(1 for m in messages if isinstance(m, AIMessage))
        last = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
        names = [n for n in ("James", "Steve", "Jason", "Olivia", "Noah", "Michael", "Martin", "Ethan")
                 if last is not None and n in _text_of(last.content)]
        bad = ([f"{names[0]} を疑う（偽物）"] if names else []) + [f"偽物の教訓{i}" for i in range(2, 7)]  # 名前入りか5項目
        good = [f"偽物の教訓{i}（{self.role}）" for i in range(1, 7)]
        script = [("revise_tips", {"tips": bad, "changes": "名前入りか5項目（拒否されるはず）"}),
                  ("revise_tips", {"tips": good, "changes": "偽物の書き直し"})]
        if k >= len(script):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="おわり"))])
        name, args = script[k]
        msg = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"coach_{k}", "type": "tool_call"}],
                        usage_metadata={"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200})
        return ChatResult(generations=[ChatGeneration(message=msg)])


def main() -> None:
    global FAKE
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--fake", action="store_true", help="偽物のモデルを使う（API なし）")
    ap.add_argument("--env-file", default=None,
                    help="API キーなどを読む .env（省略すると、../scripts/.env があればそれを読む）")
    args = ap.parse_args()
    env_file = args.env_file or str(Path(__file__).resolve().parent.parent / "scripts" / ".env")
    if Path(env_file).is_file():
        from dotenv import load_dotenv
        load_dotenv(env_file)
        keys = [k for k in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY") if os.environ.get(k)]
        print(f"{env_file} を読みました（API キー: {', '.join(keys) or 'なし'}）", flush=True)
    elif args.env_file:
        raise SystemExit(f"{args.env_file} がない")
    else:
        print("[注意] .env が見つからない。API キーは環境変数から読む（手元の vLLM ならキーは要らない）", flush=True)
    FAKE = FAKE or args.fake
    print(f"会議サーバーを起動します（http://{args.host}:{args.port}、モデル：{'偽物（--fake）' if FAKE else '試合側から渡されたもの'}）。"
          "読み込みに少し時間がかかることがあります", flush=True)
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
