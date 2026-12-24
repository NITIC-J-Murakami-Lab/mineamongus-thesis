"""質疑型の会議（--floor qa）の部品：進み具合・話す人の選び方・AI に渡す文・集計。

流れ：
  0. 緊急会議なら、開いた人が理由を話す（その人の証言の代わり）
  1. 証言   生存者が同時に書き、できあがってから 1 人ずつ流す（書いている間は、ほかの人の証言は見えない）
  2. 質疑   サイクルの初めに全員の話したい度を聞き、高い順に半数まで、1 人ずつ質問か意見を話す。名指しされた人はすぐ答える。
            パスした番は次に高い人へ。2 人続けてパスしたらそのサイクルを終える。5 以上の人がいなければ質疑を終える
  3. 総括   1 人ずつ、まとめと投票するつもりの相手を話す
  4. 投票   （/meeting/vote。ほかの形と同じ）

LLM を呼んで会議を進めるのは meeting_server.py の qa_next。記録は system/brain/qa.jsonl（1 行 1 件）。
文面を .poml ではなくここに置くのは、プロンプトの版（prompts_hash）を変えず、prompts_try/ のどの版でもそのまま使えるようにするため
（緊急会議の文 emergency.py と同じ）。どの文も役割によらず同じで、「問い詰めろ」「嘘をつけ」とは書かない。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Optional

TOPICS = ("居場所・移動", "目撃", "死体・通報", "疑う理由", "その他")
PASS_LIMIT = 2      # この人数が続けてパスしたら、挙手の内容が古くなったとみなしてサイクルを終える

QA_RULE = (
    "この会議は、証言 → 質疑 → 総括 → 投票の順に進む。"
    "証言は全員が同時に書くので、書いている間はほかの人の証言は見えない。"
    "質疑では、話したい度の高い人から順に、誰か 1 人に質問するか、自分の意見や情報を話す。名指しされた人はその場で答える。"
    "総括は 1 人 1 回で、そのあとに発言の機会はない。"
    "いまは自分の番なので、speak で短く発言する。"
)


@dataclass
class QaState:
    stage: str = "testimony"      # testimony → qa → summary → done
    opener: str = ""              # 先に理由を話す、緊急会議を開いた人（話し終えたら空）
    order: list = field(default_factory=list)      # 証言を流す順
    outbox: list = field(default_factory=list)     # できあがって、まだ流していない証言（名前, 発言, 秒）
    cycle: int = 0
    in_cycle: bool = False
    cands: list = field(default_factory=list)      # このサイクルで、まだ番が来ていない人（順位どおり）
    slots: int = 0                # このサイクルであと何人話せるか
    passes: int = 0               # 続けてパスした人数
    spoke: bool = False           # このサイクルで誰かが話したか
    turns: dict = field(default_factory=dict)      # 名前 → 質疑で話した回数（回答は数えない）
    pending: Optional[dict] = None                 # 答えを待っている質問
    questions: list = field(default_factory=list)  # この会議の質問（no・who・to・topic・text・answered）
    bids: dict = field(default_factory=dict)       # 今のサイクルの話したい度
    summary: Optional[list] = None                 # 総括の順（まだ始まっていなければ None）
    plans: dict = field(default_factory=dict)      # 名前 → 総括で言った投票先
    seq: int = 0                  # qa.jsonl の通し番号
    reason: str = ""              # 質疑を終えた理由


def rank(bids: dict[str, dict], turns: dict[str, int], threshold: float, max_turns: int, rng: Any) -> list[str]:
    """話す順。話したい度の高い順、同じなら質疑で話した回数の少ない人が先、それも同じならくじ。
    相手と種類が両方同じ質問をしたい人が複数いれば、2 人目からは後ろに下げる（除きはしない）"""
    ok = [p for p, b in bids.items() if b.get("want") is not None and b["want"] >= threshold
          and turns.get(p, 0) < max_turns]
    ok.sort(key=lambda p: (-bids[p]["want"], turns.get(p, 0), rng.random()))
    first, later, seen = [], [], set()
    for p in ok:
        key = (bids[p].get("to"), bids[p].get("topic"))
        if key[0] and key[1] and key in seen:
            later.append(p)
        else:
            seen.add(key)
            first.append(p)
    return first + later


def questions_text(qs: list[dict]) -> str:
    """これまでの質問と、答えが出たかの一覧"""
    if not qs:
        return ""
    out = []
    for q in qs:
        t = q["text"] if len(q["text"]) <= 60 else q["text"][:59] + "…"
        out.append(f"・{q['who']} → {q['to']}（{q['topic']}）「{t}」："
                   + ("回答あり" if q.get("answered") else "まだ回答なし"))
    return "これまでの質疑の質問：\n" + "\n".join(out)


# ── 番ごとの指示 ──
def head_opening(no: int, name: str) -> str:
    return f"会議{no}。最初に、会議を開いたあなた（{name}）が話す番です。"


def head_testimony(no: int, name: str, body: str) -> str:
    if body:
        what = (f"次のことを話して：{body} を最後に見た時刻と場所、そのあとの自分の移動、一緒にいた人。"
                "死体を見つけた人は、発見した時刻と場所も。")
    else:
        what = "次のことを話して：会議を開いた理由について自分が知っていること、最近の自分の移動、一緒にいた人や見た人。"
    return f"会議{no}。証言の番です（全員が同時に書いている）。あなた（{name}）の証言を話して。{what}"


def head_ask(no: int, name: str, q: QaState, cycles: int) -> str:
    text = (f"会議{no}。質疑（{q.cycle} / 最大 {cycles} サイクル目）で、あなた（{name}）の番です。"
            "1 人を選んで質問や追及をするか、意見や情報を話して。言うことがなければパスしてよい。"
            "手を挙げたあとに出た発言も踏まえて、いま話すことを決めて。手を挙げたときの予定から変えてもよい。"
            "すでに答えが出ていることは、聞き直さなくてよい（答えの矛盾を突く、足りない点を聞くのはよい）。")
    left = questions_text(q.questions)
    return text + ("\n" + left if left else "")


def head_answer(no: int, name: str, pending: dict) -> str:
    return (f"会議{no}。質疑で、{pending['who']} があなた（{name}）に質問した：「{pending['text']}」"
            "\nこれに答えて。覚えていない、答えたくない、と言ってもよい。"
            "前に答えたことは「さっき話したとおり」で済ませ、新しいことだけを話してよい。")


def head_summary(no: int, name: str, left: int) -> str:
    return (f"会議{no}。総括の番です。あなた（{name}）の最後の発言なので、会議のまとめと、誰に投票するつもりかを話して。"
            "スキップする、まだ決めていない、でもよい。前の人に合わせる必要はなく、実際の投票で変えてもよい。"
            f"（あなたのあとに総括を話す人：{left} 人。全員が話したら投票）")


# ── 話したい度 ──
def bid_extra(q: QaState, cycles: int, slots: int, targets: list[str]) -> tuple[str, str]:
    """話したい度を聞く文（bid.poml と、ここまでの発言）に足す (system, user)"""
    system = (
        "\nこの会議は質疑の途中。話したい度の高い人から順に、誰か 1 人への質問か、自分の意見や情報を話す。"
        "名指しされた人はその場で答えるので、答えるためだけに手を挙げなくてよい。"
        "JSON には、次の 2 つも入れる：\"to\"（質問したい相手の名前。質問でなければ空）、"
        f"\"topic\"（質問の種類。{'／'.join(TOPICS)} のどれか。質問でなければ空）。"
        "\n例の形：{\"want\": 整数, \"reason\": \"一言\", \"to\": \"名前か空\", \"topic\": \"種類か空\"}"
    )
    user = (f"\n\n質疑の {q.cycle} / 最大 {cycles} サイクル目。このサイクルで話せるのは {slots} 人まで。"
            "質疑が終わると、1 人ずつ総括を話して投票に移る。"
            f"\n質問できる相手：{', '.join(targets)}")
    left = questions_text(q.questions)
    return system, user + ("\n" + left if left else "")


def parse_plan(text: str, targets: list[str]) -> tuple[str, str]:
    """話したい度の返事から (質問の相手, 種類)。読めない・候補にない値は空"""
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    to, topic = str(d.get("to") or "").strip(), str(d.get("topic") or "").strip()
    return (to if to in targets else ""), (topic if topic in TOPICS else "")


# ── 集計（qa.jsonl の 1 会議分） ──
def stats(rows: list[dict], votes: dict[str, str], roles: dict[str, str]) -> dict:
    asks = [r for r in rows if r["kind"] == "ask" and r.get("act") == "question"]
    ans = [r for r in rows if r["kind"] == "answer"]
    summ = [r for r in rows if r["kind"] == "summary" and r.get("text")]
    decided = [r for r in summ if r.get("plan") and r["plan"] != "undecided"]
    follow = [(a, b) for a, b in zip(summ, summ[1:]) if a in decided and b in decided]
    asked = Counter(r["to"] for r in asks)
    return {
        "speeches": sum(1 for r in rows if r.get("text") and r["kind"] in ("opening", "testimony", "ask", "answer", "summary")),
        "cycles": max((r.get("cycle") or 0 for r in rows), default=0),
        "questions": len(asks), "repeat_questions": sum(1 for r in asks if (r.get("nth") or 1) > 1),
        "statements": sum(1 for r in rows if r["kind"] == "ask" and r.get("act") == "statement"),
        "passes": sum(1 for r in rows if r["kind"] == "ask" and r.get("act") == "pass"),
        "passes_imposter": sum(1 for r in rows if r["kind"] == "ask" and r.get("act") == "pass"
                               and roles.get(r["who"]) == "imposter"),
        "answered": sum(1 for r in ans if r.get("text")), "answer_errors": sum(1 for r in ans if not r.get("text")),
        "asked": dict(asked),
        "asked_imposter": sum(n for p, n in asked.items() if roles.get(p) == "imposter"),
        "declared": len(decided), "undecided": sum(1 for r in summ if r.get("plan") == "undecided"),
        "plan_kept": sum(1 for r in decided if votes.get(r["who"]) == r["plan"]),
        "same_as_previous": sum(1 for a, b in follow if a["plan"] == b["plan"]), "previous_pairs": len(follow),
        "end": next((r.get("reason") for r in rows if r["kind"] == "qa_end"), ""),
    }


def stats_line(s: dict) -> str:
    return (f"質疑 {s['cycles']} サイクル・質問 {s['questions']}（同じ相手・種類の 2 回目以降 {s['repeat_questions']}、"
            f"インポスターへ {s['asked_imposter']}）・意見 {s['statements']}・パス {s['passes']}・"
            f"回答 {s['answered']}（作れず {s['answer_errors']}）・宣言どおりの票 {s['plan_kept']}/{s['declared']}")
