"""試合フォルダへの書き出し（P2）。

フォルダの形（run_dir ごとに1試合）:

    <run_dir>/
      agents/<名前>/history.md       本人の行動と目撃の記録（本人だけが読む。会議のエージェントには "/" に見える）
      system/<名前>/history.jsonl    history.md と同じ行を機械で読める形で（エージェントには見せない）
      system/<名前>/intent.jsonl     プランナーが選んだモード（KILL、MISSION など）の移り変わり（見せない）
      system/<名前>/plans.jsonl      プランナーの判断ごとの記録（モード、狙う相手、理由、短期の計画、LLM か規則か）
      system/<名前>/track.jsonl      観測ごとの位置・部屋・見えている人・死体・attack_ready など（見せない）
      system/<名前>/events.jsonl     観測に入っていたイベントの元の文（手を加えずに残す。調査用）
      system/<名前>/modules.jsonl    各モジュールの判断（memory.add_module_entry を写し取ったもの。キルの実行・見送りなど）
      system/server_log.jsonl        Minecraft サーバーの出力（通報・投票・勝利のメッセージの形を確かめるため）
      system/truth.jsonl             全員分の記録を1本にしたもの（神の視点）
      system/truth.md                truth.jsonl を tick 順に並べた表と、キルの一覧（finalize で作る）
      system/meta.json               役職など

history.md は1行ずつ追記して毎回 flush するので、試合が途中で止まってもそこまでは残る。
試合のループは1スレッドだが、念のため書き込みはロックで守る。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .rooms import distance



# history.md は「tick | 場所 | 種類 | 内容」の表。種類は日本語の決まった言葉なので grep で絞り込める（例：`grep "| キル |"`）
HISTORY_HEADER = "| tick | 場所 | 種類 | 内容 |\n|---|---|---|---|\n"

KIND_LABELS = {
    "start": "スタート", "move": "移動", "teleport": "テレポート",
    "seen": "目撃", "lost": "見失った",
    "mission_start": "タスク開始", "mission_done": "タスク完了", "mission_stop": "タスク中断",
    "fake_mission_start": "タスクのふり", "fake_mission_end": "タスクのふり終了",
    "corpse": "死体", "kill": "キル", "kill_shared": "キル（共同）", "kill_late": "キル",
    "kill_confirmed": "とどめの確定", "kill_confirmed_other": "とどめの確定",
    "self_dead": "死亡", "self_ejected": "追放", "death_notice": "死亡の知らせ",
    "report": "通報", "report_notice": "通報の知らせ", "meeting_start": "会議開始", "meeting_end": "会議終了",
    "vote_result": "投票の結果", "vote_result_fix": "投票の結果（訂正）",
    "followed": "尾行", "together": "同行", "fake_tasks": "偽タスク", "roles": "配役",
}


def _cell(v: Any) -> str:
    return str(v).replace("|", "｜") if v not in (None, "") else "-"


def history_row(tick: int, place: Optional[str], kind: str, text: str) -> str:
    return f"| {int(tick)} | {_cell(place)} | {_cell(KIND_LABELS.get(kind, kind))} | {_cell(text)} |\n"


class RunHistory:
    def __init__(self, run_dir: str | Path, roles: Dict[str, str]):
        """roles: {名前: "crewmate" | "imposter"}"""
        self.run_dir = Path(run_dir)
        self.roles = dict(roles)
        self._lock = threading.Lock()
        for name in self.roles:
            self.agent_dir(name).mkdir(parents=True, exist_ok=True)
            self.system_dir(name).mkdir(parents=True, exist_ok=True)
            hist = self.agent_dir(name) / "history.md"
            if not hist.exists() or hist.stat().st_size == 0:
                hist.write_text(HISTORY_HEADER, encoding="utf-8")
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
        """本人の history.md に1行（表の1行）足し、同じ内容を system 側の jsonl にも残す。"""
        one_line = " ".join(str(text).split())
        rec = {"tick": int(tick), "observer": name, "role": self.roles.get(name),
               "kind": kind, "place": place, "text": one_line, "data": data or {}}
        with self._lock:
            path = self.agent_dir(name) / "history.md"
            if not path.exists() or path.stat().st_size == 0:  # 試合の始めに名前の分からなかった人
                path.parent.mkdir(parents=True, exist_ok=True)
                self._append(path, HISTORY_HEADER)
            self._append(path, history_row(tick, place, kind, one_line))
            self._append_json(self.system_dir(name) / "history.jsonl", rec)
            self._append_json(self.system_dir() / "truth.jsonl", rec)

    def write_system(self, tick: int, kind: str, text: str, data: Optional[Dict[str, Any]] = None) -> None:
        """誰の history.md にも書かず、truth.jsonl にだけ残す記録（例：犯人の決まらなかったキル）。"""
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
