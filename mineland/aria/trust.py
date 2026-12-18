"""探索中の信頼度の更新（各エージェントが、ほかの全員それぞれをどれくらい信頼しているか。0〜100）。

記録係が書いた本人の記録（system/<名前>/history.jsonl）を見張り、人を見た・死体を見た・死亡を知らされた
などの行が増えたら、その人の LLM に「前の信頼度」と「増えた記録」を渡して、全員分の信頼度を出し直させる。
LLM は裏のスレッドで呼ぶので、ゲームは止めない（--realtime でも待たない）。同じ人は interval_ticks に1回まで。

書く先と形は mineland/aria/trust_store.py（会議サーバーと同じ）。
会議の間は更新しない（会議の信頼度は会議サーバーが、会議の始め・発言・投票のときに書く）。

インポスターにとっての信頼度は「その人が自分たちにとって安全か（自分たちを疑っていなさそうか）」。
相方は初めから 100。
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from . import trust_store
from .recorder.store import KIND_LABELS

# この種類の行が増えたら見直す（移動やタスクの開始だけでは見直さない）
TRIGGER_KINDS = {"seen", "lost", "corpse", "kill", "kill_shared", "kill_late", "death_notice", "report_notice",
                 "report", "vote_result", "vote_result_fix", "self_dead"}
MAX_ROWS = 40   # 1回に渡す記録の行の上限（新しいものから）


def system_prompt(name: str, role: str, mate: str = "") -> str:
    if role == "imposter":
        who = (f"あなたは Among Us のインポスター {name}（相方は {mate}）。"
               "ここでの信頼度は、その人が自分たちにとって安全か（自分たちを疑っていなさそうか、"
               "自分たちの怪しい行動を見ていないか）を表す。相方は 100 のままにする。")
    else:
        who = (f"あなたは Among Us のクルー {name}。8人中2人がインポスターだが、誰かは知らない。"
               "ここでの信頼度は、その人がクルー（味方）だとどれくらい信じられるかを表す。")
    return (who + "自分の行動と目撃の記録が増えたので、ほかのプレイヤーそれぞれへの信頼度を見直す。"
            + trust_store.TRUST_RULE +
            ' JSON だけを返す：{"trust": {"名前": 整数, ...}, "reasons": {"名前": "理由", ...}}')


def user_prompt(prev: Dict[str, int], rows: List[dict], targets: Sequence[str], tick: int) -> str:
    table = ["| tick | 場所 | 種類 | 内容 |", "|---|---|---|---|"]
    rows = [r for r in rows if r.get("kind") != "seen_end"]   # 目撃の終わりの印（history.md の行にもしない）
    for r in rows[-MAX_ROWS:]:
        text = str(r.get("text", "")).replace("|", "｜")
        table.append(f"| {r.get('tick')} | {r.get('place') or '-'} | {KIND_LABELS.get(r.get('kind'), r.get('kind'))} | {text} |")
    return (f"今は tick {tick}（20 tick ＝ 1 秒）。\n"
            f"これまでの信頼度: {json.dumps(prev, ensure_ascii=False)}\n"
            f"前に見直してから増えた記録:\n" + "\n".join(table) + "\n"
            f"信頼度を出す相手（生きているとあなたが思っている人）: {', '.join(targets)}")


class TrustTracker:
    """探索中の信頼度の更新。試合のスクリプトが、start() を1回、poll() を毎ステップ呼ぶ。"""

    def __init__(self, root: Path, names: Sequence[str], roles: Dict[str, str],
                 llm_factory: Callable[[str], Any], known_dead: Callable[[str], Iterable[str]],
                 is_alive: Callable[[str], bool], interval_ticks: int = 600, max_workers: int = 4):
        self.root = Path(root)
        self.names = list(names)
        self.roles = dict(roles)
        self.llm_factory = llm_factory
        self.known_dead = known_dead
        self.is_alive = is_alive
        self.interval_ticks = int(interval_ticks)
        self._pool = ThreadPoolExecutor(max_workers=max(1, max_workers))
        self._llms: Dict[str, Any] = {}
        self._offset: Dict[str, int] = {n: 0 for n in self.names}   # history.jsonl のどこまで読んだか（バイト）
        self._rows: Dict[str, List[dict]] = {n: [] for n in self.names}  # まだ渡していない行
        self._dirty: Dict[str, bool] = {n: False for n in self.names}
        self._last: Dict[str, int] = {n: -10 ** 9 for n in self.names}
        self._pending: Dict[str, Any] = {}
        self.updates = {n: 0 for n in self.names}
        self.failures = {n: 0 for n in self.names}

    def mate(self, name: str) -> str:
        if self.roles.get(name) != "imposter":
            return ""
        return next((p for p in self.names if p != name and self.roles.get(p) == "imposter"), "")

    def start(self, tick: int) -> None:
        """試合の始めの信頼度（全員 50、インポスターは相方を 100）を書く"""
        for n in self.names:
            if not trust_store.latest(self.root / "agents" / n):
                trust_store.record(self.root, n, tick, "start",
                                   trust_store.initial(n, self.names, self.roles.get(n, "crewmate"), self.mate(n)))

    def targets(self, name: str) -> List[str]:
        dead = set(self.known_dead(name) or [])
        return [p for p in self.names if p != name and p not in dead]

    def _read_new(self, name: str) -> None:
        path = self.root / "system" / name / "history.jsonl"
        if not path.exists():
            return
        with open(path, "rb") as f:
            f.seek(self._offset[name])
            data = f.read()
        if not data:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        self._offset[name] += end + 1
        for line in data[:end].decode("utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            self._rows[name].append(r)
            if r.get("kind") in TRIGGER_KINDS:
                self._dirty[name] = True

    def poll(self, tick: int, exploring: bool = True) -> None:
        """毎ステップ呼ぶ。新しい記録を読み、見直すべき人の LLM を裏で呼ぶ（待たない）"""
        for n in self.names:
            fut = self._pending.get(n)
            if fut is not None and fut.done():
                del self._pending[n]
            try:
                self._read_new(n)
            except Exception:
                continue
            if not exploring or n in self._pending or not self._dirty[n] or not self.is_alive(n):
                continue
            if tick - self._last[n] < self.interval_ticks:
                continue
            rows, self._rows[n], self._dirty[n] = self._rows[n], [], False
            self._last[n] = tick
            self._pending[n] = self._pool.submit(self._update, n, tick, rows)

    def _llm(self, name: str) -> Any:
        if name not in self._llms:
            self._llms[name] = self.llm_factory(name)
        return self._llms[name]

    def _update(self, name: str, tick: int, rows: List[dict]) -> Optional[dict]:
        targets = self.targets(name)
        if not targets:
            return None
        prev = trust_store.latest(self.root / "agents" / name)
        prev = {t: prev.get(t, trust_store.NEUTRAL) for t in targets}
        try:
            from mineland.aria.llm import set_current_agent  # LLM の計測（llm_timing）で誰の呼び出しか分かるように
            set_current_agent(name)
        except Exception:
            pass
        try:
            reply = self._llm(name).invoke([("system", system_prompt(name, self.roles.get(name, "crewmate"), self.mate(name))),
                                            ("human", user_prompt(prev, rows, targets, tick))])
            trust, reasons = trust_store.parse_json_reply(getattr(reply, "content", reply))
        except Exception as e:  # noqa: BLE001  信頼度の更新の失敗で試合を止めない
            self.failures[name] += 1
            print(f"[Trust] {name} の信頼度の更新に失敗した（{type(e).__name__}: {e}）")
            return None
        if trust is None:
            self.failures[name] += 1
            return None
        mate = self.mate(name)
        if mate and mate in targets:
            trust[mate] = 100
        values, why, _ = trust_store.validate(trust, reasons, targets, prev, strict=False)
        self.updates[name] += 1
        return trust_store.record(self.root, name, tick, "explore", values, why)

    def drain(self) -> None:
        """裏で動いている更新が終わるのを待つ（会議の前に、探索中の信頼度を書き終えておく）"""
        for fut in list(self._pending.values()):
            try:
                fut.result()
            except Exception:
                pass
        self._pending.clear()

    def summary(self) -> str:
        return "、".join(f"{n} {self.updates[n]} 回" + (f"（失敗 {self.failures[n]}）" if self.failures[n] else "")
                        for n in self.names)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
