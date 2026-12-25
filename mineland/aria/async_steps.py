"""探索の進め方：行動（JS のコード）が終わった人から次を考える。

公式スクリプトの探索は、全員が同時に考えて行動を決め、**全員のコードが終わるまで**次に進まない。
クルーのタスク（歩いて、ボタンを押して、90 秒動かずに待つ）は長く、インポスターの尾行（相手がその時いた
地点まで歩くだけ）は短いので、インポスターは尾行を終えたあと長く待たされ、相手を追えない。

ここでは MineLand の1ステップ（5 tick）ごとに、全員の AriaAgent.run() を呼ぶ。
  - コードが動いている人：run() は LLM を使わずに RESUME を返す（公式の AriaAgent がそう作られている）。
    死体を見つけたときと会議が始まったときの割り込みは、run() の中で先に確かめられる
  - コードが終わった人：run() が考えて、新しい行動を返す
  - ただし、前に新しい行動を始めてから min_think_ticks たっていない人には考えさせない（RESUME）。
    短い行動ばかりが続いて LLM の呼び出しが増えすぎないようにするため

**ゲームの時間は止まらない。** スクリプトは mineland.make(enable_auto_pause=False) で、Minecraft の世界は
実時間（1 秒 20 tick）で進み続ける（step() はコードと観測をやり取りするだけ）。そのため、進め方は2つある。

  --async-steps：そのステップで考える人の run() が全員返るまで、次の step() を待つ。
      誰かの LLM が遅いと、その間にコードが終わった人も次の命令をもらえない
  --realtime：run() を裏で走らせ、待たずに step() を回し続ける（start / harvest / drain）。
      考え終わった人から、次のステップで命令を送る。考えている最中の人には RESUME を送る（その場で止まる）。
      判断は考え始めたときの観測で行うので、LLM が遅いほど反応が遅れる（人間が考えている間も世界が進むのと同じ）

run() を呼ばなかったステップのイベント（死亡の知らせなど）は1人ずつためておき、次に run() を呼ぶときに
まとめて渡す（公式の進め方が、待っている間のイベントをまとめて渡しているのと同じ）。

会議の間（phase 1）は使わない。公式の進め方のままにする（--realtime では、会議に入る前に考え中の人を待つ）。
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, wait
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


def is_running(code_info: Any) -> bool:
    if code_info is None:
        return False
    if isinstance(code_info, dict):
        return bool(code_info.get("is_running", False))
    return bool(getattr(code_info, "is_running", False))


def _get(o: Any, key: str) -> Any:
    v = getattr(o, key, None)
    if v is None and isinstance(o, dict):
        v = o.get(key)
    return v


class AsyncStepper:
    """誰に run() を呼ぶか（考えさせるか）を決め、呼ばなかった人のイベントをためておく。"""

    def __init__(self, n_agents: int, min_think_ticks: int = 100,
                 dedupe: Optional[Callable[[List[Any]], List[Any]]] = None):
        self.n = n_agents
        self.min_think_ticks = int(min_think_ticks)
        self.dedupe = dedupe or (lambda evs: evs)
        self._events: List[List[Any]] = [[] for _ in range(n_agents)]
        self._last_new: List[Optional[int]] = [None] * n_agents   # 最後に考えたか、新しい行動を始めた tick
        self.thinks = [0] * n_agents      # 考えた（コードが終わっていて run() を呼んだ）回数
        self.held = [0] * n_agents        # 最短の間隔のために考えさせなかった回数
        self.pending: Dict[int, Tuple[Any, bool, Optional[int]]] = {}  # --realtime：裏で run() 中の人 → (future, 考えるか, tick)
        self.urgent: Callable[[int], bool] = lambda i: False   # 最短の間隔を待たせずに呼ぶ人（キルを目撃した人。kill_witness.py）
        self.dropped = 0                  # --realtime：会議などで捨てた行動の数

    def collect(self, obs: Sequence[Any]) -> None:
        """step() のたびに呼ぶ。その観測のイベントを1人ずつためる。"""
        for i in range(min(self.n, len(obs))):
            if obs[i] is None:
                continue
            self._events[i].extend(_get(obs[i], "event") or [])

    def choose(self, obs: Sequence[Any], code_info: Sequence[Any], active: Sequence[bool]) -> Dict[int, bool]:
        """このステップで run() を呼ぶ人 → その人が考えるか（コードが終わっているか。画像を残すかどうかに使う）。

        active[i] が False の人（死んだインポスターなど）は呼ばない。"""
        out: Dict[int, bool] = {}
        for i in range(self.n):
            if i >= len(obs) or obs[i] is None or not active[i] or i in self.pending:
                continue
            running = is_running(code_info[i] if i < len(code_info) else None)
            if not running:
                tick = _get(obs[i], "tick")
                last = self._last_new[i]
                if last is not None and tick is not None and int(tick) - last < self.min_think_ticks \
                        and not self.urgent(i):
                    self.held[i] += 1
                    continue
            out[i] = not running
        return out

    def take_events(self, i: int, obs: Sequence[Any]) -> None:
        """run() を呼ぶ直前に、ためていたイベントを観測に戻す。"""
        evs = self.dedupe(self._events[i])
        self._events[i] = []
        try:
            setattr(obs[i], "event", evs)
        except Exception:
            if isinstance(obs[i], dict):
                obs[i]["event"] = evs

    def done(self, i: int, action: Any, tick: Any, thought: bool) -> None:
        """run() の結果を受け取る。考えた（コードが終わっていた）か、新しい行動を始めたら、その tick を覚える。
        考えても新しい行動が出なかったとき（コードの生成の失敗など）も、次に考えるまで間隔をあける。"""
        if thought:
            self.thinks[i] += 1
        new = action is not None and int(getattr(action, "type", 0) or 0) == 1 \
            and str(getattr(action, "code", "") or "").strip()
        if (thought or new) and tick is not None:
            self._last_new[i] = int(tick)

    # ── --realtime：run() を裏で走らせる ─────────────────────────────

    def start(self, i: int, future: Any, thinks: bool, tick: Any) -> None:
        """裏で run() を始めた。終わるまで choose() はこの人を選ばない。"""
        self.pending[i] = (future, thinks, None if tick is None else int(tick))

    def harvest(self, timeout: float = 0.0) -> Dict[int, Any]:
        """終わった run() の行動を集める。何も終わっていなければ最大 timeout 秒だけ待つ。
        戻り値：番号 → 行動（run() が失敗したら None）。"""
        if not self.pending:
            return {}
        futs = [f for f, _, _ in self.pending.values()]
        if timeout > 0 and not any(f.done() for f in futs):
            wait(futs, timeout=timeout, return_when=FIRST_COMPLETED)
        out: Dict[int, Any] = {}
        for i, (f, thinks, tick) in list(self.pending.items()):
            if not f.done():
                continue
            del self.pending[i]
            action = _result_action(f)
            self.done(i, action, tick, thinks)
            out[i] = action
        return out

    def drain(self) -> Dict[int, Any]:
        """裏の run() が全部終わるのを待ち、その行動は使わずに捨てる（会議が始まったときなど）。"""
        if not self.pending:
            return {}
        wait([f for f, _, _ in self.pending.values()])
        got = self.harvest(0.0)
        self.dropped += sum(1 for a in got.values() if a is not None and int(getattr(a, "type", 0) or 0) == 1)
        return got

    def summary(self, names: Sequence[str]) -> str:
        return "、".join(f"{n} {self.thinks[i]} 回（間隔待ち {self.held[i]}）" for i, n in enumerate(names[:self.n]))


def _result_action(future: Any) -> Any:
    """run_agent_reasoning の結果（{"idx", "action"}）か、行動そのものから、行動を取り出す。失敗は None。"""
    try:
        r = future.result()
    except Exception:
        return None
    if isinstance(r, dict):
        return r.get("action")
    return r
