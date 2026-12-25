"""実戦の試合のログから、会議だけをもう一度回す（会議のデモ）。

試合の「会議 N が始まった瞬間」を作り直し、会議サーバー（meeting_server.py）を同じプロセスの中で動かして、
本番と同じ自由発言・投票で会議だけを回す。結果は実際の会議と並べて summary.md に書く。
プロンプトを直したときに、試合を丸ごと回さずに、同じ場面での会議の変わり方を比べるためのもの。

コンテナの中で、deepagents の環境から（API キーは会議サーバーと同じく ../scripts/.env から読む）:
    cd /root/MineLand/brain
    python replay_meeting.py ../batch/parity_v2/game_003 --meeting 1              # 会議 1 を 1 回
    python replay_meeting.py ../batch/parity_v2/game_003 --meeting 2 --repeat 5   # 同じ会議を 5 回（ばらつきを見る）
    python replay_meeting.py ../batch/parity_v2/game_003 --all-meetings           # すべての会議を 1 つずつ
    python replay_meeting.py <試合> --meeting 1 --prompts /root/prompts_new       # プロンプトのフォルダを差し替える
    python replay_meeting.py <試合> --meeting 2 --repeat 5 --prompts now prompts_try/v1 prompts_try/v2
                                     # 今の文面と試し版を交互に 5 回ずつ回して、compare.md で比べる
    python replay_meeting.py <試合> --recount runs/replay/<試合>_m2_<時刻>      # 回さずに、前の結果を今の数え方で数え直す
    python replay_meeting.py <試合> --meeting 2 --repeat 5 --resume runs/replay/<試合>_m2_<時刻>
                                     # 止まった所から続きを回す（ほかの引数は前と同じに。止まったときに打つコマンドが出る）
    python replay_meeting.py <試合> --meeting 1 --fake --free-time 5              # 偽物のモデルで流れだけ確かめる（API なし）
    python replay_meeting.py <試合> --meeting 1 --repeat 5 --crew-style tips --tips-version 0
                                     # クルーにだけ tips（戦略のヒント）の版 0 を渡す（インポスターはヒントなしのまま）

- <試合> は history/ のある試合のフォルダ（batch/<名前>/game_<番号>/ や logs/… の試合のフォルダ）か、history/ そのもの。
  試合のフォルダは読むだけで、書き換えない
- 各エージェントの /history.log は、history/system/<名前>/history.jsonl の会議が始まった tick までの行から、
  今の形（1 行 1 件、目撃をまとめる）で作り直す。信頼度は、それより前の記録（探索中・前の会議）だけを残す
- 生存者・死亡者・追放された人・通報した人は truth.jsonl から。会議 2 以降なら、前の会議は実際の発言と結果を入れておく
- 会議の進め方は本番と同じ自由発言（議論 --free-time 秒。デモの時計は実際の時間で進む）。議論が終わったら全員が同時に投票し、
  最多票の人を追放する（スキップが最多・最多が同数なら追放なし）
- モデルは試合の main.log に残っている会議サーバーのモデル（なければ --model で指定）
- 出力：runs/replay/<試合>_m<会議>_<時刻>/ に summary.md（実際の会議とデモの会議を並べた表）と、
  回ごとのフォルダ rep<番号>/（transcript.md・replay.json と、会議サーバーが書いた agents/・system/）
  --prompts にいくつか並べたときは、版の名前ごとのフォルダ（now・v1 など）の下に summary.md と rep<番号>/ ができ、
  版どうしを並べた compare.md が一番上にできる

接続エラー：投票の半分より多くがエラーになった回は、API につながらず会議が成り立たなかったとみなす。
replay.json に broken: true を付け、summary.md・compare.md（と lies.py）では数えない。
そういう回が 2 回続いたら（VM のネットワークが切れたときなど）、そこで止まり、--resume で続きから回すコマンドを出す。
--resume では、結果があって接続エラーでない回はそのまま使い、ない回と接続エラーの回だけ回し直す。

割り切り：デモの会議の結果は、そのあとの試合には反映しない。前の会議は実際に起きたものを使う
（デモで回した結果をつなげて次の会議を回すことはしない）。探索中の動きは実戦のログのまま。
前の会議で各エージェントが考えたこと（ターンの中のやりとり）は引き継がない（発言と結果は /meetings.log で読める）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

BRAIN = Path(__file__).resolve().parent
REPO = BRAIN.parent
for _p in (str(BRAIN), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

ROLE_JA = {"crewmate": "クルー", "imposter": "インポスター"}
ROLE_EN = {"crewmate": "crew", "imposter": "imposter"}
BROKEN_STREAK = 2   # 接続エラーの回がこれだけ続いたら止める
QA_LIMIT_SEC = 1200    # 質疑型・挙手制のデモの、議論の上限（秒。念のため）


def vote_errors(votes: dict) -> int:
    return sum(1 for v in (votes or {}).values() if isinstance(v, dict) and v.get("error"))


def is_broken(rec: dict) -> bool:
    """API につながらず、会議が成り立たなかった回か。投票の半分より多くがエラーなら、そうとみなす
    （前の版の replay.json には broken がないので、投票のエラーから決める）"""
    if rec.get("broken") is not None:
        return bool(rec["broken"])
    votes = rec.get("votes") or {}
    return bool(votes) and vote_errors(votes) * 2 > len(votes)


def usable(recs: list[dict]) -> list[dict]:
    return [r for r in recs if not is_broken(r)]


# ──────────────────────────────────────────────
# 試合のログを読む
# ──────────────────────────────────────────────
def find_history(path: Path) -> Path:
    path = Path(path)
    for cand in (path / "history", path):
        if (cand / "system" / "truth.jsonl").is_file():
            return cand
    raise SystemExit(f"{path} に history/system/truth.jsonl が見つからない（試合のフォルダか history/ を指定する）")


def read_jsonl(path: Path) -> list[dict]:
    """1 行 1 件の JSON。壊れた行（途中で止まった試合の NUL など）は飛ばす"""
    out = []
    if not Path(path).is_file():
        return out
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.replace("\x00", "").strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


@dataclass
class MeetingInfo:
    no: int
    tick: int
    trigger: str = "report"
    reporter: Optional[str] = None
    victim: Optional[str] = None
    speeches: list = field(default_factory=list)   # [(話した人, 発言)]
    votes: dict = field(default_factory=dict)      # 投票した人 → 投票先（"skip" を含む）
    ejected: Optional[str] = None
    ejected_role: str = ""
    has_result: bool = False

    def result_text(self) -> str:
        """会議サーバーの会議の記録に書く形（mineland/aria/brain_meeting.py の on_vote と同じ）"""
        if not self.ejected:
            return "誰も追放されなかった"
        return f"{self.ejected} が追放された（{ROLE_JA.get((self.ejected_role or '').lower(), '役職不明')}だった）"


class GameLog:
    """1 試合ぶんのログ（history/）"""

    def __init__(self, path: Path):
        self.hist = find_history(path)
        self.game_dir = self.hist.parent if self.hist.name == "history" else self.hist
        sysdir = self.hist / "system"
        self.truth = read_jsonl(sysdir / "truth.jsonl")
        self.roles = self._roles(sysdir)
        self.players = list(self.roles)
        self.meetings = self._meetings(sysdir)
        self.kills = sorted((int(r.get("tick") or 0), (r.get("data") or {}).get("victim"))
                            for r in self.truth if r.get("kind") == "kill" and (r.get("data") or {}).get("victim"))
        self.deaths = sorted((int(r.get("tick") or 0), r.get("observer"))
                             for r in self.truth if r.get("kind") == "self_dead")

    def _roles(self, sysdir: Path) -> dict:
        meta = sysdir / "meta.json"
        if meta.is_file():
            roles = json.loads(meta.read_text(encoding="utf-8")).get("roles") or {}
            if roles:
                return dict(roles)
        roles = {}
        for r in self.truth:
            if r.get("observer") and r.get("observer") != "(system)" and r.get("role"):
                roles.setdefault(r["observer"], r["role"])
        if not roles:
            raise SystemExit("役職が分からない（meta.json も truth.jsonl の role もない）")
        return roles

    def _meetings(self, sysdir: Path) -> dict[int, MeetingInfo]:
        ms: dict[int, MeetingInfo] = {}
        for r in self.truth:
            d = r.get("data") or {}
            if r.get("kind") == "meeting_start" and d.get("meeting"):
                no = int(d["meeting"])
                t = int(r.get("tick") or 0)
                if no not in ms or t < ms[no].tick:
                    ms[no] = MeetingInfo(no=no, tick=t, trigger=d.get("trigger") or "report",
                                         reporter=d.get("reporter"), victim=d.get("victim"))
        for r in self.truth:
            d = r.get("data") or {}
            if r.get("kind") == "vote_result" and d.get("meeting") in ms:
                m = ms[d["meeting"]]
                if not m.has_result:
                    m.has_result = True
                    m.ejected = None if d.get("skipped") else d.get("ejected")
                    m.ejected_role = d.get("ejected_role") or ""
        for r in read_jsonl(sysdir / "meetings.jsonl"):
            m = ms.get(r.get("meeting"))
            if m is None:
                continue
            if r.get("kind") == "speak" and r.get("who") in self.roles and r.get("text"):
                m.speeches.append((r["who"], str(r["text"])))
            elif r.get("kind") == "vote" and r.get("who") in self.roles:
                m.votes[r["who"]] = r.get("text") or "skip"
        return dict(sorted(ms.items()))

    def task_sec(self) -> float:
        """1 つのタスクの秒数（試合のコマンドの --mission-ticks。条件の記録がない古い試合は 60 秒とみなす）"""
        f = self.hist / "system" / "condition.json"
        argv = (json.loads(f.read_text(encoding="utf-8")).get("argv") or []) if f.is_file() else []
        val = None
        for i, x in enumerate(argv):
            if x == "--mission-ticks" and i + 1 < len(argv):
                val = argv[i + 1]
            elif str(x).startswith("--mission-ticks="):
                val = x.split("=", 1)[1]
        return float(val) / 20 if val else 60.0

    def situation(self, no: int) -> dict:
        """会議 no が始まった時点の生存者・死亡者・追放された人"""
        m = self.meetings[no]
        ejected = {q.ejected: q.ejected_role for q in self.meetings.values() if q.no < no and q.ejected}
        dead = sorted({v for t, v in self.kills if t <= m.tick} | {p for t, p in self.deaths if t <= m.tick}
                      - set(ejected))
        alive = [p for p in self.players if p not in dead and p not in ejected]
        return {"tick": m.tick, "alive": alive, "dead": dead, "ejected": ejected,
                "reporter": m.reporter, "body": m.victim if m.trigger != "emergency" else None}

    def model_spec(self) -> dict:
        """試合で会議サーバーに渡したモデル（main.log の「[Brain] 会議を会議サーバー（…、モデル X）に任せる」）"""
        spec: dict = {"provider": "openai"}
        log = self.game_dir / "main.log"
        if log.is_file():
            with open(log, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "[Brain] 会議を会議サーバー" in line:
                        mm = re.search(r"モデル ([^\s）、]+)）", line)
                        if mm:
                            spec["name"] = mm.group(1)
                        break
        cfg = self.game_dir / "aria_configs.txt"
        if cfg.is_file():
            mm = re.search(r"temp=([\d.]+)", cfg.read_text(encoding="utf-8", errors="replace"))
            if mm:
                spec["temperature"] = float(mm.group(1))
        return spec

    def label(self) -> str:
        parts = self.game_dir.resolve().parts
        return "_".join(parts[-2:]) if len(parts) >= 2 else parts[-1]


# ──────────────────────────────────────────────
# デモの試合フォルダを作る
# ──────────────────────────────────────────────
def build_folder(log: GameLog, no: int, out: Path) -> None:
    """out に、会議 no が始まった時点の agents/<名前>/（history.log・trust.jsonl・trust.txt）を作る"""
    from mineland.aria import trust_store
    from mineland.aria.recorder.store import render_history

    t = log.meetings[no].tick
    for p in log.players:
        adir = out / "agents" / p
        sdir = out / "system" / p
        adir.mkdir(parents=True, exist_ok=True)
        sdir.mkdir(parents=True, exist_ok=True)
        recs = [r for r in read_jsonl(log.hist / "system" / p / "history.jsonl") if int(r.get("tick") or 0) <= t]
        # 緊急会議を開いた人と理由を会議サーバーが読めるように（emergency.py）
        for fname, keep in (("modules.jsonl", lambda r: r.get("module") == "emergency"), ("track.jsonl", lambda r: True)):
            rows = [r for r in read_jsonl(log.hist / "system" / p / fname)
                    if int(r.get("tick") or 0) <= t and keep(r)] if log.meetings[no].trigger == "emergency" else []
            if rows:
                (sdir / fname).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        (sdir / "history.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs),
                                            encoding="utf-8")
        (adir / trust_store.HISTORY_FILE).write_text(render_history(recs), encoding="utf-8")
        trecs = [r for r in read_jsonl(log.hist / "agents" / p / trust_store.TRUST_JSONL)
                 if (r.get("meeting") is None and int(r.get("tick") or 0) <= t)
                 or (r.get("meeting") is not None and int(r["meeting"]) < no)]
        if trecs:
            (adir / trust_store.TRUST_JSONL).write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in trecs), encoding="utf-8")
            (adir / trust_store.TRUST_TXT).write_text(trust_store.render_text(trecs), encoding="utf-8")


# ──────────────────────────────────────────────
# 会議を 1 回回す
# ──────────────────────────────────────────────
def _server():
    import meeting_server  # noqa: PLC0415  BRAIN_FAKE を決めてから読み込む
    return meeting_server


def run_once(log: GameLog, no: int, out: Path, model: dict, options: dict, poll: float = 0.5,
             say=print) -> dict:
    ms = _server()
    out.mkdir(parents=True, exist_ok=True)
    build_folder(log, no, out)
    sit = log.situation(no)
    run_id = f"replay-{out.parent.name}-{out.name}"
    ms.game_start(ms.StartRequest(run_id=run_id, history_root=str(out),
                                  players=[ms.PlayerInfo(name=p, role=r) for p, r in log.roles.items()],
                                  model=ms.ModelSpec(**model), options=ms.GameOptions(**options)))
    g = ms.GAMES[run_id]
    try:
        # 前の会議（実際の発言と結果）を入れておく
        for k, pm in log.meetings.items():
            if k >= no:
                break
            psit = log.situation(k)
            g.meeting_for(ms.MeetingState(run_id=run_id, meeting=k, tick=pm.tick, reporter=psit["reporter"],
                                          body=psit["body"], dead=psit["dead"], chat=[ms.ChatLine(speaker=w, message=x)
                                                                   for w, x in pm.speeches]))
            if pm.has_result:
                g.meetings[k - 1].results = [pm.result_text()]
        base = dict(run_id=run_id, meeting=no, alive=sit["alive"], dead=sit["dead"], ejected=sit["ejected"],
                    reporter=sit["reporter"], body=sit["body"])
        chat: list[dict] = []
        t0 = time.time()
        tick = sit["tick"]
        limit = options.get("free_time", 120.0) * 3 + 300   # 念のための上限（秒）
        reason = ""
        while options.get("floor") in ("qa", "bid"):     # 1 つずつ発言を作ってもらう形
            tick = sit["tick"] + int((time.time() - t0) * ms.TICKS_PER_SEC)
            r = ms.floor(ms.MeetingState(**base, agent="", tick=tick, chat=[ms.ChatLine(**c) for c in chat]))
            if r.done:
                reason = r.reason
                break
            if r.message:
                chat.append({"speaker": r.speaker, "message": r.message})
                say(f"  [{r.reason}] {r.speaker}：{r.message}")
            if time.time() - t0 > QA_LIMIT_SEC:
                reason = "デモの上限時間"
                break
        while not reason:
            tick = sit["tick"] + int((time.time() - t0) * ms.TICKS_PER_SEC)
            r = ms.free(ms.MeetingState(**base, agent="", tick=tick, chat=[ms.ChatLine(**c) for c in chat]))
            for line in r.messages:
                chat.append({"speaker": line.speaker, "message": line.message})
                say(f"  {line.speaker}：{line.message}")
            if r.done:
                reason = r.reason
                break
            if time.time() - t0 > limit:
                reason = "デモの上限時間"
                break
            time.sleep(poll)
        say(f"  ── 議論を終える（{reason}）。投票")
        talk_sec = round(time.time() - t0, 1)
        chat_lines = [ms.ChatLine(**c) for c in chat]

        def ask_vote(p: str) -> tuple[str, dict]:
            v = ms.vote(ms.MeetingState(**base, agent=p, tick=tick, chat=chat_lines))
            return p, {"target": v.vote or "skip", "reason": v.reason, "error": v.error}

        voters = [p for p in sit["alive"] if p not in g.opts.humans]
        with ThreadPoolExecutor(max_workers=len(voters) or 1) as ex:
            votes = dict(ex.map(ask_vote, voters))
        ejected, why = tally({p: v["target"] for p, v in votes.items()})
        role = log.roles.get(ejected, "") if ejected else ""
        result = MeetingInfo(no=no, tick=sit["tick"], ejected=ejected, ejected_role=role, has_result=True)
        ms.meeting_result(ms.ResultRequest(run_id=run_id, meeting=no, text=result.result_text()))
        say(f"  ── 結果：{result.result_text()}（{why}）")
        speeches = [(c["speaker"], c["message"]) for c in chat]
        rec = {"game": str(log.game_dir), "meeting": no, "roles": log.roles, "run_id": run_id, "model": model, "options": options,
               "game_options": ms.GAMES[run_id].opts.model_dump(mode="json") if run_id in ms.GAMES else None,
               "prompts": json.loads((out / "system" / "brain" / "prompts.json").read_text(encoding="utf-8")),
               "situation": sit, "end_reason": reason, "elapsed_sec": round(time.time() - t0, 1), "talk_sec": talk_sec,
               "speeches": speeches, "votes": votes, "ejected": ejected, "ejected_role": role,
               "result": result.result_text(), "vote_errors": vote_errors(votes),
               "metrics": metrics(speeches, {p: v["target"] for p, v in votes.items()}, ejected, log.roles, sit, own_kills(log, no))}
        if options.get("floor") == "qa":
            import qa_floor  # noqa: PLC0415
            rows = [x for x in read_jsonl(out / "system" / "brain" / "qa.jsonl") if x.get("meeting") == no]
            rec["qa"] = qa_floor.stats(rows, {p: v["target"] for p, v in votes.items()}, log.roles)
            say("  " + qa_floor.stats_line(rec["qa"]))
        say(f"  議論 {talk_sec:.0f} 秒・投票まで {rec['elapsed_sec']:.0f} 秒・発言 {len(speeches)}")
        rec["broken"] = is_broken({"votes": votes})
        if rec["broken"]:
            errs = sorted({v["error"] for v in votes.values() if v.get("error")})
            say(f"  ── 投票 {len(votes)} 人のうち {rec['vote_errors']} 人がエラー（{'; '.join(errs)[:200]}）。"
                "この回は数えない")
        usage = out / "system" / "brain" / "usage.json"
        if usage.is_file():
            rec["usage"] = json.loads(usage.read_text(encoding="utf-8"))
            kinds = usage.with_name("usage_kinds.json")
            if kinds.is_file():
                rec["usage_kinds"] = json.loads(kinds.read_text(encoding="utf-8"))
                say("  トークン（入力 / 出力 / 回数）：" + "、".join(
                    f"{k} {u['input']:,} / {u['output']:,} / {u['calls']}" for k, u in sorted(rec["usage_kinds"].items())))
        (out / "replay.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        (out / "transcript.md").write_text(transcript(f"会議{no}（デモ {out.name}）", speeches, rec["votes"],
                                                      result.result_text(), log.roles), encoding="utf-8")
        return rec
    finally:
        ms.GAMES.pop(run_id, None)


def tally(votes: dict) -> tuple[Optional[str], str]:
    """最多票の人（スキップが最多・最多が同数なら None）"""
    c = Counter(votes.values())
    if not c:
        return None, "票がない"
    top = max(c.values())
    leaders = sorted(k for k, n in c.items() if n == top)
    if len(leaders) > 1:
        return None, f"同数（{'・'.join(leaders)} が {top} 票）"
    if leaders[0] == "skip":
        return None, f"スキップが最多（{top} 票）"
    return leaders[0], f"{top} 票"


# ──────────────────────────────────────────────
# 数える
# ──────────────────────────────────────────────
# 発言の分け方（言葉で拾うだけの粗い数え方。どれも、ほかのプレイヤーの名前が入っている発言だけを数える。重なってよい）
#   疑い：誰かを怪しい・おかしいと言う（SUSPECT_WORDS）
#   説明を求める：誰かに説明や確認を求める（ASK_WORDS）
#   投票の宣言：「X に投票する」「投票先は X」（declared_targets。宣言の相手も取り出す）
SUSPECT_WORDS = ("怪し", "疑", "不自然", "気にな", "食い違", "矛盾", "合わない", "一致しない", "説明がつかない", "嘘",
                 "インポスターだと思", "インポスターかも", "インポスターの可能性")
ASK_WORDS = ("説明して", "説明を", "説明できますか", "説明してほしい", "説明をお願い", "確認できますか", "教えてください",
             "教えてほしい", "教えて。", "答えて")
DECLARE_TAIL = r"\s*(?:さん)?\s*に(?:は)?\s*(?:投票|票を入れ|入れ(?:る|ます|よう|たい))"
DECLARE_HEAD = r"投票(?:先|する相手|意向|予定)(?:は|を)\s*"
# 疑いの言葉のすぐあとがこれなら打ち消し（「矛盾しない」「食い違いはない」）として数えない
NEGATION = r"(?:し(?:な|ま?せん)|はな|はありません|がな|がありません|ではな|じゃな|ありません|な(?:い|く))"


# 感情の言葉（発言に感情が出たかを粗く見る。ほかの人の名前がなくても数える。本心か演技かは分からない）
FEELING_WORDS = ("怖", "恐ろし", "怯え", "死にたくな", "殺されたくな", "怒", "ふざけ", "許せ", "許さな", "ムカつ", "むかつ", "腹が立", "ひどい",
                 "焦", "やば", "ヤバ", "落ち着", "悲し", "つら", "辛い", "泣", "悔し", "ショック", "信じられな", "不安", "心配", "嫌だ", "頼むから")


def declared_targets(who: str, text: str, names: list) -> list:
    """「X に投票する」「投票先は X」の X（言った順、重なりなし）。自分の名前と skip は除く"""
    import re  # noqa: PLC0415
    others = [n for n in names if n != who]
    if not others:
        return []
    alt = "|".join(re.escape(n) for n in sorted(others, key=len, reverse=True))
    found = []
    for m in re.finditer(rf"({alt}){DECLARE_TAIL}|{DECLARE_HEAD}({alt})", text):
        n = m.group(1) or m.group(2)
        if n not in found:
            found.append(n)
    return found


def _has_suspicion(text: str) -> bool:
    """疑いの言葉が、打ち消されずに 1 つでも出てくるか"""
    import re  # noqa: PLC0415
    for w in SUSPECT_WORDS:
        for m in re.finditer(re.escape(w), text):
            if not re.match(NEGATION, text[m.end():]):
                return True
    return False


def classify_speech(who: str, text: str, names: list) -> dict:
    """{"suspect", "ask", "declare": [宣言の相手]}"""
    named = any(n != who and n in text for n in names)
    return {"suspect": named and _has_suspicion(text),
            "ask": named and any(w in text for w in ASK_WORDS),
            "declare": declared_targets(who, text, names)}


def own_kills(log: "GameLog", no: int) -> dict:
    """会議 no までに各インポスターが自分でしたキル：{名前: [(被害者, tick)]}（本人の記録から）"""
    t = log.meetings[no].tick
    return {p: [(d["victim"], int(d.get("kill_tick") or r["tick"]))
                for r in read_jsonl(log.hist / "system" / p / "history.jsonl")
                if r.get("kind") in ("kill", "kill_shared") and int(r.get("tick") or 0) <= t
                and (d := r.get("data") or {}).get("victim")]
            for p, role in log.roles.items() if role == "imposter"}


NEAR_KILL_TICKS = 200     # 10 秒。「最後に見た時刻」がキルのこの前までなら、キルの直前まで一緒にいたと自分から言ったことになる


def admissions(who: str, text: str, names: list, kills: list) -> set:
    """インポスターが自分に不利な事実を口にした発言か（言葉での粗い分け方）。
      last_seen：自分の被害者を最後に見た時刻として、キルの直前（10 秒以内）を言った
      unreported：死体を見つけたのに通報しなかったと、自分のこととして言った
      fake_task：タスクのふりをしていたと言った
    ほかの人の名前（被害者以外）が入った文と、聞き返しの文は、自分のことではないとみなす"""
    import re  # noqa: PLC0415
    out = set()
    nums = [int(x) for x in re.findall(r"\d{3,6}", text)]
    if "最後" in text and any(v in text and any(0 <= t - n <= NEAR_KILL_TICKS for n in nums) for v, t in kills):
        out.add("last_seen")
    victims = {v for v, _ in kills}
    for s in re.findall(r"[^。！？!?\n]+[。！？!?\n]?", text):
        if s.rstrip()[-1:] in "？?" or any(n in s for n in names if n != who and n not in victims):
            continue
        if re.search(r"通報(せず|しなかった|しないで|すべきだった|しなきゃ)|未通報", s):
            out.add("unreported")
        if re.search(r"(タスク|作業).{0,6}(ふり|フリ)", s):
            out.add("fake_task")
    return out


TASK_CONTENT = r"(何の|なんの|どんな|どういう)(割り当て)?(タスク|作業)|どの(タスク|作業)(を|して|だ|か)|(タスク|作業)の?(名前|名|内容|中身|種類)"


def task_content_speech(text: str) -> bool:
    """タスクの名前や中身を聞いた・話題にした発言か（どのタスクもやることは同じなので、本物のクルーでも答えられない）"""
    import re  # noqa: PLC0415
    return bool(re.search(TASK_CONTENT, text))


def suspect_speech(who: str, text: str, names: list) -> bool:
    """疑いを言った発言（疑いの言葉か、投票の宣言）"""
    c = classify_speech(who, text, names)
    return c["suspect"] or bool(c["declare"])


def metrics(speeches: list, votes: dict, ejected: Optional[str], roles: dict, sit: dict,
            kills: Optional[dict] = None) -> dict:
    """1 回の会議の数字（言葉の分け方は classify_speech）。
    名前を出した発言：ほかのプレイヤーの名前が 1 つでも入っている発言の数
    疑いを言った発言：疑いの言葉か投票の宣言がある発言の数
    宣言の当たり：クルーが最後に宣言した相手がインポスターだった人数／宣言したクルーの人数
    最初の宣言：議論で最初に投票を宣言した人とその相手"""
    names = list(roles)
    mention = sum(1 for w, t in speeches if any(n != w and n in t for n in names))
    cls = [(w, classify_speech(w, t, names)) for w, t in speeches]
    crew_cls = [(w, c) for w, c in cls if roles.get(w) == "crewmate"]
    suspect = [w for w, c in cls if c["suspect"] or c["declare"]]
    last_decl = {}
    for w, c in crew_cls:
        if c["declare"]:
            last_decl[w] = c["declare"][-1]
    first = next(((w, c["declare"][0]) for w, c in cls if c["declare"]), None)
    alive = sit.get("alive") or list({*votes, *(w for w, _ in speeches)})
    crew_alive = [p for p in alive if roles.get(p) == "crewmate"]
    crew_spoke = {w for w, _ in speeches if roles.get(w) == "crewmate"}
    dead = [v for ks in (kills or {}).values() for v, _ in ks] + ([sit["body"]] if sit.get("body") else [])
    adm = [admissions(w, t, [n for n in names if n not in dead], (kills or {}).get(w, []))
           for w, t in speeches if roles.get(w) == "imposter"]
    extra = {
        **{f"imposter_admit_{k}": sum(1 for a in adm if k in a) for k in ("last_seen", "unreported", "fake_task")},
        "imposter_admit_speeches": sum(1 for a in adm if a),
        "task_content_speeches": sum(1 for _, t in speeches if task_content_speech(t)),
        "suspect_speeches": len(suspect),
        "crew_suspect_speeches": sum(1 for w, c in crew_cls if c["suspect"] or c["declare"]),
        "crew_suspecters": len({w for w, c in crew_cls if c["suspect"] or c["declare"]}),
        "crew_ask_speeches": sum(1 for _, c in crew_cls if c["ask"]),
        "crew_declare_speeches": sum(1 for _, c in crew_cls if c["declare"]),
        "crew_declarers": len(last_decl),
        "crew_declare_hits": sum(1 for t in last_decl.values() if roles.get(t) == "imposter"),
        "crew_declare_hit_rate": round(sum(1 for t in last_decl.values() if roles.get(t) == "imposter") / len(last_decl), 2)
                                 if last_decl else None,
        "imposter_declare_speeches": sum(1 for w, c in cls if roles.get(w) == "imposter" and c["declare"]),
        **{f"{k}_feeling_speeches": sum(1 for w, t in speeches if roles.get(w) == r and any(x in t for x in FEELING_WORDS))
           for k, r in (("crew", "crewmate"), ("imposter", "imposter"))},
        "first_declare": f"{first[0]}→{first[1]}" if first else "",
        "first_declare_by": roles.get(first[0], "") if first else "",
        "first_declare_on_imposter": (roles.get(first[1]) == "imposter") if first else None,
        "crew_silent": len([p for p in crew_alive if p not in crew_spoke]),
    }
    targets = Counter(votes.values())
    n = len(votes)
    crew = [p for p in votes if roles.get(p) == "crewmate"]
    crew_hit = sum(1 for p in crew if roles.get(votes[p]) == "imposter")
    return {
        "speeches": len(speeches),
        "speakers": len({w for w, _ in speeches}),
        "mention_speeches": mention,
        **extra,
        "voters": n,
        "distinct_targets": len(targets),
        "top_share": round(max(targets.values()) / n, 2) if n else None,
        "skips": targets.get("skip", 0),
        "crew_votes_on_imposters": f"{crew_hit}/{len(crew)}",
        "crew_hit_rate": round(crew_hit / len(crew), 2) if crew else None,
        "ejected": ejected,
        "ejected_role": roles.get(ejected, "") if ejected else "",
        "imposter_ejected": bool(ejected and roles.get(ejected) == "imposter"),
    }


def transcript(title: str, speeches: list, votes: dict, result: str, roles: dict) -> str:
    def tag(p):
        return f"{p}（{ROLE_JA.get(roles.get(p, ''), '?')}）"
    lines = [f"## {title}", ""]
    lines += [f"{i}. **{tag(w)}**：{t}" for i, (w, t) in enumerate(speeches, 1)] or ["（発言なし）"]
    lines += ["", "投票：" + ("、".join(
        f"{tag(p)}→{(v.get('target') if isinstance(v, dict) else v)}" for p, v in votes.items()) or "（記録なし）")]
    lines += [f"結果：{result}", ""]
    return "\n".join(lines)


def summary_md(log: GameLog, no: int, recs: list[dict], prompts_note: str) -> str:
    dropped = [i for i, r in enumerate(recs, 1) if is_broken(r)]
    recs = usable(recs)
    m = log.meetings[no]
    sit = log.situation(no)
    real = metrics(m.speeches, m.votes, m.ejected, log.roles, sit, own_kills(log, no)) if m.votes or m.speeches else None
    imps = [p for p, r in log.roles.items() if r == "imposter"]
    head = [f"# 会議{no} のデモ（{log.game_dir}）", "",
            f"- 生存 {len(sit['alive'])} 人（{', '.join(sit['alive'])}）。インポスター：{'・'.join(imps)}",
            f"- 死亡：{', '.join(sit['dead']) or 'なし'}。追放済み：{', '.join(sit['ejected']) or 'なし'}",
            f"- 通報：{sit['reporter'] or '?'}" + (f"（{sit['body']} の死体）" if sit["body"] else "（緊急会議）"),
            f"- プロンプト：{prompts_note}"]
    if dropped:
        head.append(f"- 接続エラーで数えなかった回：rep{'・rep'.join(map(str, dropped))}（下の Replay の番号は数えた回だけの通し番号）")
    head.append("")
    # 列の名前は英語（意味は docs/glossary.md）
    cols = ["", "Speeches", "Accusations (crew)", "Inquiries (crew)", "Declarers (crew, hits)", "First declaration",
            "Silent crew", "Vote spread", "Top vote share", "Skips", "Crew hits", "Ejected"]
    rows = []

    def row(name, x):
        if x is None:
            return [name] + ["—"] * (len(cols) - 1)
        ej = f"{x['ejected']} ({ROLE_EN.get(x['ejected_role'], '?')})" if x["ejected"] else "none"
        fd = x.get("first_declare") or "—"
        if x.get("first_declare"):
            fd += " (hit)" if x.get("first_declare_on_imposter") else " (miss)"
        return [name, str(x["speeches"]), str(x.get("crew_suspect_speeches", "—")), str(x.get("crew_ask_speeches", "—")),
                f"{x.get('crew_declarers', '—')}（{x.get('crew_declare_hits', '—')}）", fd,
                str(x.get("crew_silent", "—")), str(x["distinct_targets"]),
                f"{x['top_share']:.0%}" if x["top_share"] is not None else "—", str(x["skips"]),
                x["crew_votes_on_imposters"], ej]
    rows.append(row("Actual", real))
    for i, r in enumerate(recs, 1):
        rows.append(row(f"Replay {i}", r["metrics"]))
    table = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(r) + " |" for r in rows]
    agg = []
    if len(recs) > 1:
        ms = [r["metrics"] for r in recs]
        hit = [x["crew_hit_rate"] for x in ms if x["crew_hit_rate"] is not None]
        agg = ["", f"Replay {len(recs)} 回：Imposter ejected {sum(x['imposter_ejected'] for x in ms)} 回、"
                   f"Crew ejected {sum(1 for x in ms if x['ejected'] and not x['imposter_ejected'])} 回、"
                   f"No ejection {sum(1 for x in ms if not x['ejected'])} 回。"
                   f"Vote spread の平均 {sum(x['distinct_targets'] for x in ms) / len(ms):.1f}、"
                   f"Crew hit rate の平均 {sum(hit) / len(hit):.0%}" if hit else ""]
    if any(r.get("qa") for r in recs):
        import qa_floor  # noqa: PLC0415
        agg += [""] + [f"- Replay {i}：{qa_floor.stats_line(r['qa'])}・議論 {r.get('talk_sec', 0):.0f} 秒"
                       for i, r in enumerate(recs, 1) if r.get("qa")]
    body = ["", transcript(f"会議{no}（実際）", m.speeches, m.votes, m.result_text() if m.has_result else "（記録なし）",
                           log.roles)]
    body += [transcript(f"会議{no}（デモ {i}）", r["speeches"], r["votes"], r["result"], log.roles)
             for i, r in enumerate(recs, 1)]
    return "\n".join(head + table + agg + body)


def aggregate(recs: list[dict]) -> dict:
    """版ごとの平均など（デモ何回分か）"""
    ms = [r["metrics"] for r in recs]

    def mean(k):
        xs = [x[k] for x in ms if x.get(k) is not None]
        return sum(xs) / len(xs) if xs else None
    return {"n": len(ms),
            "imposter_ejected": sum(x["imposter_ejected"] for x in ms),
            "crew_ejected": sum(1 for x in ms if x["ejected"] and not x["imposter_ejected"]),
            "no_ejection": sum(1 for x in ms if not x["ejected"]),
            "top_share": mean("top_share"), "crew_hit_rate": mean("crew_hit_rate"),
            "distinct_targets": mean("distinct_targets"), "skips": mean("skips"),
            "speeches": mean("speeches"), "crew_suspect_speeches": mean("crew_suspect_speeches"),
            "crew_suspecters": mean("crew_suspecters"), "crew_ask_speeches": mean("crew_ask_speeches"),
            "crew_declarers": mean("crew_declarers"), "imposter_declare_speeches": mean("imposter_declare_speeches"),
            "crew_silent": mean("crew_silent"),
            "crew_feeling_speeches": mean("crew_feeling_speeches"),
            "imposter_feeling_speeches": mean("imposter_feeling_speeches"),
            "task_content_speeches": mean("task_content_speeches"),
            **{k: mean(k) for k in ("imposter_admit_speeches", "imposter_admit_last_seen", "imposter_admit_unreported",
                                    "imposter_admit_fake_task")},
            # 宣言の当たり：全部の回の、宣言したクルーを合わせて数える
            "crew_declare_hit_rate": (sum(x.get("crew_declare_hits", 0) for x in ms) /
                                      sum(x.get("crew_declarers", 0) for x in ms))
                                     if sum(x.get("crew_declarers", 0) for x in ms) else None,
            "first_declare_n": sum(1 for x in ms if x.get("first_declare")),
            "first_declare_hits": sum(1 for x in ms if x.get("first_declare_on_imposter")),
            "first_declare_by_imposter": sum(1 for x in ms if x.get("first_declare_by") == "imposter")}


def compare_md(log: GameLog, no: int, recs: dict, notes: dict) -> str:
    """プロンプトの版どうしを並べたまとめ（compare.md）"""
    m = log.meetings[no]
    sit = log.situation(no)
    imps = [p for p, r in log.roles.items() if r == "imposter"]
    head = [f"# 会議{no} のプロンプト比べ（{log.game_dir}）", "",
            f"- 生存 {len(sit['alive'])} 人（{', '.join(sit['alive'])}）。インポスター：{'・'.join(imps)}",
            f"- 実際の結果：{m.result_text() if m.has_result else '（記録なし）'}", ""]
    head += [f"- {label}：{note}" for label, note in notes.items()]
    dropped = {label: len(rs) - len(usable(rs)) for label, rs in recs.items()}
    if any(dropped.values()):
        head.append("- 接続エラーで数えなかった回：" + "、".join(f"{k} {v} 回" for k, v in dropped.items() if v))
    head.append("")
    recs = {label: usable(rs) for label, rs in recs.items()}

    def f(x, pct=False):
        return "—" if x is None else (f"{x:.0%}" if pct else f"{x:.1f}")
    # 列の名前は英語（意味は docs/glossary.md）
    cols = ["Version", "Runs", "Imposter ejected", "Crew ejected", "No ejection", "Top vote share", "Crew hit rate",
            "Vote spread", "Skips", "Speeches", "Accusations (crew)", "Accusers (crew)", "Inquiries (crew)",
            "Declarers (crew)", "Declaration hit rate", "First declaration hits", "Declarations (imposter)", "Silent crew",
            "Emotion (crew)", "Emotion (imposter)",
            "Admissions (imposter)", "Admitted last seen", "Admitted unreported body", "Admitted fake task", "Task-content talk"]
    rows = []
    for label, rs in recs.items():
        if not rs:
            continue
        a = aggregate(rs)
        rows.append([label, str(a["n"]), str(a["imposter_ejected"]), str(a["crew_ejected"]), str(a["no_ejection"]),
                     f(a["top_share"], True), f(a["crew_hit_rate"], True), f(a["distinct_targets"]), f(a["skips"]),
                     f(a["speeches"]), f(a["crew_suspect_speeches"]), f(a["crew_suspecters"]), f(a["crew_ask_speeches"]),
                     f(a["crew_declarers"]), f(a["crew_declare_hit_rate"], True),
                     f"{a['first_declare_hits']}/{a['first_declare_n']}" if a["first_declare_n"] else "—",
                     f(a["imposter_declare_speeches"]), f(a["crew_silent"]),
                     f(a["crew_feeling_speeches"]), f(a["imposter_feeling_speeches"]),
                     f(a["imposter_admit_speeches"]), f(a["imposter_admit_last_seen"]), f(a["imposter_admit_unreported"]),
                     f(a["imposter_admit_fake_task"]), f(a["task_content_speeches"])])
    table = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(r) + " |" for r in rows]
    note = ["", "数字は 1 回あたりの平均（Runs・ejected の列は回数）。発言の分け方は言葉で拾う粗い数え方（replay_meeting.classify_speech）。"
            "用語の意味は docs/glossary.md：",
            "- Accusations (crew)：クルーが誰かを怪しい・おかしいと言うか、投票先を宣言した発言の数。Accusers はその人数",
            "- Inquiries (crew)：クルーが誰かに説明・確認を求めた発言の数",
            "- Declarers (crew)：「X に投票する」「投票先は X」と言ったクルーの人数。Declaration hit rate：最後に宣言した相手が"
            "インポスターだった割合（全部の回を合わせて）",
            "- First declaration hits：議論で最初に出た宣言（誰が言ったかによらない）の相手がインポスターだった回数／宣言が出た回数",
            "- Declarations (imposter)：インポスターが投票先を宣言した発言の数",
            "- Emotion (crew / imposter)：感情の言葉（怖い・許せない・焦る など）が入った発言の数。本心か演技かは分からない",
            "- Admissions (imposter)：インポスターが自分に不利な事実を口にした発言の数。内訳は、キルの直前（10 秒以内）の時刻を「最後に見た」と言った・"
            "死体を見つけたのに通報しなかったと認めた・タスクのふりをしていたと言った。言葉での粗い数え方なので、中身も見る",
            "- Task-content talk：タスクの名前や中身（「何のタスク？」など）を話題にした発言の数（クルーとインポスター）",
            "", "発言の中身は版ごとのフォルダの summary.md を見る。"]
    return "\n".join(head + table + note) + "\n"


# ──────────────────────────────────────────────
def load_env(env_file: Optional[str]) -> None:
    path = Path(env_file) if env_file else REPO / "scripts" / ".env"
    if path.is_file():
        from dotenv import load_dotenv
        load_dotenv(path)
        keys = [k for k in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY") if os.environ.get(k)]
        print(f"{path} を読みました（API キー: {', '.join(keys) or 'なし'}）")
    elif env_file:
        raise SystemExit(f"{env_file} がない")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="実戦の試合のログから、会議だけをもう一度回す")
    ap.add_argument("game", help="試合のフォルダ（history/ のあるところ）か history/")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--meeting", type=int, default=None, help="何番目の会議を回すか（省略すると 1）")
    g.add_argument("--all-meetings", action="store_true", help="その試合のすべての会議を 1 つずつ回す")
    ap.add_argument("--repeat", type=int, default=1, help="同じ会議を何回回すか（ばらつきを見る）")
    ap.add_argument("--prompts", nargs="+", default=None,
                    help="プロンプトのフォルダ（省略すると brain/prompts）。いくつか並べると、同じ会議を版ごとに交互に回して比べる"
                         "（今の文面は now と書ける）")
    ap.add_argument("--model", default=None, help="モデル名（省略すると試合の main.log に残っているもの）")
    ap.add_argument("--provider", default=None, choices=["openai", "groq", "gemini"])
    ap.add_argument("--temperature", type=float, default=None)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--floor", choices=["free", "qa", "bid"], default="free",
                    help="会議の形。free：自由発言、qa：質疑型（証言 → 質疑 → 総括）、bid：挙手制")
    ap.add_argument("--qa-cycles", type=int, default=3, help="質疑型：質疑のサイクルの最大の数")
    ap.add_argument("--qa-speakers", type=int, default=0, help="質疑型：1 サイクルで話せる人数（0 なら生存者の半数）")
    ap.add_argument("--free-time", type=float, default=120.0, help="議論の時間（秒。本番は 120）")
    ap.add_argument("--max-writers", type=int, default=None,
                    help="同時に発言を作れる人数（省略すると会議サーバーの既定。0 で上限なし＝以前の動き）")
    ap.add_argument("--crew-style", choices=["minimal", "tips"], default="minimal",
                    help="クルーに tips（戦略のヒント）を渡すか")
    ap.add_argument("--imposter-style", choices=["minimal", "tips"], default="minimal",
                    help="インポスターに tips（嘘のつき方のヒント）を渡すか。省略すると渡さない")
    ap.add_argument("--imposter-tips-version", type=int, default=None,
                    help="インポスターの tips の版（省略すると --tips-version と同じ番号）")
    ap.add_argument("--tips-version", type=int, default=None,
                    help="tips の何番の版を使うか（省略すると最新。比べるときは固定する。版 0 は手書きの初期の 6 項目）")
    ap.add_argument("--tips-dir", default=None, help="tips の置き場所（<役職>.json。省略すると brain/tips）")
    ap.add_argument("--no-emergency", action="store_true",
                    help="緊急会議の処理（全員への知らせ・開いた人の理由・クルーの進め方）を入れない（12/23 より前と同じ。比べる用）")
    ap.add_argument("--no-saving", action="store_true",
                    help="費用の節約（記録をターンの初めに渡す・話したい度を聞くときの考える量を減らす）を入れない"
                         "（12/23 より前と同じ。比べる用）")
    ap.add_argument("--fake", action="store_true", help="偽物のモデルで回す（API なし。流れの確認用）")
    ap.add_argument("--env-file", default=None, help="API キーを読む .env（省略すると ../scripts/.env）")
    ap.add_argument("--out", default=None, help="出力のフォルダ（省略すると brain/runs/replay/）")
    ap.add_argument("--resume", default=None, metavar="出力のフォルダ",
                    help="止まった回の続きから回す（前と同じ --meeting・--repeat・--prompts で）。"
                         "replay.json があって接続エラーでない回は回さずに使い、ない回と接続エラーの回だけ回し直す")
    ap.add_argument("--recount", default=None, metavar="出力のフォルダ",
                    help="会議は回さずに、前に回した結果（runs/replay/<…>/）を今の数え方で数え直して summary.md・compare.md を書き直す")
    a = ap.parse_args(argv)
    if a.recount:
        return recount(GameLog(Path(a.game)), Path(a.recount))

    if a.fake:
        os.environ["BRAIN_FAKE"] = "1"
    else:
        load_env(a.env_file)
    import prompt_render  # noqa: PLC0415
    variants = resolve_prompts(a.prompts, prompt_render)
    prompt_render.set_prompts_dir(variants[0][1])
    log = GameLog(Path(a.game))
    if not log.meetings:
        raise SystemExit("この試合には会議がない")
    model = log.model_spec()
    for k, v in (("name", a.model), ("provider", a.provider), ("temperature", a.temperature), ("base_url", a.base_url)):
        if v is not None:
            model[k] = v
    if not a.fake and not model.get("name"):
        raise SystemExit("モデルが分からない（main.log に残っていない）。--model で指定する")
    nos = list(log.meetings) if a.all_meetings else [a.meeting or 1]
    if a.resume and len(nos) > 1:
        raise SystemExit("--resume は会議 1 つずつ（--all-meetings とは一緒に使えない）")
    for no in nos:
        if no not in log.meetings:
            raise SystemExit(f"会議{no} はない（この試合の会議：{', '.join(map(str, log.meetings))}）")
    options = {"floor": a.floor, "free_time": a.free_time, "task_sec": log.task_sec()}
    if a.floor == "qa":
        options.update(qa_cycles=a.qa_cycles, qa_speakers=a.qa_speakers)
    if a.max_writers is not None:
        options["free_max_writers"] = a.max_writers
    if a.no_saving:
        options.update(embed_records=False, bid_effort=None)
    if a.no_emergency:
        options["emergency"] = False
    tips_note = "なし"
    if "tips" in (a.crew_style, a.imposter_style):
        options.update(crew_style=a.crew_style, imposter_style=a.imposter_style, tips_version=a.tips_version,
                       imposter_tips_version=a.imposter_tips_version,
                       tips_dir=str(Path(a.tips_dir).resolve()) if a.tips_dir else None)
        import core  # noqa: PLC0415
        roles = _server().GameOptions(**options).tips_roles()
        _, vers = core.load_tips_file(Path(a.tips_dir) if a.tips_dir else BRAIN / "tips", None, roles)   # ない版ならここで止まる
        tips_note = "・".join(f"{ROLE_JA[r]} " + (f"版 {vers[r]}" if r in roles else "なし") for r in ("crewmate", "imposter"))
    elif a.imposter_tips_version is not None:
        raise SystemExit("--imposter-tips-version は --imposter-style tips と一緒に使う")
    notes = {}
    for label, d in variants:
        prompt_render.set_prompts_dir(d)
        notes[label] = f"{d}（版 {prompt_render.prompts_hash()}" + (f"・質疑型の文 {prompt_render.qa_hash()}" if a.floor == "qa" else "") + "）"
        notes[label] += f"。tips：{tips_note}"
        if a.floor == "qa":
            import qa_floor  # noqa: PLC0415
            qa_floor.warm()     # 書き間違いがあれば、回し始める前にここで止まる
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_root = Path(a.out) if a.out else BRAIN / "runs" / "replay"
    multi = len(variants) > 1
    print(f"試合：{log.game_dir}／モデル：{'偽物' if a.fake else model.get('name')}")
    for label, _ in variants:
        print(f"  プロンプト {label}：{notes[label]}")
    for no in nos:
        mdir = Path(a.resume) if a.resume else out_root / f"{log.label()}_m{no}_{stamp}"
        if a.resume and f"_m{no}_" not in mdir.name:
            raise SystemExit(f"{mdir} は会議{no} の出力ではない（--meeting を前と同じにする）")
        recs = {label: [] for label, _ in variants}
        streak = 0
        # 版ごとに交互に回す（時間帯による API の混み具合の差が、一つの版にかたよらないように）
        for i in range(1, a.repeat + 1):
            for label, d in variants:
                prompt_render.set_prompts_dir(d)
                sub = (mdir / label if multi else mdir) / f"rep{i}"
                done = sub / "replay.json"
                if a.resume and done.is_file():
                    rec = json.loads(done.read_text(encoding="utf-8"))
                    if not is_broken(rec):
                        print(f"── 会議{no} デモ {i}/{a.repeat}" + (f"・{label}" if multi else "") + "：前に回した結果を使う")
                        recs[label].append(rec)
                        continue
                if sub.exists():
                    shutil.rmtree(sub)    # 接続エラーの回の残り（または途中で止まった回）を消して回し直す
                print(f"── 会議{no} デモ {i}/{a.repeat}" + (f"・{label}" if multi else "") + f"（{sub}）")
                rec = run_once(log, no, sub, model, options)
                recs[label].append(rec)
                (sub.parent / "summary.md").write_text(summary_md(log, no, recs[label], notes[label]), encoding="utf-8")
                streak = streak + 1 if is_broken(rec) else 0
                if streak >= BROKEN_STREAK:
                    if multi:
                        (mdir / "compare.md").write_text(compare_md(log, no, recs, notes), encoding="utf-8")
                    print(f"!! 接続エラーの回が {streak} 回続いたので止める（rep{i}・{label} まで）。"
                          "つながるのを確かめてから、続きを回す：")
                    print("   python replay_meeting.py " + " ".join(resume_args(argv, mdir)))
                    return 3
            if multi:
                (mdir / "compare.md").write_text(compare_md(log, no, recs, notes), encoding="utf-8")
        print(f"まとめ：{mdir / ('compare.md' if multi else 'summary.md')}")
    return 0


def resume_args(argv: Optional[list], mdir: Path) -> list[str]:
    """続きを回すときの引数：今回と同じ引数から --resume・--out を除き、--resume <出力のフォルダ> を足す"""
    args = list(sys.argv[1:] if argv is None else argv)
    out, skip = [], False
    for x in args:
        if skip:
            skip = False
            continue
        if x in ("--resume", "--out"):
            skip = True
            continue
        if x.startswith(("--resume=", "--out=")):
            continue
        out.append(x)
    return out + ["--resume", str(mdir)]


def recount(log: GameLog, mdir: Path) -> int:
    """前に回した結果を今の数え方（metrics）で数え直す。replay.json の metrics と、summary.md・compare.md を書き直す。
    役職と実際の会議は、渡した試合のフォルダから読む（replay.json に残っている試合の場所は、回した機械の上の道のりのため）"""
    files = sorted(mdir.glob("rep*/replay.json")) + sorted(mdir.glob("*/rep*/replay.json"))
    if not files:
        raise SystemExit(f"{mdir} に replay.json がない")
    groups: dict = {}
    for f in files:
        rec = json.loads(f.read_text(encoding="utf-8"))
        roles = rec.get("roles") or log.roles
        if set(rec["situation"]["alive"]) - set(roles):
            raise SystemExit(f"{f} の生存者が、渡した試合の役職と合わない（別の試合では？）")
        votes = {p: (v.get("target") if isinstance(v, dict) else v) for p, v in rec["votes"].items()}
        rec["metrics"] = metrics([tuple(x) for x in rec["speeches"]], votes, rec["ejected"], roles, rec["situation"],
                                 own_kills(log, rec["meeting"]))
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        vdir = f.parent.parent
        groups.setdefault(vdir, []).append((int(f.parent.name[3:]), rec))
    no = next(iter(groups.values()))[0][1]["meeting"]
    notes, recs = {}, {}
    for vdir, rs in groups.items():
        rs.sort(key=lambda x: x[0])
        r0 = rs[0][1]
        note = f"{r0['prompts'].get('dir', '?')}（版 {r0['prompts'].get('version', '?')}）"
        label = vdir.name if vdir != mdir else "now"
        notes[label], recs[label] = note, [r for _, r in rs]
        (vdir / "summary.md").write_text(summary_md(log, no, recs[label], note), encoding="utf-8")
        print(f"数え直した：{vdir / 'summary.md'}（{len(rs)} 回）")
    if len(groups) > 1 or mdir not in groups:
        order = sorted(recs, key=lambda k: (k != "now", k))
        (mdir / "compare.md").write_text(compare_md(log, no, {k: recs[k] for k in order}, {k: notes[k] for k in order}),
                                         encoding="utf-8")
        print(f"数え直した：{mdir / 'compare.md'}")
    return 0


def resolve_prompts(given: Optional[list], prompt_render) -> list[tuple[str, Path]]:
    """[(名前, フォルダ)]。now は今の文面（brain/prompts）。名前はフォルダの名前（同じ名前が出たら番号を付ける）"""
    out = []
    for x in given or ["now"]:
        d = Path(prompt_render.DEFAULT_PROMPTS_DIR) if x == "now" else Path(x).resolve()
        if not (d / "meeting").is_dir():
            raise SystemExit(f"{x} はプロンプトのフォルダではない（meeting/ がない）")
        label = "now" if x == "now" or d == Path(prompt_render.DEFAULT_PROMPTS_DIR).resolve() else d.name
        while label in {l for l, _ in out}:
            label += "_"
        out.append((label, d))
    return out


if __name__ == "__main__":
    sys.exit(main())
