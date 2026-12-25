"""試合フォルダへの書き出し（P2）。

フォルダの形（run_dir ごとに1試合）:

    <run_dir>/
      agents/<名前>/history.log      本人の行動と目撃の記録（本人だけが読む。会議のエージェントには "/" に見える。1行1件）
      system/<名前>/history.jsonl    history.log の元の行を機械で読める形で（エージェントには見せない）
      system/<名前>/intent.jsonl     プランナーが選んだモード（KILL、MISSION など）の移り変わり（見せない）
      system/<名前>/plans.jsonl      プランナーの判断ごとの記録（モード、狙う相手、理由、短期の計画、LLM か規則か）
      system/<名前>/track.jsonl      観測ごとの位置・部屋・見えている人・死体・attack_ready など（見せない）
      system/<名前>/events.jsonl     観測に入っていたイベントの元の文（手を加えずに残す。調査用）
      system/<名前>/modules.jsonl    各モジュールの判断（memory.add_module_entry を写し取ったもの。キルの実行・見送りなど）
      system/server_log.jsonl        Minecraft サーバーの出力（通報・投票・勝利のメッセージの形を確かめるため）
      system/truth.jsonl             全員分の記録を1本にしたもの（神の視点）
      system/truth.md                truth.jsonl を tick 順に並べた表と、キルの一覧（finalize で作る）
      system/meta.json               役職など

history.log は行が増えるたびに history.jsonl の行から作り直し、一時ファイルから置き換える（読みかけの途中の形を
見せない）。試合が途中で止まってもそこまでは残る。history.log では、同じ人の「目撃」と「見失った」を
「いつからいつまで見えていたか」の1行にまとめる（render_history）。history.jsonl と truth.jsonl は元の行のまま。
試合のループは1スレッドだが、念のため書き込みはロックで守る。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .rooms import distance



# history.log は1行1件のテキスト：「tick [場所] 種類：内容」。種類は日本語の決まった言葉なので grep で絞り込める
# （例：`grep " キル："`）。見出しの行はない
from ..trust_store import HISTORY_FILE  # noqa: E402

KIND_LABELS = {
    "start": "スタート", "move": "移動", "teleport": "テレポート",
    "seen": "目撃", "lost": "見失った",
    "mission_start": "タスク開始", "mission_done": "タスク完了", "mission_stop": "タスク中断",
    "fake_mission_start": "タスクのふり", "fake_mission_end": "タスクのふり終了",
    "corpse": "死体", "kill": "キル", "kill_shared": "キル（共同）", "kill_late": "キル", "own_body": "自分のキルの死体",
    "kill_witness": "キルの目撃", "kill_near": "キルの直後",
    "kill_confirmed": "とどめの確定", "kill_confirmed_other": "とどめの確定",
    "self_dead": "死亡", "self_ejected": "追放", "death_notice": "死亡の知らせ",
    "report": "通報", "report_notice": "通報の知らせ", "meeting_start": "会議開始", "meeting_end": "会議終了",
    "vote_result": "投票の結果", "vote_result_fix": "投票の結果（訂正）",
    "followed": "尾行", "together": "同行", "fake_tasks": "偽タスク", "roles": "配役",
}


def history_row(tick: Any, place: Optional[str], kind: str, text: str) -> str:
    """history.log の1行：「tick [場所] 種類：内容」（場所がなければ「tick 種類：内容」）"""
    t = tick if isinstance(tick, str) else int(tick)
    where = f" [{place}]" if place not in (None, "", "-") else ""
    body = " ".join(str(text).split())
    return f"{t}{where} {KIND_LABELS.get(kind, kind)}：{body}\n"


# 「見えていた人が見えなくなった」ことだけを残す行（history.log の行にはしない。目撃の行の終わりの tick に使う）
SEEN_END = "seen_end"


def _lost_tail(r: Dict[str, Any], seen_label: Optional[str]) -> str:
    """見失った行から、目撃の行の後ろに足す一言（名前を除いた部分）"""
    d = r.get("data") or {}
    text = str(r.get("text", ""))
    n = d.get("player")
    if n and text.startswith(f"{n} が "):           # 「X が A から B の方へ移動していった」
        return text[len(n) + 3:].split(" から ", 1)[-1] if " から " in text else text[len(n) + 3:]
    if n and text.startswith(f"{n} は "):           # 「X は B でしばらくその場にとどまっていた」
        return text[len(n) + 3:]
    last = d.get("last_room")
    return f"最後に見たのは {last}" if last and seen_label and last != seen_label else ""


FLICKER_TICKS = 60   # 同じ場所の同じ人が、見えなくなってからこの時間（3 秒）以内にまた見えたら、同じ目撃の続きにする


def render_history(recs: List[Dict[str, Any]], flicker_ticks: int = FLICKER_TICKS) -> str:
    """history.jsonl の行から history.log を作る。
    同じ人の「目撃」（または、部屋に入った行の「〜がいた」）と、その人の「見失った」を1行にまとめ、
    tick の列を「見えはじめ〜最後に見えた」にする。まだ見えている人は「見えはじめ〜」。
    見失った行に対応する目撃がないとき（記録の始まる前から見えていたなど）は、見失った行をそのまま残す。"""
    out: List[Dict[str, Any]] = []
    open_: Dict[str, Dict[str, Any]] = {}          # 名前 → まだ閉じていない目撃（out の要素）
    closed: Dict[str, Dict[str, Any]] = {}         # 名前 → いちばん最近に閉じた目撃（見え隠れをつなぐ用）

    def close(n: str, end: Any, tail: str = "") -> bool:
        row = open_.pop(n, None)
        if row is None:
            return False
        row["people"][n] = (end, tail)
        closed[n] = row
        return True

    for r in recs:
        kind, d = r.get("kind"), r.get("data") or {}
        if kind == SEEN_END:
            close(str(d.get("player")), d.get("last_tick", r.get("tick")))
            continue
        if kind == "lost":
            names = [d["player"]] if d.get("player") else list(d.get("players") or [])
            last_ticks = d.get("last_ticks") or {}
            rest = []
            for n in names:
                row = open_.get(n)
                end = d.get("last_tick") if d.get("player") else last_ticks.get(n, r.get("tick"))
                if row is None or not close(n, end, _lost_tail(r, row.get("label"))):
                    rest.append(n)
            if rest:                                # 対応する目撃がない人は、元の行を残す
                out.append({"rec": r, "people": None})
            continue
        row = {"rec": r, "people": None}
        names = d.get("players") if kind == "seen" else d.get("present")
        if kind == "seen" and names and len(names) == 1 and flicker_ticks > 0:
            n, prev = names[0], closed.get(names[0])
            pv = prev["people"].get(n) if prev else None
            if (prev is not None and n not in open_ and prev["rec"].get("kind") == "seen"
                    and len(prev["people"]) == 1 and prev.get("label") == d.get("room")
                    and pv and pv[0] is not None and int(r.get("tick", 0)) - int(pv[0]) <= flicker_ticks):
                prev["people"][n] = None           # 少し見えなくなっただけ。前の目撃の続きにする
                open_[n] = prev
                continue
        if names:
            row["people"] = {}
            row["label"] = d.get("room") if kind == "seen" else None
            for n in names:
                if n in open_:                      # 前の目撃が閉じていなかった（ふつうは起きない）
                    close(n, None)
                row["people"][n] = None
                open_[n] = row
        out.append(row)

    lines: List[str] = []
    for row in out:
        r = row["rec"]
        tick, place, kind, text = r.get("tick"), r.get("place"), r.get("kind"), str(r.get("text", ""))
        ppl = row["people"]
        if not ppl:
            lines.append(history_row(tick, place, kind, text))
            continue
        groups: Dict[tuple, List[str]] = {}
        for n, v in ppl.items():
            groups.setdefault(v if v is not None else (None, ""), []).append(n)
        if kind == "seen":
            label = row.get("label") or place
            for (end, tail), names in groups.items():
                t = f"{tick}〜{end}" if end is not None and int(end) > int(tick) else (
                    f"{tick}" if end is not None else f"{tick}〜")
                who = " と ".join(sorted(names))
                body = f"{label} で {who} を見た" if text.startswith(f"{label} で ") else f"{label} にいる {who} を見た"
                if end is None:
                    body += "（まだ見えている）"
                elif tail:
                    body += f"。{tail}"
                lines.append(history_row(t, place, kind, body))
        else:                                       # 部屋に入った・スタートの行：「〜がいた」の後ろに見えていた間を足す
            parts = []
            for (end, tail), names in groups.items():
                who = "" if len(groups) == 1 else " と ".join(sorted(names)) + " は "
                seg = (f"{who}まだ見えている" if end is None else
                       f"{who}すぐ見えなくなった" if int(end) <= int(tick) else f"{who}{end} まで見えていた")
                parts.append(seg + (f"。{tail}" if tail else ""))
            lines.append(history_row(tick, place, kind, f"{text}（{'／'.join(parts)}）"))
    return "".join(lines)


class RunHistory:
    def __init__(self, run_dir: str | Path, roles: Dict[str, str]):
        """roles: {名前: "crewmate" | "imposter"}"""
        self.run_dir = Path(run_dir)
        self.roles = dict(roles)
        self._lock = threading.Lock()
        self._recs: Dict[str, List[Dict[str, Any]]] = {}   # 名前 → history.jsonl の行（history.log を作り直す元）
        for name in self.roles:
            self.agent_dir(name).mkdir(parents=True, exist_ok=True)
            self.system_dir(name).mkdir(parents=True, exist_ok=True)
            self._recs[name] = self.read_jsonl(self.system_dir(name) / "history.jsonl")
            hist = self.agent_dir(name) / HISTORY_FILE
            if not hist.exists():
                hist.write_text(render_history(self._recs[name]), encoding="utf-8")
        meta = self.run_dir / "system" / "meta.json"
        if not meta.exists():
            meta.write_text(json.dumps(
                {"roles": self.roles, "created": time.strftime("%Y-%m-%d %H:%M:%S")},
                ensure_ascii=False, indent=2), encoding="utf-8")

    # ── 置き場所 ─────────────────────────────────────────────
    def agent_dir(self, name: str) -> Path:
        return self.run_dir / "agents" / name

    def system_dir(self, name: Optional[str] = None) -> Path:
        return self.run_dir / "system" / name if name else self.run_dir / "system"

    # ── 書き込み ─────────────────────────────────────────────
    def write_line(self, name: str, tick: int, kind: str, text: str,
                   data: Optional[Dict[str, Any]] = None, place: Optional[str] = None) -> None:
        """本人の記録に1行足す（system 側の jsonl に残し、history.log を作り直す）。"""
        one_line = " ".join(str(text).split())
        rec = {"tick": int(tick), "observer": name, "role": self.roles.get(name),
               "kind": kind, "place": place, "text": one_line, "data": data or {}}
        with self._lock:
            path = self.agent_dir(name) / HISTORY_FILE
            recs = self._recs.setdefault(name, [])          # 試合の始めに名前の分からなかった人も
            recs.append(rec)
            self._replace(path, render_history(recs))
            self._append_json(self.system_dir(name) / "history.jsonl", rec)
            self._append_json(self.system_dir() / "truth.jsonl", rec)

    def write_system(self, tick: int, kind: str, text: str, data: Optional[Dict[str, Any]] = None) -> None:
        """誰の history.log にも書かず、truth.jsonl にだけ残す記録（例：犯人の決まらなかったキル）。"""
        rec = {"tick": int(tick), "observer": "(system)", "role": None, "kind": kind,
               "text": " ".join(str(text).split()), "data": data or {}}
        with self._lock:
            self._append_json(self.system_dir() / "truth.jsonl", rec)

    def write_intent(self, name: str, tick: int, mode: str, detail: str = "") -> None:
        with self._lock:
            self._append_json(self.system_dir(name) / "intent.jsonl",
                              {"tick": int(tick), "mode": mode, "detail": detail})

    def write_plan(self, name: str, rec: Dict[str, Any]) -> None:
        with self._lock:
            self._append_json(self.system_dir(name) / "plans.jsonl", rec)

    def write_module(self, name: str, module: str, entry: Dict[str, Any]) -> None:
        with self._lock:
            self._append_json(self.system_dir(name) / "modules.jsonl", {"module": module, **entry})

    def write_events(self, name: str, tick: int, events: List[Any]) -> None:
        with self._lock:
            for e in events:
                self._append_json(self.system_dir(name) / "events.jsonl", {"tick": int(tick), "event": e})

    def write_server(self, tick: int, lines: List[str]) -> None:
        with self._lock:
            for line in lines:
                self._append_json(self.system_dir() / "server_log.jsonl", {"tick": int(tick), "line": str(line).rstrip()})

    def write_track(self, name: str, rec: Dict[str, Any]) -> None:
        with self._lock:
            self._append_json(self.system_dir(name) / "track.jsonl", rec)

    @staticmethod
    def _append(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)  # 役職の表にない名前でも書けるように
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
            f.flush()

    @staticmethod
    def _replace(path: Path, text: str) -> None:
        """一時ファイルに書いてから置き換える（読む側が書きかけの途中を見ないように）"""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
        os.replace(tmp, path)

    def _append_json(self, path: Path, rec: Dict[str, Any]) -> None:
        self._append(path, json.dumps(rec, ensure_ascii=False, default=_jsonable) + "\n")

    # ── 読み出し ─────────────────────────────────────────────
    def read_jsonl(self, path: Path) -> List[Dict[str, Any]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def truth_records(self) -> List[Dict[str, Any]]:
        return sorted(self.read_jsonl(self.system_dir() / "truth.jsonl"), key=lambda r: r["tick"])

    # ── 試合の終わり ──────────────────────────────────────────
    def finalize(self, witness_window_ticks: int = 10, cooldown_ticks: int = 3600, cooldown_tol_ticks: int = 200) -> Path:
        """truth.md を作る。

        キルは被害者ごとに1行にまとめる（その場で決めた犯人・2人で襲った・あとでキルの待ち時間から確定した、を合わせる）。
        「CT」の列は、キルのあと cooldown_ticks 以内に atk_ready が 1→0 になったインポスター（track から）。
        その場で決めた犯人と CT が合っているかで、判定の答え合わせができる。
        目撃者は、そのとき犯人か被害者を視界に入れていた人（track から）。
        """
        with self._lock:
            recs = self.truth_records()
            names = sorted({*self.roles, *(p.name for p in self.system_dir().iterdir() if p.is_dir())})
            tracks = {n: self.read_jsonl(self.system_dir(n) / "track.jsonl") for n in names}
            deaths = [r for r in recs if r["kind"] == "self_dead"]
            drops = {n: _atk_drops(tracks.get(n, [])) for n in names if self.roles.get(n) == "imposter"}

            kills: Dict[str, Dict[str, Any]] = {}  # 被害者 → まとめた記録
            order: List[str] = []

            def entry(victim: str, tick: int) -> Dict[str, Any]:
                if victim not in kills:
                    kills[victim] = {"tick": tick, "killer": None, "attackers": [], "place": "", "evidence": None,
                                     "late": None}
                    order.append(victim)
                return kills[victim]

            for r in recs:
                d = r.get("data", {}) or {}
                if r["kind"] == "kill":
                    victim = d.get("victim")
                    if not victim:
                        # 犯人から被害者が見えていなかったときは、同じころにゴーストになった人を被害者とする
                        near = [x for x in deaths if abs(x["tick"] - r["tick"]) <= witness_window_ticks]
                        victim = near[0]["observer"] + "（死亡の記録から）" if len(near) == 1 else f"不明@{r['tick']}"
                    e = entry(victim, d.get("kill_tick") or r["tick"])
                    e.update(killer=r["observer"], place=d.get("place", ""), evidence=d.get("evidence"))
                elif r["kind"] == "kill_shared":
                    e = entry(d.get("victim") or f"不明@{r['tick']}", d.get("kill_tick") or r["tick"])
                    e["attackers"].append(r["observer"])
                    e["place"] = e["place"] or d.get("place", "")
                    e["evidence"] = e["evidence"] or "shared"
                elif r["kind"] == "kill_unresolved":
                    e = entry(d.get("victim") or f"不明@{r['tick']}", d.get("kill_tick") or r["tick"])
                    e["place"] = e["place"] or d.get("place") or ""
                    e["evidence"] = e["evidence"] or d.get("evidence") or "unresolved"
                elif r["kind"] == "kill_resolved":
                    e = entry(d.get("victim") or f"不明@{r['tick']}", d.get("kill_tick", r["tick"]))
                    e["killer"], e["late"] = d.get("killer"), d.get("evidence")

            lines = ["# 正解の時系列（エージェントには見せない）", ""]
            lines.append("役職: " + "、".join(f"{n}（{_ROLE_JA.get(r, r)}）" for n, r in self.roles.items()))
            lines.append("")
            if kills:
                lines += ["## キル", "",
                          "| tick | 犯人 | 被害者 | 場所 | 決め手 | CT（キル後に atk_ready が 1→0） | 目撃者（track から） |",
                          "|---|---|---|---|---|---|---|"]
                for victim in order:
                    e = kills[victim]
                    t = e["tick"]
                    if e["killer"]:
                        killer = e["killer"]
                    elif e["attackers"]:
                        killer = " と ".join(sorted(e["attackers"])) + "（とどめ不明）"
                    else:
                        killer = "不明"
                    how = _EVIDENCE_JA.get(e["evidence"], e["evidence"] or "")
                    if e["late"]:
                        how += f" → {_EVIDENCE_JA.get(e['late'], e['late'])}で確定"
                    ct = [n for n, ds in drops.items() if any(t - 40 <= x <= t + cooldown_ticks + cooldown_tol_ticks for x in ds)]
                    seers = witnesses(tracks, e["killer"] or "不明", victim.split("（")[0], t, witness_window_ticks)
                    lines.append(f"| {t} | {killer} | {victim} | {e['place']} | {how} | "
                                 f"{'、'.join(ct) if ct else '-'} | {'、'.join(seers) if seers else 'なし'} |")
                lines.append("")
            lines += ["## 全員の記録（tick 順）", "", "| tick | 記録した人 | 種類 | 内容 |", "|---|---|---|---|"]
            for r in recs:
                lines.append(f"| {r['tick']} | {r['observer']} | {r['kind']} | {r['text']} |")
            out = self.system_dir() / "truth.md"
            out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out


def _atk_drops(track: List[Dict[str, Any]]) -> List[int]:
    """track.jsonl から、attack_ready が True → False になった tick を集める。"""
    out, prev = [], None
    for r in track:
        a = r.get("attack_ready")
        if a is None:
            continue
        if prev is True and a is False:
            out.append(r["tick"])
        prev = a
    return out


_ROLE_JA = {"crewmate": "クルー", "imposter": "インポスター"}
_EVIDENCE_JA = {
    "kill_decision": "キルの実行を決めていた",
    "kill_target": "被害者を狙っていた",
    "plan_target": "プランナーが被害者を狙っていた",
    "nearest": "被害者のすぐ近くにいた唯一のインポスター",
    "unresolved": "決め手なし",
    "shared": "2人とも襲った",
    "cooldown_drop": "キルの待ち時間が始まった（atk_ready 1→0）",
    "cooldown_up": "キルのちょうど 3600 tick 後に待ち時間が明けた",
}


def witnesses(tracks: Dict[str, List[Dict[str, Any]]], killer: str, victim: Optional[str],
              tick: int, window: int) -> List[str]:
    """tick の前後 window の間に、犯人か被害者を in_sight で見ていた人（犯人と被害者は除く）。"""
    targets = ({killer} if killer and killer != "不明" else set()) | ({victim} if victim else set())
    seen: List[str] = []
    for name, recs in tracks.items():
        if name in targets:
            continue
        for r in recs:
            if abs(r.get("tick", -10**9) - tick) <= window and targets & set(r.get("visible", [])):
                seen.append(name)
                break
    return sorted(seen)


def nearest(name_pos: Iterable[tuple], pos) -> Optional[str]:
    best, best_d = None, None
    for n, p in name_pos:
        if p is None:
            continue
        d = distance(p, pos)
        if best_d is None or d < best_d:
            best, best_d = n, d
    return best


def _jsonable(o: Any) -> Any:
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)
