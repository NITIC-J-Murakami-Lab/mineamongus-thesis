"""探索中に「自分が最近いた部屋」を見せる（--condition parity / full で入る。--no-room-memory で外す。②）。

マップの説明（map_hint）を入れても、さっき見た部屋にすぐ戻る行ったり来たりが残った（game10〜12：同じ部屋に戻ったとき、
間に挟んだ部屋が 1 つだけの戻りが 36%、戻るまでの中央値は約 40 秒）。人間は自分がさっきどこにいたかを覚えているので、
自分の足取りだけを見せる。どこへ行くべきかは書かない（判断は LLM に任せる。行き先の助言は ③）。

  - 直近の 5 部屋（同じ部屋は 1 回だけ、一番新しい時刻で）と、その部屋を出てから何秒たったか。新しい順
  - Hallway は数えない。今いる部屋は [MAP] の "You are in" にあるので入れない
  - 会議の間は数えない（会議が始まったら、そのときいた部屋を出たことにする）。会議の後も覚えたまま
  - 見せるのは状況の説明の "move"（codegen にもそのまま渡る）と "planning"。クルーにもインポスターにも

5 部屋にした理由（game10〜12 のインポスター 6 人）：1 分間に入る部屋は中央値 3・多い方の 1 割で 5。同じ部屋に戻るまでに
挟んだ部屋が 1〜4 の戻りが 77%。8 部屋だと 14 部屋の半分を超え、「行っていない部屋」を教えるのに近くなる。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from mineland.aria.recorder.rooms import HALLWAY, room_of

MAX_ROOMS = 5
PURPOSES = ("move", "planning")
TICKS_PER_SEC = 20


class RoomMemory:
    """1 人分の足取り"""

    def __init__(self, max_rooms: int = MAX_ROOMS):
        self.max_rooms = max_rooms
        self.cur: Optional[str] = None          # 今いる部屋（Hallway なら None）
        self.left: Dict[str, int] = {}          # 部屋 → 出た tick
        self.tick = 0

    def _leave(self, tick: int) -> None:
        if self.cur:
            self.left[self.cur] = tick
            self.cur = None

    def update(self, tick: int, pos, phase: int = 0) -> None:
        self.tick = int(tick or 0)
        if (phase or 0) != 0:
            self._leave(self.tick)
            return
        room = room_of(pos) if pos else None
        if room is None:
            return
        if room == HALLWAY:
            self._leave(self.tick)
            return
        if room != self.cur:
            self._leave(self.tick)
            self.cur = room
            self.left.pop(room, None)

    def recent(self) -> List[tuple]:
        """[(部屋, 出てからの秒)] 新しい順に max_rooms まで"""
        items = sorted(self.left.items(), key=lambda kv: -kv[1])[: self.max_rooms]
        return [(r, max(0, (self.tick - t) // TICKS_PER_SEC)) for r, t in items]

    def text(self) -> Optional[str]:
        rec = self.recent()
        if not rec:
            return None
        parts = [f"{r} (left {s} s ago)" for r, s in rec]
        return ("[RECENT ROOMS] (rooms you have been in, most recent first)\n  " + ", ".join(parts))


_MARKS = ("_human_view", "_kill_site", "_crew_watch", "_mission_progress", "_map_hint")


def _purpose(a, k) -> Optional[str]:
    if a:
        return a[0]
    return k.get("purpose") or k.get("context_type") or k.get("mode")


def _wrap(sb: Any, mem: RoomMemory) -> bool:
    upd = getattr(sb, "update", None)
    summ = getattr(sb, "summarize_for_context", None)
    if not callable(upd) or not callable(summ) or getattr(upd, "_room_memory", False):
        return False

    def update(game_state, *a, **k):
        res = upd(game_state, *a, **k)
        try:
            mem.update(getattr(game_state, "tick", 0), getattr(game_state, "own_position", None),
                       getattr(game_state, "phase", 0))
        except Exception:
            pass
        return res

    def summarize_for_context(*a, **k):
        text = summ(*a, **k)
        try:
            if _purpose(a, k) in PURPOSES and isinstance(text, str):
                line = mem.text()
                if line:
                    return f"{text}\n{line}"
        except Exception:
            pass
        return text

    update._room_memory = True  # type: ignore[attr-defined]
    summarize_for_context._room_memory = True  # type: ignore[attr-defined]
    for mark in _MARKS:
        if getattr(upd, mark, False):
            setattr(update, mark, True)
        if getattr(summ, mark, False):
            setattr(summarize_for_context, mark, True)
    sb.update = update
    sb.summarize_for_context = summarize_for_context
    sb._room_memory = mem
    return True


def install(agents: Sequence[Any], max_rooms: int = MAX_ROOMS) -> List[str]:
    """全員（クルーもインポスターも）に取り付ける"""
    done = []
    for a in agents:
        sb = getattr(a, "state_builder", None)
        if sb is not None and _wrap(sb, RoomMemory(max_rooms)):
            done.append(getattr(a, "bot_name", "?"))
    return done
