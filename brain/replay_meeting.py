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
    python replay_meeting.py <試合> --meeting 1 --fake --free-time 5              # 偽物のモデルで流れだけ確かめる（API なし）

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

割り切り：デモの会議の結果は、そのあとの試合には反映しない。前の会議は実際に起きたものを使う
（デモで回した結果をつなげて次の会議を回すことはしない）。探索中の動きは実戦のログのまま。
前の会議で各エージェントが考えたこと（ターンの中のやりとり）は引き継がない（発言と結果は /meetings.log で読める）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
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
                                          body=psit["body"], chat=[ms.ChatLine(speaker=w, message=x)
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
        while True:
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
        rec = {"game": str(log.game_dir), "meeting": no, "run_id": run_id, "model": model, "options": options,
               "prompts": json.loads((out / "system" / "brain" / "prompts.json").read_text(encoding="utf-8")),
               "situation": sit, "end_reason": reason, "elapsed_sec": round(time.time() - t0, 1),
               "speeches": speeches, "votes": votes, "ejected": ejected, "ejected_role": role,
               "result": result.result_text(),
               "metrics": metrics(speeches, {p: v["target"] for p, v in votes.items()}, ejected, log.roles, sit)}
        usage = out / "system" / "brain" / "usage.json"
        if usage.is_file():
            rec["usage"] = json.loads(usage.read_text(encoding="utf-8"))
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
# 疑いを言った発言の目印（ほかのプレイヤーの名前と一緒に出たら数える）。言葉で拾うだけの粗い数え方
SUSPECT_WORDS = ("怪し", "疑", "投票する", "投票します", "投票しよう", "投票したい", "票を入れ", "に入れる", "に入れます",
                 "インポスターだと思", "インポスターかも", "インポスターの可能性")


def suspect_speech(who: str, text: str, names: list) -> bool:
    return any(w in text for w in SUSPECT_WORDS) and any(n != who and n in text for n in names)


def metrics(speeches: list, votes: dict, ejected: Optional[str], roles: dict, sit: dict) -> dict:
    """1 回の会議の数字。
    名前を出した発言：ほかのプレイヤーの名前が 1 つでも入っている発言の数
    疑いを言った発言：SUSPECT_WORDS のどれかと、ほかのプレイヤーの名前が入っている発言の数（クルーの分も別に数える）"""
    names = list(roles)
    mention = sum(1 for w, t in speeches if any(n != w and n in t for n in names))
    suspect = [w for w, t in speeches if suspect_speech(w, t, names)]
    alive = sit.get("alive") or list({*votes, *(w for w, _ in speeches)})
    crew_alive = [p for p in alive if roles.get(p) == "crewmate"]
    crew_spoke = {w for w, _ in speeches if roles.get(w) == "crewmate"}
    targets = Counter(votes.values())
    n = len(votes)
    crew = [p for p in votes if roles.get(p) == "crewmate"]
    crew_hit = sum(1 for p in crew if roles.get(votes[p]) == "imposter")
    return {
        "speeches": len(speeches),
        "speakers": len({w for w, _ in speeches}),
        "mention_speeches": mention,
        "suspect_speeches": len(suspect),
        "crew_suspect_speeches": sum(1 for w in suspect if roles.get(w) == "crewmate"),
        "crew_suspecters": len({w for w in suspect if roles.get(w) == "crewmate"}),
        "crew_silent": len([p for p in crew_alive if p not in crew_spoke]),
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
    m = log.meetings[no]
    sit = log.situation(no)
    real = metrics(m.speeches, m.votes, m.ejected, log.roles, sit) if m.votes or m.speeches else None
    imps = [p for p, r in log.roles.items() if r == "imposter"]
    head = [f"# 会議{no} のデモ（{log.game_dir}）", "",
            f"- 生存 {len(sit['alive'])} 人（{', '.join(sit['alive'])}）。インポスター：{'・'.join(imps)}",
            f"- 死亡：{', '.join(sit['dead']) or 'なし'}。追放済み：{', '.join(sit['ejected']) or 'なし'}",
            f"- 通報：{sit['reporter'] or '?'}" + (f"（{sit['body']} の死体）" if sit["body"] else "（緊急会議）"),
            f"- プロンプト：{prompts_note}", ""]
    cols = ["", "発言", "疑いを言った発言（うちクルー）", "黙っていたクルー", "投票先の数", "1位の割合", "スキップ",
            "クルー→インポスター", "追放"]
    rows = []

    def row(name, x):
        if x is None:
            return [name] + ["—"] * (len(cols) - 1)
        ej = f"{x['ejected']}（{ROLE_JA.get(x['ejected_role'], '?')}）" if x["ejected"] else "なし"
        return [name, str(x["speeches"]), f"{x.get('suspect_speeches', '—')}（{x.get('crew_suspect_speeches', '—')}）",
                str(x.get("crew_silent", "—")), str(x["distinct_targets"]),
                f"{x['top_share']:.0%}" if x["top_share"] is not None else "—", str(x["skips"]),
                x["crew_votes_on_imposters"], ej]
    rows.append(row("実際", real))
    for i, r in enumerate(recs, 1):
        rows.append(row(f"デモ {i}", r["metrics"]))
    table = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(r) + " |" for r in rows]
    agg = []
    if len(recs) > 1:
        ms = [r["metrics"] for r in recs]
        hit = [x["crew_hit_rate"] for x in ms if x["crew_hit_rate"] is not None]
        agg = ["", f"デモ {len(recs)} 回：インポスターが追放 {sum(x['imposter_ejected'] for x in ms)} 回、"
                   f"クルーが追放 {sum(1 for x in ms if x['ejected'] and not x['imposter_ejected'])} 回、"
                   f"追放なし {sum(1 for x in ms if not x['ejected'])} 回。"
                   f"投票先の数の平均 {sum(x['distinct_targets'] for x in ms) / len(ms):.1f}、"
                   f"クルーの票がインポスターに入った割合の平均 {sum(hit) / len(hit):.0%}" if hit else ""]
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
            "crew_suspecters": mean("crew_suspecters"), "crew_silent": mean("crew_silent")}


def compare_md(log: GameLog, no: int, recs: dict, notes: dict) -> str:
    """プロンプトの版どうしを並べたまとめ（compare.md）"""
    m = log.meetings[no]
    sit = log.situation(no)
    imps = [p for p, r in log.roles.items() if r == "imposter"]
    head = [f"# 会議{no} のプロンプト比べ（{log.game_dir}）", "",
            f"- 生存 {len(sit['alive'])} 人（{', '.join(sit['alive'])}）。インポスター：{'・'.join(imps)}",
            f"- 実際の結果：{m.result_text() if m.has_result else '（記録なし）'}", ""]
    head += [f"- {label}：{note}" for label, note in notes.items()] + [""]

    def f(x, pct=False):
        return "—" if x is None else (f"{x:.0%}" if pct else f"{x:.1f}")
    cols = ["版", "回数", "インポスター追放", "クルー追放", "追放なし", "1位の割合", "クルー→インポスター",
            "投票先の数", "スキップ", "発言", "疑いを言ったクルーの発言", "疑いを言ったクルー（人）", "黙っていたクルー（人）"]
    rows = []
    for label, rs in recs.items():
        if not rs:
            continue
        a = aggregate(rs)
        rows.append([label, str(a["n"]), str(a["imposter_ejected"]), str(a["crew_ejected"]), str(a["no_ejection"]),
                     f(a["top_share"], True), f(a["crew_hit_rate"], True), f(a["distinct_targets"]), f(a["skips"]),
                     f(a["speeches"]), f(a["crew_suspect_speeches"]), f(a["crew_suspecters"]), f(a["crew_silent"])])
    table = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(r) + " |" for r in rows]
    note = ["", "数字は平均（回数の列と追放の列は回数）。「疑いを言った」は言葉で拾う粗い数え方（replay_meeting.SUSPECT_WORDS）。",
            "発言の中身は版ごとのフォルダの summary.md を見る。"]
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
    ap.add_argument("--free-time", type=float, default=120.0, help="議論の時間（秒。本番は 120）")
    ap.add_argument("--fake", action="store_true", help="偽物のモデルで回す（API なし。流れの確認用）")
    ap.add_argument("--env-file", default=None, help="API キーを読む .env（省略すると ../scripts/.env）")
    ap.add_argument("--out", default=None, help="出力のフォルダ（省略すると brain/runs/replay/）")
    a = ap.parse_args(argv)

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
    for no in nos:
        if no not in log.meetings:
            raise SystemExit(f"会議{no} はない（この試合の会議：{', '.join(map(str, log.meetings))}）")
    options = {"floor": "free", "free_time": a.free_time}
    notes = {}
    for label, d in variants:
        prompt_render.set_prompts_dir(d)
        notes[label] = f"{d}（版 {prompt_render.prompts_hash()}）"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_root = Path(a.out) if a.out else BRAIN / "runs" / "replay"
    multi = len(variants) > 1
    print(f"試合：{log.game_dir}／モデル：{'偽物' if a.fake else model.get('name')}")
    for label, _ in variants:
        print(f"  プロンプト {label}：{notes[label]}")
    for no in nos:
        mdir = out_root / f"{log.label()}_m{no}_{stamp}"
        recs = {label: [] for label, _ in variants}
        # 版ごとに交互に回す（時間帯による API の混み具合の差が、一つの版にかたよらないように）
        for i in range(1, a.repeat + 1):
            for label, d in variants:
                prompt_render.set_prompts_dir(d)
                sub = (mdir / label if multi else mdir) / f"rep{i}"
                print(f"── 会議{no} デモ {i}/{a.repeat}" + (f"・{label}" if multi else "") + f"（{sub}）")
                recs[label].append(run_once(log, no, sub, model, options))
                (sub.parent / "summary.md").write_text(summary_md(log, no, recs[label], notes[label]), encoding="utf-8")
            if multi:
                (mdir / "compare.md").write_text(compare_md(log, no, recs, notes), encoding="utf-8")
        print(f"まとめ：{mdir / ('compare.md' if multi else 'summary.md')}")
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
