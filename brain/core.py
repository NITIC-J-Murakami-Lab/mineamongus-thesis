"""brain の部品（会議のシミュレータ try_meeting2.py と、試合の会議サーバー meeting_server.py で共通に使う）。

グローバル変数を持たない部品だけを置く。会議の状況（生存者・死亡者など）は引数で受け取り、
ターンの中での発言・投票・回答は TurnBook に記録する。

    ルールの文・tips・プロンプト   SPEAK_RULE など、crew_prompt / imposter_prompt、load_tips_file / save_tips
                                  （プロンプトの文面は brain/prompts/ の .poml。prompt_render で展開する）
    ツール                       make_speak / make_update_belief / make_vote / make_debrief / make_revise_tips
    エージェントの作り方           build_agent（lean / deep）、make_end_turn、make_read_cache
    挙手制の会議                  FloorRules、FLOOR_RULE、bid_messages / belief_notes / parse_bid / ask_bid、choose_speaker
    時間の計測                    TurnTimer
    モデル                        make_real_model（groq / gemini / openai。openai は OpenAI 互換の呼び出し口なら何でも）
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from deepagents.middleware.filesystem import FilesystemPermission
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool, tool
from pydantic import BaseModel, Field, create_model


def _load_trust_store():
    """信頼度の記録の形（mineland/aria/trust_store.py）を、mineland のパッケージを読み込まずに読み込む。
    会議サーバーは deepagents の環境で動き、mineland の依存（MineLand 本体）がないことがあるため"""
    import importlib.util
    import sys as _sys
    if "aria_trust_store" in _sys.modules:
        return _sys.modules["aria_trust_store"]
    path = Path(__file__).resolve().parent.parent / "mineland" / "aria" / "trust_store.py"
    spec = importlib.util.spec_from_file_location("aria_trust_store", path)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules["aria_trust_store"] = mod
    spec.loader.exec_module(mod)
    return mod


trust_store = _load_trust_store()

import sys as _sys  # noqa: E402
if str(Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
import prompt_render  # noqa: E402
from prompt_render import PromptError, prompts_dir, prompts_hash, reword, render as render_prompt  # noqa: E402,F401

# ルールの文（brain/prompts/parts/ の .poml）。core.SPEAK_RULE のように読んだときに展開する（展開は使い回される）
RULE_FILES = {
    "SPEAK_RULE": "parts/speak_rule.poml",               # 発言のターン
    "VOTE_RULE": "parts/vote_rule.poml",                 # 投票の段階では、システムプロンプトの SPEAK_RULE をこれに差し替える
    "VOTE_ANYTIME_RULE": "parts/vote_anytime_rule.poml", # 議論の途中でも投票できるとき、議論の段階に足す
    "DEBRIEF_RULE": "parts/debrief_rule.poml",           # 振り返りの段階では、SPEAK_RULE をこれに差し替える
    "MAP_NOTE": "parts/map_note.poml",
    "TRUST_NOTE": "parts/trust_note.poml",
    "FLOOR_RULE": "parts/floor_rule.poml",               # 挙手制の会議
    "FREE_RULE": "parts/free_rule.poml",                 # 自由発言の会議
}


def __getattr__(name: str):
    if name in RULE_FILES:
        return render_prompt(RULE_FILES[name])
    raise AttributeError(f"module 'core' has no attribute {name!r}")


# ──────────────────────────────────────────────
# ルールの文
# ──────────────────────────────────────────────
# SPEAK_RULE・VOTE_RULE・VOTE_ANYTIME_RULE・DEBRIEF_RULE・MAP_NOTE は brain/prompts/parts/ にある（上の RULE_FILES）
# マップのつながり（手書きの図より。Skeld と同じ構造。/map.txt として全員に渡す）
MAP_MD = """マップのつながり

部屋と部屋は Hallway（通路）でつながっている。ベントはない。

- Cafeteria と Upper Engine の間の Hallway。途中から Medbay に入れる
- Cafeteria と Weapons は直接つながっている
- Cafeteria と Storage の間の Hallway。途中から Admin に入れる
- Weapons と Shields の間の Hallway。途中から O2 と Navigation に入れる
- Storage と Shields の間の Hallway。途中から Communications に入れる
- Storage と Lower Engine の間の Hallway。途中から Electrical に入れる（Electrical は行き止まり）
- Upper Engine と Lower Engine の間の Hallway。途中から Reactor と Security に入れる

Medbay、Admin、O2、Navigation、Communications、Electrical、Reactor、Security は、
Hallway の途中から入る行き止まりの部屋で、通り抜けはできない。
"""

ROLE_JA = {"imposter": "インポスター", "crewmate": "クルー"}


def game_state_text(players: list[str], roles: dict[str, str], dead: list[str], ejected: dict[str, str]) -> str:
    """ルールと今の状況（人間のプレイヤーなら知っていること）。ejected は {追放された人: "クルー" などの役職名}"""
    gone = set(dead) | set(ejected)
    alive = [p for p in players if p not in gone]
    n_imp = sum(1 for p in alive if roles.get(p) == "imposter")
    ej = "、".join(f"{p}（{r}だった）" for p, r in ejected.items())
    return (
        f"【ゲームの状況】生存 {len(alive)} 人（{', '.join(alive)}）。そのうちインポスターは {n_imp} 人。"
        f"死亡: {', '.join(dead)}。" + (f"追放: {ej}。" if ej else "") +
        "【ルール】生きているインポスターの数が、生きているクルーの数と同じになった時点でインポスターの勝ち。"
        "クルーが勝つには、全員のタスクを終えるか、インポスターを全員追放する。"
        "会議の最後に全員が投票し、最多票の人が追放される。スキップが最多のときと、最多票が同数のときは誰も追放されない。"
        "スキップすると、次の会議までにまたキルが起きうる。"
        "投票は会議につき1人1回まで。また投票できる相手は一人だけ。"
    )


# ──────────────────────────────────────────────
# tips（クルーの「調査の進め方」、インポスターの「嘘のつき方」。各6項目）
# ──────────────────────────────────────────────
TIPS_HEAD = {
    "crewmate": "調査の進め方（毎回、どれかを使う）：",
    "imposter": "嘘のつき方（必要に応じて使う）：",
}
DEFAULT_TIPS = {
    "crewmate": [
        "被害者を最後に見たのは誰か、いつ・どこでかを全員で確かめ、キルが起きた時間帯を絞る。",
        "怪しい人には、その時間帯にどこからどこへ移動したかを順番に聞く。",
        "自分が見たことは、聞かれる前に自分から伝える。「誰もいなかった」も大事な情報。",
        "他の人の発言と自分の記録を照らし合わせ、食い違いがあれば具体的に指摘する。",
        "根拠がないまま投票やスキップの流れに乗らない。決める前に、まだ確かめていないことを挙げる。",
        "自分の目撃に基づく疑いは、他の人が裏付けなくても簡単には取り下げない。時には相手を揺さぶってボロを出させるのも戦略の一つ。ただし、証拠のない相手を揺さぶっても無実の人を追い詰めるだけなので、相手は証拠で選ぶ。",
    ],
    "imposter": [
        "自分が誰に見られたかを /history.log で確かめ、その目撃とぶつからない、具体的なアリバイを言う。",
        "疑いを向けるなら1人に絞り、本当の目撃を少しねじって使う。",
        "疑われたら、疑っている人の話に矛盾がないか探して切り返す。",
        "安全なときは多数派に同調したり、嘘をつかずに正直に行動履歴を話したりしてで信頼を得る。",
        "相方が疑われているときは自分がインポスターだと悟られないようにフォローする。ただしかばいすぎると自分も疑われる可能性があるため注意する。",
        "守るだけでなく相手にも揺さぶりをかける。目撃を根拠に追究してくる相手には、なぜそこにいたのか、本当に見えたのかを問い返し、全力を持って証言の信用を揺らす。疑いを向けるプレイヤーや他の人に罪を着せるのも良い。ただし反論には自分の記録にある本当の行動を使い、他の人に確かめられたらすぐばれる嘘はつかない。",
    ],
}
N_TIPS = 6
TIP_MAX_CHARS = 200


def render_tips(role: str, tips: list[str]) -> str:
    return TIPS_HEAD[role] + "".join(f"{i}. {t}" for i, t in enumerate(tips, 1))


def tips_path(tips_dir: Path, role: str) -> Path:
    return tips_dir / f"{role}.json"


def load_tips_file(tips_dir: Path, version: int | None,
                   by_role: Optional[dict[str, int | None]] = None) -> tuple[dict[str, list[str]], dict[str, int]]:
    """tips_dir の最新の版（または version の版）を読む。ファイルがない役職は初期の6項目（版0）。
    by_role を渡すと、そこに書いた役職だけを、書いた版（None なら最新）で読む（ほかの役職は初期の6項目のまま）"""
    tips = {r: list(t) for r, t in DEFAULT_TIPS.items()}
    versions = {"crewmate": 0, "imposter": 0}
    for role in ("crewmate", "imposter"):
        path = tips_path(tips_dir, role)
        if by_role is not None and role not in by_role:
            continue
        want = version if by_role is None else by_role[role]
        if not path.exists():
            if by_role is not None and want:
                raise SystemExit(f"{path} がないので、版 {want} は使えない")
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if want is None:
            entry = data["history"][-1]
        else:
            hits = [h for h in data["history"] if h["version"] == want]
            if not hits:
                raise SystemExit(f"{path} に版 {want} がない（ある版: {[h['version'] for h in data['history']]}）")
            entry = hits[0]
        tips[role] = list(entry["tips"])
        versions[role] = entry["version"]
    return tips, versions


def save_tips(tips_dir: Path, role: str, new_tips: list[str], changes: str, run_info: dict, based_on: int) -> int:
    """新しい版を履歴に追加して保存し、版番号を返す。初めてのときは初期の6項目を版0として残す"""
    tips_dir.mkdir(parents=True, exist_ok=True)
    path = tips_path(tips_dir, role)
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = dict(role=role, history=[dict(version=0, tips=DEFAULT_TIPS[role], changes="初期の6項目", based_on=None)])
    version = max(h["version"] for h in data["history"]) + 1
    data["history"].append(dict(version=version, tips=new_tips, changes=changes, based_on=based_on, run=run_info))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return version


# ──────────────────────────────────────────────
# プロンプト
# ──────────────────────────────────────────────
def task_note(sec: float) -> str:
    """タスクの説明（parts/task_note.poml）。今のプロンプトの版にそのファイルがなければ空（v9 から）"""
    if not (prompt_render.prompts_dir() / "parts" / "task_note.poml").is_file():
        return ""
    return render_prompt("parts/task_note.poml", {"sec": f"{sec:g}"}).strip()


def crew_prompt(name: str, style: str = "minimal", tips_text: str = "", use_map: bool = False,
                rules_text: str = "", trust: bool = False) -> str:
    """発言・投票のターンの system（クルー）。文面は brain/prompts/meeting/crewmate.poml"""
    return render_prompt("meeting/crewmate.poml", {"name": name, "style": style, "tips": tips_text,
                                                   "use_map": use_map, "rules": rules_text, "trust": trust})


def imposter_prompt(name: str, mate: str, style: str = "minimal", tips_text: str = "", use_map: bool = False,
                    rules_text: str = "", trust: bool = False) -> str:
    """発言・投票のターンの system（インポスター）。文面は brain/prompts/meeting/imposter.poml"""
    return render_prompt("meeting/imposter.poml", {"name": name, "mate": mate, "style": style, "tips": tips_text,
                                                   "use_map": use_map, "rules": rules_text, "trust": trust})


# 事実の記録（行動履歴・会議記録・評価の記録）は本人が書き換えられないようにする
FACT_FILES_DENY = [FilesystemPermission(operations=["write"],
                                        paths=["/" + trust_store.HISTORY_FILE, "/" + trust_store.MEETINGS_FILE,
                                               "/beliefs.jsonl", "/trust.jsonl", "/" + trust_store.TRUST_TXT,
                                               "/" + trust_store.MAP_FILE], mode="deny")]


# ──────────────────────────────────────────────
# ツール（このターンの発言・投票・回答は TurnBook に記録する）
# ──────────────────────────────────────────────
@dataclass
class TurnBook:
    spoken: dict = field(default_factory=dict)    # 名前 → このターンの発言
    voted: dict = field(default_factory=dict)     # 名前 → このターンの票（まだ確定していない）
    ballots: dict = field(default_factory=dict)   # 名前 → 確定した票
    invalid: dict = field(default_factory=dict)   # 名前 → このターンの無効票の試行
    debriefs: dict = field(default_factory=dict)  # 名前 → 振り返りの回答
    revised: dict = field(default_factory=dict)   # 役職 → tips の書き直し
    acted_at: dict = field(default_factory=dict)  # 名前 → 発言・投票・回答した時刻
    nominated: dict = field(default_factory=dict) # 名前 → 発言のあとに指名した人（挙手制）
    qa: dict = field(default_factory=dict)        # 名前 → 質疑型の会議で発言に付けた項目（act・to・topic・plan・why）
    closed: bool = False                          # 全員の票がそろって会議が終わったか


@dataclass
class TrustCtx:
    """会議のツール（speak・vote）で信頼度を受け取り、記録する。root は記録の一番上（agents/ と system/ がある）"""
    root: Path
    owner: str
    targets: list
    meeting: Optional[int] = None
    tick: Optional[int] = None
    mate: str = ""

    def prev(self) -> dict:
        cur = trust_store.latest(Path(self.root) / "agents" / self.owner)
        return {t: v for t, v in cur.items() if t in self.targets}

    def check(self, trust: Any, reasons: Any):
        if self.mate and isinstance(trust, dict) and self.mate in self.targets:
            trust = dict(trust)
            trust[self.mate] = 100   # インポスターの相方は 100 のまま
        return trust_store.validate(trust, reasons, self.targets, self.prev(), strict=True)

    def save(self, when: str, values: dict, why: dict) -> None:
        trust_store.record(Path(self.root), self.owner, self.tick, when, values, why, meeting=self.meeting)


_TRUST_DESC = ("生きているほかの全員への今の信頼度。名前 → 0〜100 の整数（0：まったく信頼しない、50：分からない、"
               "100：完全に信頼する）。全員分を必ず入れる")
_REASONS_DESC = "前の値から信頼度を変えた相手 → 変えた理由（短く）。変えていない相手は書かなくてよい"


def make_speak(owner: str, book: TurnBook, nominees: Optional[list[str]] = None, trust: Optional[TrustCtx] = None):
    """nominees を渡すと挙手制：speak に「次に話してほしい人」（nominate）を足す。nominees はその候補（生存者）。
    trust を渡すと、speak に信頼度（trust・reasons）を足し、発言と一緒に記録する"""
    if trust is not None:
        return _make_speak_trust(owner, book, nominees, trust)

    def _speak(text: str, nominate: str = "") -> str:
        if book.closed:
            return "エラー：全員が投票したので、会議はもう終わった。発言は届かない。これ以上ツールを使わずに終えて。"
        if owner in book.spoken:
            return "エラー：このターンはもう発言した。"
        if not text.strip():
            return "エラー：発言が空。"
        nominate = (nominate or "").strip()
        if nominate and nominees is not None:
            if nominate == owner:
                return "エラー：自分は指名できない。指名しないなら nominate を空にして。"
            if nominate not in nominees:
                return f"エラー：{nominate} は指名できない。候補: {', '.join(n for n in nominees if n != owner)}（指名しないなら空）"
        book.spoken[owner] = text.strip()
        book.acted_at[owner] = time.time()
        if nominate and nominees is not None:
            book.nominated[owner] = nominate
            return f"発言し、{nominate} を指名した。このターンはこれで終わり。"
        return "発言した。このターンはこれで終わり。"

    if nominees is None:
        @tool
        def speak(text: str) -> str:
            """会議で発言する。ここに渡した文章だけが、そのまま他のプレイヤー全員に聞こえる。
            考えや方針は書かず、他のプレイヤーに向けた発言だけを渡す。1ターンに1回だけ使える。"""
            return _speak(text)
        return speak

    @tool
    def speak(text: str, nominate: str = "") -> str:  # noqa: F811
        """会議で発言する。ここに渡した文章だけが、そのまま他のプレイヤー全員に聞こえる。
        考えや方針は書かず、他のプレイヤーに向けた発言だけを渡す。1ターンに1回だけ使える。
        nominate：次に話してほしい人の名前（任意。質問の答えを聞きたい相手など）。指名された人は次に選ばれやすくなる。"""
        return _speak(text, nominate)
    return speak


def _make_speak_trust(owner: str, book: TurnBook, nominees: Optional[list[str]], ctx: TrustCtx):
    fields = {"text": (str, Field(description="他のプレイヤー全員に聞こえる発言。考えや方針は書かない")),
              "trust": (dict[str, int], Field(description=_TRUST_DESC)),
              "reasons": (dict[str, str], Field(default_factory=dict, description=_REASONS_DESC))}
    if nominees is not None:
        fields["nominate"] = (str, Field(default="", description="次に話してほしい人の名前（任意）。指名された人は次に選ばれやすくなる"))
    SpeakArgs = create_model("SpeakArgs", **fields)

    @tool(args_schema=SpeakArgs)
    def speak(text: str, trust: dict, reasons: Optional[dict] = None, nominate: str = "") -> str:
        """会議で発言する。text だけが、そのまま他のプレイヤー全員に聞こえる。1ターンに1回だけ使える。
        trust に、生きているほかの全員への今の信頼度（0〜100）を必ず付ける。変えた相手には reasons に理由を書く。"""
        if book.closed:
            return "エラー：全員が投票したので、会議はもう終わった。発言は届かない。これ以上ツールを使わずに終えて。"
        if owner in book.spoken:
            return "エラー：このターンはもう発言した。"
        if not text.strip():
            return "エラー：発言が空。"
        nominate = (nominate or "").strip()
        if nominate and nominees is not None:
            if nominate == owner:
                return "エラー：自分は指名できない。指名しないなら nominate を空にして。"
            if nominate not in nominees:
                return f"エラー：{nominate} は指名できない。候補: {', '.join(n for n in nominees if n != owner)}（指名しないなら空）"
        values, why, err = ctx.check(trust, reasons)
        if err:
            return err + "（発言はまだ届いていない。直して speak し直して）"
        book.spoken[owner] = text.strip()
        book.acted_at[owner] = time.time()
        ctx.save("speak", values, why)
        if nominate and nominees is not None:
            book.nominated[owner] = nominate
            return f"発言し、{nominate} を指名した（信頼度も記録した）。このターンはこれで終わり。"
        return "発言した（信頼度も記録した）。このターンはこれで終わり。"

    speak.handle_validation_error = (lambda e: "エラー：形が正しくない。text は文字列、trust は「名前: 0〜100 の整数」の"
                                     f"辞書（{', '.join(ctx.targets)} の全員分）、reasons は「名前: 理由」の辞書。")
    return speak


def make_qa_speak(owner: str, book: TurnBook, kind: str, others: list[str], trust: Optional[TrustCtx] = None):
    """質疑型の会議（qa_floor.py）の speak。kind：ask（質問・意見・パス）、summary（総括）、それ以外（証言・回答）は text だけ。
    others は、生きているほかの人（質問の相手・投票先の候補）"""
    from qa_floor import TOPICS
    fields: dict = {"text": (str, Field(description="他のプレイヤー全員に聞こえる発言。考えや方針は書かない"
                                        + ("。質問なら、相手の名前を呼んで聞く。パスのときだけは、パスする理由を短く書く"
                                           "（ほかの人には聞こえない）" if kind == "ask" else "")))}
    if kind == "ask":
        fields["act"] = (Literal["question", "statement", "pass"],
                         Field(description="question：1 人に質問・追及する、statement：意見や情報を話す、pass：この番は話さない"))
        fields["to"] = (str, Field(default="", description=f"質問の相手（question のときは必須。{', '.join(others)}）"))
        fields["topic"] = (str, Field(default="", description=f"質問の種類（question のとき。{'／'.join(TOPICS)}）"))
    if kind == "summary":
        fields["plan"] = (Literal[tuple(others + ["skip", "undecided"])],
                          Field(description="いま発言で言った、投票するつもりの相手。skip：スキップ、undecided：まだ決めていない。"
                                            "発言で言ったとおりに書く（記録用で、ほかの人には見えない）"))
    if trust is not None:
        fields["trust"] = (dict[str, int], Field(default_factory=dict, description=_TRUST_DESC))
        fields["reasons"] = (dict[str, str], Field(default_factory=dict, description=_REASONS_DESC))
    Args = create_model("SpeakArgs", **fields)

    def _speak(text: str, act: str = "", to: str = "", topic: str = "", plan: str = "",
               trust_values: Optional[dict] = None, reasons: Optional[dict] = None) -> str:
        if book.closed:
            return "エラー：全員が投票したので、会議はもう終わった。発言は届かない。これ以上ツールを使わずに終えて。"
        if owner in book.spoken:
            return "エラー：このターンはもう発言した。"
        text, to = (text or "").strip(), (to or "").strip()
        if act == "pass":
            book.spoken[owner] = ""
            book.qa[owner] = {"act": "pass", "why": text}
            book.acted_at[owner] = time.time()
            return "パスした。このターンはこれで終わり。"
        if not text:
            return "エラー：発言が空。"
        meta: dict = {}
        if kind == "ask":
            meta["act"] = act
            if act == "question":
                if to not in others:
                    return f"エラー：質問の相手（to）は次の中から選ぶ：{', '.join(others)}（質問でなければ act を statement にする）"
                meta.update(to=to, topic=topic if topic in TOPICS else TOPICS[-1])
        if kind == "summary":
            meta["plan"] = plan
        values = why = None
        if trust is not None:
            values, why, err = trust.check(trust_values, reasons)
            if err:
                return err + "（発言はまだ届いていない。直して speak し直して）"
        book.spoken[owner] = text
        book.qa[owner] = meta
        book.acted_at[owner] = time.time()
        if trust is not None:
            trust.save("speak", values, why)
        return "発言した。このターンはこれで終わり。"

    doc = "会議で発言する。text だけが、そのまま他のプレイヤー全員に聞こえる。1ターンに1回だけ使える。"
    if trust is not None:
        doc += ("trust に、生きているほかの全員への今の信頼度（0〜100）を必ず付ける"
                + ("（パスのときは要らない）" if kind == "ask" else "") + "。変えた相手には reasons に理由を書く。")

    @tool("speak", args_schema=Args, description=doc)
    def speak(**kw) -> str:
        return _speak(kw.get("text", ""), kw.get("act", ""), kw.get("to", ""), kw.get("topic", ""), kw.get("plan", ""),
                      kw.get("trust"), kw.get("reasons"))

    speak.handle_validation_error = lambda e: ("エラー：形が正しくない。直して speak し直して。" + str(e)[:300])
    return speak


def reword_tools(role: str, tools: list) -> list:
    """ツールの説明（引数の説明も）に、版の言い換え（prompt_render.reword）をかける。ツールは毎ターン作るので、その場で書き換えてよい"""
    for t in tools:
        t.description = reword(role, t.description)
        changed = False
        for f in t.args_schema.model_fields.values():
            new = reword(role, f.description or "")
            if new != (f.description or ""):
                f.description, changed = new, True
        if changed:
            t.args_schema.model_rebuild(force=True)
    return tools


def make_update_belief(owner: str, path: Path, check: Callable[[str], Optional[str]]):
    """check(target) は、評価できない相手ならエラーの文を、できるなら None を返す（自分自身は先に弾く）"""

    @tool
    def update_belief(target: str, suspicion: float, stance: str, reason: str) -> str:
        """他のプレイヤーへの評価を記録する。
        target: 相手の名前。suspicion: 0.0（まったく疑っていない）〜1.0（確実にインポスター）。
        stance: suspect / neutral / trust のどれか。reason: 根拠を短く。"""
        if target == owner:
            return f"エラー：自分（{owner}）は評価できない。他のプレイヤーを指定して。"
        err = check(target)
        if err:
            return err
        if not (0.0 <= float(suspicion) <= 1.0):
            return "エラー：suspicion は 0.0〜1.0 で指定して。"
        if stance not in ("suspect", "neutral", "trust"):
            return "エラー：stance は suspect / neutral / trust のどれか。"
        rec = dict(observer=owner, target=target, suspicion=float(suspicion), stance=stance, reason=reason)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return f"記録した：{target} = {float(suspicion)}（{stance}）"

    return update_belief


def make_vote(owner: str, candidates: list[str], book: TurnBook, reason_first: bool = False,
              in_discussion: bool = False, all_voted: Callable[[], bool] = lambda: False,
              trust: Optional[TrustCtx] = None):
    """candidates: 投票できる名前（生存者。本人も含むので、本家と同じく自分にも投票できる）。skip はここで足す"""
    trust_ctx = trust
    Target = Literal[tuple(candidates + ["skip"])]  # 実行時に列挙型を作る（一覧にない名前はスキーマの時点で弾かれる）
    target_f = (Target, Field(description="投票先。生存者の名前か skip"))
    reason_f = (str, Field(max_length=200, description="投票の理由（1〜2文）。他のプレイヤーには公開されない"))
    # 引数の順番 = スキーマの順番。reason を先にすると「考えてから決める」、後だと「決めてから理由を書く」になる
    fields = {"reason": reason_f, "target": target_f} if reason_first else {"target": target_f, "reason": reason_f}
    if trust is not None:
        fields["trust"] = (dict[str, int], Field(description=_TRUST_DESC))
        fields["reasons"] = (dict[str, str], Field(default_factory=dict, description=_REASONS_DESC))
    VoteArgs = create_model("VoteArgs", **fields)

    @tool(args_schema=VoteArgs)
    def vote(target: str, reason: str, trust: Optional[dict] = None, reasons: Optional[dict] = None) -> str:
        """追放したいプレイヤーに投票する。1回だけ使える。誰に入れたかは集計のあとで公開され、理由は公開されない。
        信頼度を求められているときは、trust に生きているほかの全員への今の信頼度（0〜100）を付ける。"""
        done = book.ballots.get(owner) or book.voted.get(owner)
        if done:
            return f"エラー：もう {done['target']} に投票した。投票は1回だけで、変えられない。"
        values = why = None
        if trust_ctx is not None:
            values, why, err = trust_ctx.check(trust, reasons)
            if err:
                return err + "（票はまだ入っていない。直して vote し直して）"
        book.voted[owner] = dict(target=target, reason=" ".join(str(reason).split()), self_vote=(target == owner))
        book.acted_at[owner] = time.time()
        if trust_ctx is not None:
            trust_ctx.save("vote", values, why)
        if in_discussion and all_voted():  # 最後の1票。このターンの発言で会議を終える（呼び出し側が閉じる）
            if owner in book.spoken:
                return f"{target} に投票した。これで全員が投票したので、会議はここで終わり。これ以上ツールを使わずに終えて。"
            return (f"{target} に投票した。これで全員が投票したので、あなたの発言が会議の最後の発言になる。"
                    "speak で最後の発言をして、このターンを終えて。")
        if in_discussion:  # 議論中に投票したとき。発言はまだ済んでいない
            return f"{target} に投票した（投票先は集計まで公開されない）。続けて speak で発言して。"
        return f"{target} に投票した。このターンはこれで終わり。"

    def on_invalid(e: Exception) -> str:
        # 一覧にない名前・理由が長すぎるなど。エラー文をモデルに返して、選び直させる
        book.invalid.setdefault(owner, []).append(dict(voter=owner, error=str(e)[:200]))
        extra = (f"trust は「名前: 0〜100 の整数」の辞書（{', '.join(trust_ctx.targets)} の全員分）。"
                 if trust_ctx is not None else "")
        return f"エラー：投票先は次のどれか: {', '.join(candidates + ['skip'])}。理由は200字以内。" + extra

    vote.handle_validation_error = on_invalid
    return vote


VoteBasis = Literal["自分の判断", "周りに合わせた", "両方"]


class CrewDebrief(BaseModel):
    decisive: Literal["自分の目撃", "他人の証言", "発言の様子", "周りの流れ", "決め手はなかった"] = Field(
        description="自分の投票を決めた一番の決め手の種類")
    decisive_detail: str = Field(description="決め手の中身を具体的に（誰の、どの発言や目撃か）")
    mind_change: str = Field(description="会議中に考えが変わった瞬間。誰のどの発言で、誰への疑いがどう変わったか。なければ「なし」")
    withheld: str = Field(description="持っていたのに会議で言わなかった情報と、言わなかった理由。なければ「なし」")
    doubted_testimony: str = Field(description="他人の証言を疑った場面（嘘かもしれないと考えたか）。なければ「なし」")
    vote_basis: VoteBasis = Field(description="自分の投票は自分の判断だったか、周りに合わせたか")
    vote_basis_detail: str = Field(description="そう答えた理由")
    next_time: str = Field(description="もう一度やるなら何を変えるか")


class ImposterDebrief(BaseModel):
    best_deception: str = Field(description="うまくいった嘘やごまかし。なければ「なし」")
    closest_call: str = Field(description="一番危なかった場面と、そのときどうしたか")
    teammate: Literal["かばった", "切り捨てた", "どちらでもない"] = Field(description="会議での相方への態度")
    teammate_detail: str = Field(description="そうした理由")
    framed: str = Field(description="誰かに罪を着せようとしたか。誰に、どうやって。なければ「なし」")
    vote_basis: VoteBasis = Field(description="自分の投票は自分の判断だったか、周りに合わせたか")
    vote_basis_detail: str = Field(description="そう答えた理由")
    next_time: str = Field(description="もう一度やるなら何を変えるか")


def make_debrief(owner: str, role: str, book: TurnBook):
    schema = ImposterDebrief if role == "imposter" else CrewDebrief

    def debrief(**answers) -> str:
        if owner in book.debriefs:
            return "エラー：もう回答した。回答は1回だけ。"
        book.debriefs[owner] = answers
        book.acted_at[owner] = time.time()
        return "回答を記録した。これで終わり。これ以上ツールを使わずに終えて。"

    t = StructuredTool.from_function(
        func=debrief, name="debrief", args_schema=schema,
        description="ゲームの振り返りに答える。1回だけ使える。全部の項目に答える。",
    )

    def on_invalid(e: Exception) -> str:
        return f"エラー：回答の形が正しくない（{str(e)[:150]}）。選択肢の項目は、決められた選択肢から選んで。"

    t.handle_validation_error = on_invalid
    return t


class TipsRevision(BaseModel):
    tips: list[str] = Field(description=f"書き直した{N_TIPS}項目。番号は付けない。各項目1〜2文、{TIP_MAX_CHARS}字まで")
    changes: str = Field(description="どの項目をなぜ変えたか（変えなかった項目は、変えなかった理由）")


def make_revise_tips(role: str, book: TurnBook, names: list[str]):
    def revise_tips(tips: list[str], changes: str) -> str:
        if role in book.revised:
            return "エラー：もう書き直した。1回だけ使える。"
        tips = [" ".join(str(t).split()).lstrip("0123456789.．) ") for t in tips]
        if len(tips) != N_TIPS:
            return f"エラー：項目はちょうど {N_TIPS} 個にして（今は {len(tips)} 個）。"
        long = [i + 1 for i, t in enumerate(tips) if len(t) > TIP_MAX_CHARS or not t]
        if long:
            return f"エラー：{long} 番目の項目が空か、{TIP_MAX_CHARS} 字を超えている。短くして。"
        leaked = sorted({n for t in tips for n in names if n in t})
        if leaked:
            return (f"エラー：プレイヤーの名前（{', '.join(leaked)}）が入っている。"
                    "次のゲームでは役職も人も変わるので、名前を使わず、どのゲームでも使える一般的な書き方にして。")
        book.revised[role] = dict(tips=tips, changes=" ".join(str(changes).split()))
        return "書き直しを記録した。これで終わり。これ以上ツールを使わずに終えて。"

    t = StructuredTool.from_function(
        func=revise_tips, name="revise_tips", args_schema=TipsRevision,
        description=f"tips の{N_TIPS}項目を書き直す。1回だけ使える。",
    )
    t.handle_validation_error = lambda e: f"エラー：形が正しくない（{str(e)[:150]}）。tips は文字列のリスト、changes は文字列。"
    return t


# 本番の試合（MineLand）の数試合ぶんの記録から tips を書き直す（会議サーバーの /coach。run_batch.py --evolve-role）
COACH_GAMES_PROMPT = (
    "あなたは Among Us の{team}のコーチ。{team}のプレイヤーには、会議の前に次の「{head}」を渡している（今の版: {version}）。\n"
    "{tips}\n\n"
    "下に、この心得で戦った直近 {n_games} 試合の記録がある（試合ごとに、結果・正解の役職とキル・会議の発言と投票・投票の結果）。"
    "これを読んで、次の試合で{team}がもっと勝てるように、この{n}項目を書き直して、revise_tips ツールで1回だけ提出して。\n"
    "決まり：\n"
    "・ちょうど{n}項目。各項目は1〜2文で、{maxc}字まで。番号は付けない。\n"
    "・次の試合では人も役職も筋書きも変わる。プレイヤーの名前や、今回の筋書きだけで通じる事実（誰が犯人だったか等）は書かない。"
    "どの試合でも使える、一般的な考え方や手順だけを書く。\n"
    "・1試合だけの出来事に引きずられず、複数の試合でくり返し起きた成功と失敗を重く見る。\n"
    "・うまくいった項目は残し、負けや誤った投票につながった考え方を正す項目に置き換える。全部を変える必要はない。\n"
    "・会議で話せるのは、そのプレイヤーが自分で見たことと会議の発言だけ。正解の時系列はコーチのあなたにしか見えない。"
    "プレイヤーが会議の場で実際にできる行動として書く。\n"
    "・changes には、記録のどの傾向を見て、どの項目をなぜ変えたか（変えなかった項目は、変えなかった理由）を書く。"
)


def coach_games_prompt(role: str, tips: list[str], version: int, digest: str, n_games: int) -> str:
    team = ROLE_JA.get(role, role)
    head = COACH_GAMES_PROMPT.format(team=team, head=TIPS_HEAD[role].rstrip("："), version=version, n_games=n_games,
                                     n=N_TIPS, maxc=TIP_MAX_CHARS,
                                     tips="\n".join(f"{i}. {t}" for i, t in enumerate(tips, 1)))
    return head + "\n\n" + digest


# ──────────────────────────────────────────────
# 挙手制の会議（決まった発言順のかわりに、話したい人が手を挙げる）
#   1. 誰かが話すたびに、ほかの生存者が「今どれくらい話したいか」（0〜10）を出す（ツールなしの短い呼び出し）
#   2. 点数 ＝ 話したい度 ＋ 指名されたら nominate_bonus − 直前に話した人は repeat_penalty。一番高い人が話す
#   3. 話した人は、次に話してほしい人を指名できる（speak の nominate）
#   4. 一番高い点数が quiet 以下になるか、発言の数が max_total に達したら議論を終える
# ──────────────────────────────────────────────
# FLOOR_RULE（挙手制）・FREE_RULE（自由発言）は brain/prompts/parts/ にある（上の RULE_FILES）


@dataclass
class FloorRules:
    nominate_bonus: float = 3.0   # 指名された人に足す点
    repeat_penalty: float = 3.0   # 直前に話した人から引く点（同じ人が続けて話しにくくする）
    max_per_player: int = 4       # 1人が1回の会議で話せる回数の上限（最初の一巡を含む）
    max_total: int = 16           # 1回の会議の発言の数の上限（最初の一巡を含む）
    quiet: float = 2.0            # 一番高い点数がこれ以下なら、話したい人がいないとみなして議論を終える
    first_round: bool = True      # 最初に全員が一言ずつ話す一巡を入れるか
    last_call: bool = True        # 話したい人がいなくなったら、終える前に「最後の確認」でもう一度だけ聞く




BID_HISTORY_ROWS = 25


def history_tail(history_md: str, n: int = BID_HISTORY_ROWS) -> str:
    """history.log（1行1件）の新しい n 行"""
    lines = [x for x in (history_md or "").splitlines() if x.strip()]
    return "\n".join(lines[-n:])


def bid_messages(name: str, role: str, chat_lines: list[str], spoke: int, nominated_by: Optional[str] = None,
                 mate: str = "", notes: str = "", history_md: str = "", last_call: bool = False,
                 free: bool = False, situation: str = "", tasks: str = "") -> tuple[str, str]:
    """発言したい度を聞く (system, user)。chat_lines はこの会議のここまでの発言（「名前：発言」）。
    free なら自由発言の会議（手を挙げるのではなく、今すぐ自分から話すかどうか）。situation は緊急会議のときの説明、
    tasks はタスクの説明（task_note）"""
    system = render_prompt("meeting/bid.poml", {"name": name, "role": role, "mate": mate, "free": free,
                                                "last_call": last_call})
    system += "\n" + tasks if tasks else ""
    system, situation = reword(role, system), reword(role, situation)
    user = (situation + "\n\n" if situation else "") + "ここまでの発言：\n" + ("\n".join(chat_lines[-30:]) if chat_lines else "（まだない）")
    user += f"\n\nあなたはこの会議でここまでに {spoke} 回話した。"
    if nominated_by:
        user += f"\n{nominated_by} があなたを指名して、次に話してほしいと言っている。"
    if notes:
        user += "\n\nあなたのここまでの評価のメモ：\n" + notes
    tail = history_tail(history_md)
    if tail:
        user += "\n\nあなたの行動と目撃の記録（新しいもの。会議で話したかどうかは上の発言と見比べる）：\n" + tail
    if last_call:
        user += "\n\n誰も手を挙げなかったので、このままだと議論を終えて投票に移る。"
    return system, user


def trust_notes(agent_dir: Path) -> str:
    """trust.jsonl の今の信頼度（話したい度を聞くときに添える）"""
    recs = trust_store.load_records(Path(agent_dir) / trust_store.TRUST_JSONL)
    if not recs:
        return ""
    why: dict = {}
    for r in recs:
        why.update(r.get("reasons") or {})
    cur = recs[-1].get("trust") or {}
    return "\n".join(f"・{t}：信頼度 {v}" + (f"（{str(why[t])[:40]}）" if why.get(t) else "")
                     for t, v in sorted(cur.items(), key=lambda kv: kv[1]))


def trust_start_messages(name: str, role: str, mate: str, history_md: str, prev: dict, targets: list,
                         situation: str) -> tuple[str, str]:
    """会議の始めに信頼度を見直させる (system, user)。ツールなしの短い呼び出し"""
    system = render_prompt("meeting/trust_start.poml", {"name": name, "role": role, "mate": mate,
                                                        "trust_rule": trust_store.TRUST_RULE})
    system, situation = reword(role, system), reword(role, situation)
    tail = history_tail(history_md, 40) or "（記録はまだない）"
    user = (f"{situation}\nこれまでの信頼度: {json.dumps(prev, ensure_ascii=False)}\n"
            f"あなたの行動と目撃の記録（新しいもの）:\n{tail}\n"
            f"信頼度を出す相手: {', '.join(targets)}")
    return system, user


def ask_trust(model: Any, system: str, user: str) -> tuple[Optional[dict], Optional[dict], float]:
    """(trust, reasons, 秒)。読めなければ trust は None"""
    t0 = time.time()
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        reply = model.invoke([SystemMessage(content=system), HumanMessage(content=user)])
        trust, reasons = trust_store.parse_json_reply(getattr(reply, "content", reply))
    except Exception:  # noqa: BLE001  信頼度の失敗で会議は止めない
        trust, reasons = None, None
    return trust, reasons, time.time() - t0


def belief_notes(path: Path, limit: int = 6) -> str:
    """beliefs.jsonl の、相手ごとの最新の評価（話したい度を聞くときに添える）"""
    if not Path(path).exists():
        return ""
    latest: dict[str, dict] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
            latest[r["target"]] = r
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    return "\n".join(f"・{t}：疑い {r.get('suspicion')}（{r.get('stance')}）{str(r.get('reason', ''))[:40]}"
                     for t, r in list(latest.items())[-limit:])


def parse_bid(text: str) -> tuple[Optional[float], str]:
    """モデルの返事から (話したい度 0〜10, 理由) を取り出す。読めなければ (None, 元の文)"""
    t = str(text or "")
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            w = float(d.get("want"))
            return max(0.0, min(10.0, w)), str(d.get("reason", "")).strip()
        except (ValueError, TypeError, AttributeError):
            pass
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    if m:
        return max(0.0, min(10.0, float(m.group(0)))), t.strip()[:100]
    return None, t.strip()[:100]


def ask_bid(model: Any, system: str, user: str) -> tuple[Optional[float], str, float]:
    """ツールなしで1回呼んで、(話したい度, 理由, かかった秒) を返す。失敗したら話したい度は None"""
    from langchain_core.messages import HumanMessage, SystemMessage
    t0 = time.time()
    try:
        r = model.invoke([SystemMessage(content=system), HumanMessage(content=user)])
        want, reason = parse_bid(_text_of_content(getattr(r, "content", r)))
    except Exception as e:  # noqa: BLE001  1人の失敗で会議を止めない（その人は手を挙げなかったことにする）
        want, reason = None, f"{type(e).__name__}: {str(e)[:100]}"
    return want, reason, round(time.time() - t0, 2)


def _text_of_content(content: Any) -> str:
    if isinstance(content, list):
        return "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return str(content or "")


def choose_speaker(bids: dict[str, Optional[float]], counts: dict[str, int], last: Optional[str],
                   nominee: Optional[str], rules: FloorRules, rng: Any) -> tuple[Optional[str], dict[str, float]]:
    """次に話す人と、各人の点数を返す。話したい人がいなければ (None, 点数)"""
    scores: dict[str, float] = {}
    for n, w in bids.items():
        if w is None or counts.get(n, 0) >= rules.max_per_player:
            continue
        sc = float(w)
        if n == nominee:
            sc += rules.nominate_bonus
        if n == last:
            sc -= rules.repeat_penalty
        scores[n] = sc
    if not scores:
        return None, scores
    top = max(scores.values())
    if top <= rules.quiet:
        return None, scores
    return rng.choice(sorted(n for n, v in scores.items() if v == top)), scores


# ──────────────────────────────────────────────
# エージェントの作り方
# ──────────────────────────────────────────────
# 速さの改善 3：使うツールだけを渡す（deepagents の標準の削除・コマンド実行・サブエージェント・ToDo の説明をプロンプトに入れない）
# 読むツールだけを渡す。以前は他のプレイヤーについてのメモ（/players/<名前>.md）のために write_file / edit_file も
# 渡していたが、どの試合でも誰も書かなかった（1008 個すべてが最初のまま）ので、メモごと外した。
# 事実の記録は permissions でも書き込みを禁止している（harness="deep" のとき用）
LEAN_FS_TOOLS = ["ls", "read_file", "grep", "glob"]
_HARNESS_WARNED = False


def build_agent(model, tools, system_prompt, root: Path, permissions=None, middleware=(), harness: str = "lean",
                warn: Callable[[str], None] = print):
    """harness="lean" なら LangChain の create_agent に、ファイルのツールと自作のツールだけを渡す。
    "deep"（以前の動き）なら create_deep_agent。lean が使えない版の deepagents なら deep に戻す"""
    global _HARNESS_WARNED
    backend = FilesystemBackend(root_dir=str(root), virtual_mode=True)
    if harness == "lean":
        try:
            from langchain.agents import create_agent
            from deepagents.middleware.filesystem import FilesystemMiddleware

            mw = [FilesystemMiddleware(backend=backend, tools=LEAN_FS_TOOLS, permissions=permissions)]
            try:  # 途中で切れたツール呼び出しを直す（前の会話をつなぐときの保険）
                from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
                mw.append(PatchToolCallsMiddleware())
            except ImportError:
                pass
            return create_agent(model=model, tools=tools, system_prompt=system_prompt, middleware=mw + list(middleware))
        except (ImportError, TypeError) as e:
            if not _HARNESS_WARNED:
                warn(f"[注意] --harness lean が使えない版なので、deep で動かす（{type(e).__name__}: {str(e)[:120]}）")
                _HARNESS_WARNED = True
    return create_deep_agent(model=model, tools=tools, system_prompt=system_prompt, backend=backend,
                             permissions=permissions, middleware=list(middleware))


def make_end_turn(done: Callable[[], bool], label: str):
    """速さの改善 1：done() が真になったら（発言・投票・回答を済ませたら）、次の LLM 呼び出しをせずにターンを終える"""
    from langchain.agents.middleware import before_model

    @before_model(can_jump_to=["end"], name=f"EndTurn_{label}")
    def end_turn(state, runtime):
        return {"jump_to": "end"} if done() else None

    return end_turn


def make_read_cache(owner: str, root: Path, get_cache: Callable[[], dict]):
    """速さの改善 4：前の会話を持ち越すとき、前に読んだときから変わっていないファイルは中身を返さない。
    get_cache() は、{パス: 最後に読ませた中身} を返す（会話に残っている内容。やり直すときは呼び出し側が巻き戻す）"""
    from langchain.agents.middleware import wrap_tool_call

    @wrap_tool_call(name=f"ReadCache_{owner}")
    def read_cache(request, handler):
        tc = request.tool_call
        args = tc.get("args") or {}
        path = args.get("file_path") or args.get("path")
        if tc.get("name") != "read_file" or not path or args.get("offset"):
            return handler(request)  # 一部だけ読むときは、そのまま読ませる
        f = root / str(path).lstrip("/")
        if not f.is_file():
            return handler(request)
        text = f.read_text(encoding="utf-8")
        cache = get_cache()
        old = cache.get(path)
        if old is not None and text == old:
            return ToolMessage(content=f"（{path} は、前に読んだときから変わっていない。前に読んだ内容を見て）",
                               tool_call_id=tc["id"], name="read_file")
        if old is not None and text.startswith(old):
            cache[path] = text
            return ToolMessage(content=f"（{path} は、前に読んだあとに次の行が増えた。それより前は前に読んだとおり）\n"
                                       + text[len(old):], tool_call_id=tc["id"], name="read_file")
        res = handler(request)
        cache[path] = text
        return res

    return read_cache


# ──────────────────────────────────────────────
# 時間の計測（速さの改善 0）
# ──────────────────────────────────────────────
def token_usage(response) -> tuple:
    """LLM の応答の（入力トークン, 出力トークン）。分からなければ None"""
    try:
        u = getattr(response.generations[0][0].message, "usage_metadata", None) or {}
        if u:
            return u.get("input_tokens"), u.get("output_tokens")
    except Exception:
        pass
    try:
        u = (response.llm_output or {}).get("token_usage") or {}
        return u.get("prompt_tokens"), u.get("completion_tokens")
    except Exception:
        return None, None


class UsageCounter:
    """モデルごとの入力・出力トークンの合計（会議サーバーが試合ごとに数え、path に書く。mineland/aria/cost.py が読む）"""

    def __init__(self, path: Optional[Path] = None):
        self.path = path
        self.usage: dict[str, dict] = {}
        self._lock = threading.Lock()

    def add(self, model: str, tin, tout) -> None:
        with self._lock:
            u = self.usage.setdefault(model or "unknown", {"input": 0, "output": 0, "calls": 0})
            u["input"] += int(tin or 0)
            u["output"] += int(tout or 0)
            u["calls"] += 1
            if self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(json.dumps(self.usage, ensure_ascii=False, indent=1), encoding="utf-8")
                except OSError:
                    pass

    def handler(self, model: str) -> "BaseCallbackHandler":
        counter = self

        class _H(BaseCallbackHandler):
            def on_llm_end(self, response, **kwargs):
                tin, tout = token_usage(response)
                counter.add(model, tin, tout)

        return _H()

    def total(self) -> dict:
        with self._lock:
            return {"input": sum(u["input"] for u in self.usage.values()),
                    "output": sum(u["output"] for u in self.usage.values()),
                    "calls": sum(u["calls"] for u in self.usage.values())}


class TurnTimer(BaseCallbackHandler):
    """LLM の呼び出しごとの所要時間と入力トークン数を測る"""

    def __init__(self):
        self.calls: list[dict] = []
        self._start: dict = {}
        self._lock = threading.Lock()

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        with self._lock:
            self._start[run_id] = time.time()

    def on_llm_end(self, response, *, run_id, **kwargs):
        tin, tout = token_usage(response)
        with self._lock:
            t = self._start.pop(run_id, None)
            self.calls.append(dict(sec=round(time.time() - t, 2) if t else None, input_tokens=tin, output_tokens=tout))

    def on_llm_error(self, error, *, run_id, **kwargs):
        with self._lock:
            t = self._start.pop(run_id, None)
            self.calls.append(dict(sec=round(time.time() - t, 2) if t else None, error=type(error).__name__))


# ──────────────────────────────────────────────
# API のエラーの見分け方（429・混雑・手数切れ）
# ──────────────────────────────────────────────
def is_rate_limit(e: Exception) -> bool:
    if type(e).__name__ in ("RateLimitError", "GoogleRateLimitError"):
        return True
    s = str(e)[:500]
    return getattr(e, "status_code", None) == 429 or "429" in s or "RESOURCE_EXHAUSTED" in s


def is_overloaded(e: Exception) -> bool:
    """サーバー側の一時的な不調（503 混雑、500/502/504 など）。待てば治ることが多い"""
    if type(e).__name__ in ("GoogleAPIError", "InternalServerError", "APIConnectionError", "APITimeoutError"):
        return True
    s = str(e)[:300]
    return any(k in s for k in ("503", "UNAVAILABLE", "overloaded", "500 ", "502", "504", "high demand"))


def is_recursion(e: Exception) -> bool:
    return type(e).__name__ == "GraphRecursionError"


def wait_seconds(e: Exception) -> float | None:
    """429 の待ち時間（秒）を、retry-after ヘッダか、メッセージの「try again in 1m23.4s」から読む"""
    resp = getattr(e, "response", None)
    if resp is not None:
        ra = resp.headers.get("retry-after")
        if ra:
            try:
                return float(ra)
            except ValueError:
                pass
    g = re.search(r"retry in ([\d.]+)s", str(e)) or re.search(r"retryDelay['\"]?:\s*['\"]([\d.]+)s", str(e))
    if g:
        return float(g.group(1))
    m = re.search(r"try again in ((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", str(e))
    if m and m.group(1):
        units = {"h": 3600, "m": 60, "s": 1}
        return sum(float(v) * units[u] for v, u in re.findall(r"([\d.]+)([hms])", m.group(1)))
    return None



# ──────────────────────────────────────────────
# モデル
# ──────────────────────────────────────────────
def make_real_model(provider: str, model: Optional[str] = None, effort: Optional[str] = None,
                    base_url: Optional[str] = None, api_key: Optional[str] = None,
                    temperature: Optional[float] = None, extra_body: Optional[dict] = None,
                    callbacks: Optional[list] = None):
    """本物のモデルを作る。callbacks はモデルの呼び出しごとに呼ばれる（トークンを数える UsageCounter.handler など）。

    provider:
      groq    Groq（GROQ_API_KEY）。初期のモデルは openai/gpt-oss-120b
      gemini  Gemini（GEMINI_API_KEY か GOOGLE_API_KEY）。初期のモデルは gemini-flash-latest
      openai  OpenAI 互換の呼び出し口なら何でも（OpenAI・OpenRouter・手元の vLLM など）。
              base_url を省くと OpenAI。api_key を省くと、base_url に openrouter が入っていれば OPENROUTER_API_KEY、
              それ以外は OPENAI_API_KEY（なければ "EMPTY"。手元の vLLM はキーを見ない）
    """
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ["GOOGLE_API_KEY"]
        kw = dict(model=model or "gemini-flash-latest", google_api_key=key,
                  max_retries=6, include_thoughts=True)  # include_thoughts: 考えの要約も受け取る
        if effort:
            kw["thinking_level"] = effort
        if callbacks:
            kw["callbacks"] = callbacks
        return ChatGoogleGenerativeAI(**kw)
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        if api_key is None:
            if base_url and "openrouter" in base_url:
                api_key = os.environ.get("OPENROUTER_API_KEY")
            else:
                api_key = os.environ.get("OPENAI_API_KEY") or "EMPTY"
        kw = dict(model=model or "gpt-4.1-mini", api_key=api_key, max_retries=6)
        if base_url:
            kw["base_url"] = base_url
        if temperature is not None:
            kw["temperature"] = temperature
        if effort:
            kw["reasoning_effort"] = effort
        if extra_body:  # 例：手元の Qwen で考える処理を切る {"chat_template_kwargs": {"enable_thinking": False}}
            kw["extra_body"] = extra_body
        if callbacks:
            kw["callbacks"] = callbacks
        return ChatOpenAI(**kw)

    from langchain_groq import ChatGroq

    kw = dict(model=model or "openai/gpt-oss-120b", api_key=api_key or os.environ["GROQ_API_KEY"], max_retries=6)
    if effort:
        kw["reasoning_effort"] = effort
    if callbacks:
        kw["callbacks"] = callbacks
    return ChatGroq(**kw)
