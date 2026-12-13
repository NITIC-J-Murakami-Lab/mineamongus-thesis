"""クルーの警戒：立ち止まっている間の見回しと、つけられていることへの気づき（既定で入る）。

1. 見回し（--no-glance で外す）
   公式のクルーはタスクの間（ボタンを押してから mission-ticks の間）、一方を向いたまま固まっている。
   観測の視野は前の ±60° なので、後ろから近づくインポスターは見えない。人間のプレイヤーなら時々振り返る。
   クルーの行動の JS の先頭に、一度だけ動く見張りを足す：bot が GLANCE_STILL_TICKS 以上動いていなければ、
   GLANCE_EVERY_TICKS ごとに 90° 向きを変える（足は動かさないので、タスクは途切れない。
   歩いている・pathfinder が動いている・他の JS（見張り・通報）が向きを変えた直後は何もしない）。

2. つけられていることへの気づき（--no-follow-watch で外す）
   同じプレイヤーが近く（follow_range 以内）に見え続け、その間に自分が follow_moved ブロック以上歩いているなら、
   「ついてきている」とみなす（見えない時間が gap_ticks を超えたら数え直す。立ち止まっている間に近くにいるだけでは数えない）。
     - 計画の LLM に見せる状況の要約の末尾に [WATCH] の行を足す（ついてきている間）
     - 本人の history.md に 1 行残す（1 回の尾行につき 1 行。会議で「つけられていた」と言える）
     - [Watch] をログに出す
   数えるのは、自分の歩く向きに対して後ろに見えた回が半分以上で、min_dist（3 ブロック）以上離れている人だけ
   （game8 で、1 ブロック横を一緒に歩くクルーを「ついてきている」とし、会議でその人を疑ってしまった）。

どちらもクルーだけ（インポスターには付けない）。観測は human_view の後（見えている人だけ）を使う。
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


@dataclass
class WatchConfig:
    glance: bool = True
    glance_still_ticks: int = 40      # これだけ動かなければ見回し始める
    glance_every_ticks: int = 60      # 見回しの間（90° ずつ）
    follow: bool = True
    follow_range: float = 12.0        # この距離以内に見えていれば「近くにいる」
    min_dist: float = 3.0             # これより近い人は「一緒に歩いている」として数えない（game8：1 ブロック横のクルー）
    need_behind: bool = True          # 自分の歩く向きに対して後ろに見えた回が半分以上のときだけ（前を歩く人を追うのは自分）
    gap_ticks: int = 200              # 見えない時間がこれを超えたら数え直す（視野が前だけなので長め）
    follow_ticks: int = 300           # これだけ近くにい続けたら
    follow_moved: float = 20.0        # かつ、その間に自分がこれだけ歩いていたら「ついてきている」
    min_sightings: int = 3
    show_ticks: int = 400             # 最後に見てからこの間は [WATCH] を見せる


_cfg = WatchConfig()
_lock = threading.Lock()


# ── 1. 見回し ─────────────────────────────────────────────────────────

def build_glance_js(cfg: Optional[WatchConfig] = None) -> str:
    """行動の JS の先頭に足す。bot に印を付け、2 回目からは何もしない（bot は試合の間ずっと同じ）"""
    c = cfg or _cfg
    period_ms = 500                                   # 10 tick
    still = max(1, round(c.glance_still_ticks / 10))
    every = max(1, round(c.glance_every_ticks / 10))
    return f"""{{
  if (!bot.__crewGlance) {{
    bot.__crewGlance = true;
    const __b = bot;   // bot_manager は中断した JS の bot を undefined にするので、本体を握っておく
    let __last = null, __yaw = null, __still = 0;
    const __iv = setInterval(() => {{
      try {{
        if (!__b.entity) return;
        const p = __b.entity.position;
        const moving = (__last && p.distanceTo(__last) > 0.05)
          || (__b.pathfinder && typeof __b.pathfinder.isMoving === 'function' && __b.pathfinder.isMoving());
        const dy = __yaw === null ? 0 : __b.entity.yaw - __yaw;
        const turned = Math.abs(Math.atan2(Math.sin(dy), Math.cos(dy))) > 0.01;   // 他の JS（見張り・通報）が向いた
        __last = p.clone();
        __yaw = __b.entity.yaw;
        if (moving || turned) {{ __still = 0; return; }}
        __still += 1;
        if (__still >= {still} && (__still - {still}) % {every} === 0) {{
          __yaw = __b.entity.yaw + Math.PI / 2;
          __b.look(__yaw, __b.entity.pitch, false);
        }}
      }} catch (e) {{}}
    }}, {period_ms});
    __b.once('end', () => clearInterval(__iv));
  }}
}}
"""


def _wrap_run(agent: Any) -> bool:
    orig = getattr(agent, "run", None)
    if not callable(orig) or getattr(orig, "_crew_watch", False):
        return False

    def run(*a, **k):
        action = orig(*a, **k)
        code = getattr(action, "code", None)
        if _cfg.glance and isinstance(code, str) and code.strip():   # 何もしない行動（続ける）には足さない
            try:
                action.code = build_glance_js() + code
            except Exception:
                pass
        return action

    run._crew_watch = True  # type: ignore[attr-defined]
    # human_view の印を引き継ぐ（--human-view が入っているかをこの印で見るところがある）
    if getattr(orig, "_human_view", False):
        run._human_view = True  # type: ignore[attr-defined]
    agent.run = run
    return True


# ── 2. つけられていることへの気づき ─────────────────────────────────────

@dataclass
class _Streak:
    start: int
    last_seen: int
    moved_at_start: float
    sightings: int = 1
    behind: int = 0
    dist: float = 0.0
    reported: bool = False


@dataclass
class _Track:
    moved: float = 0.0                                 # 試合の始めからの歩いた距離（水平）
    pos: Optional[Tuple[float, float, float]] = None
    heading: Optional[Tuple[float, float]] = None      # 最近の歩く向き（単位ベクトル）
    streaks: Dict[str, _Streak] = field(default_factory=dict)
    tick: int = 0


_tracks: Dict[str, _Track] = {}


def _hdist(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[2]) - float(b[2]))


def track(name: str) -> _Track:
    with _lock:
        return _tracks.setdefault(name, _Track())


def reset() -> None:
    with _lock:
        _tracks.clear()


def on_update(name: str, game_state: Any) -> List[Dict[str, Any]]:
    """state_builder.update の後に呼ぶ。新しく「ついてきている」と決まった人を返す"""
    t = track(name)
    tick = int(getattr(game_state, "tick", 0) or 0)
    t.tick = tick
    if (getattr(game_state, "phase", 0) or 0) != 0 or getattr(game_state, "is_ghost", False):
        t.streaks.clear()                                # 会議で全員の位置が変わる・ゴーストは気にしない
        t.pos = None
        return []
    me = getattr(game_state, "own_position", None)
    if me is None:
        return []
    if t.pos is not None:
        step = _hdist(me, t.pos)
        if step < 8:                                     # テレポート（会議の後）は数えない
            t.moved += step
            if step > 0.3:
                dx, dz = me[0] - t.pos[0], me[2] - t.pos[2]
                t.heading = (dx / step, dz / step)
    t.pos = tuple(float(v) for v in me)
    for n, s in list(t.streaks.items()):
        if tick - s.last_seen > _cfg.gap_ticks:
            del t.streaks[n]
    found = []
    for p in getattr(game_state, "visible_players", None) or []:
        n = getattr(p, "name", None)
        pos = getattr(p, "position", None)
        if not n or n == name or pos is None:
            continue
        d = getattr(p, "distance", None)
        d = _hdist(me, pos) if d is None else float(d)
        if d > _cfg.follow_range or d < _cfg.min_dist:
            continue
        s = t.streaks.get(n)
        if s is None:
            s = t.streaks[n] = _Streak(start=tick, last_seen=tick, moved_at_start=t.moved, dist=d)
        else:
            s.sightings += 1
            s.last_seen, s.dist = tick, d
        if t.heading is not None:
            rx, rz = pos[0] - me[0], pos[2] - me[2]
            if rx * t.heading[0] + rz * t.heading[1] < 0:
                s.behind += 1
        if not s.reported and is_following(t, s):
            s.reported = True
            found.append(describe(name, n, t, s))
    return found


def is_following(t: _Track, s: _Streak) -> bool:
    return (s.last_seen - s.start >= _cfg.follow_ticks and t.moved - s.moved_at_start >= _cfg.follow_moved
            and s.sightings >= _cfg.min_sightings and (not _cfg.need_behind or s.behind * 2 >= s.sightings))


def describe(name: str, other: str, t: _Track, s: _Streak) -> Dict[str, Any]:
    return {"who": other, "since": s.start, "ticks": s.last_seen - s.start,
            "moved": round(t.moved - s.moved_at_start, 1), "dist": round(s.dist, 1),
            "behind": s.behind * 2 >= s.sightings, "last_seen": s.last_seen}


def context_line(name: str, tick: Optional[int] = None) -> Optional[str]:
    """計画の LLM に見せる行。ついてきている人がいなければ None"""
    t = _tracks.get(name)
    if t is None:
        return None
    now = t.tick if tick is None else tick
    parts = []
    for n, s in t.streaks.items():
        if not is_following(t, s) or now - s.last_seen > _cfg.show_ticks:
            continue
        where = "behind you" if s.behind * 2 >= s.sightings else "near you"
        parts.append(f"{n} has stayed {where} (within {_cfg.follow_range:.0f} blocks) for "
                     f"{(s.last_seen - s.start) // 20}s while you walked {t.moved - s.moved_at_start:.0f} blocks "
                     f"(last seen {(now - s.last_seen) // 20}s ago, {s.dist:.0f} blocks away)")
    if not parts:
        return None
    return "[WATCH] You may be being followed: " + "; ".join(parts) + "."


def _room(pos) -> Optional[str]:
    try:
        from mineland.aria.recorder.rooms import room_of
        return room_of(pos)
    except Exception:
        return None


def _wrap_update(name: str, sb: Any, write: Optional[Callable[..., None]]) -> bool:
    orig = getattr(sb, "update", None)
    if not callable(orig) or getattr(orig, "_crew_watch", False):
        return False

    def update(game_state, *a, **k):
        res = orig(game_state, *a, **k)
        try:
            for f in on_update(name, game_state):
                sec = f["ticks"] // 20
                print(f"[Watch] {name}: {f['who']} が {sec} 秒ついてきている（自分は {f['moved']:.0f} ブロック歩いた・"
                      f"{'後ろ' if f['behind'] else '近く'}に {f['dist']:.0f} ブロック）")
                if write is not None:
                    try:
                        write(name, int(f["last_seen"]), "followed",
                              f"{f['who']} が {sec} 秒ついてきていた（自分は {f['moved']:.0f} ブロック歩いた。"
                              f"{'後ろ' if f['behind'] else '近く'}に {f['dist']:.0f} ブロック）",
                              data=f, place=_room(getattr(game_state, "own_position", None)))
                    except Exception as e:  # noqa: BLE001
                        print(f"[Watch] {name}: 記録に失敗した（{type(e).__name__}: {e}）")
        except Exception as e:  # noqa: BLE001
            print(f"[Watch] {name}: 検知に失敗した（{type(e).__name__}: {e}）")
        return res

    update._crew_watch = True  # type: ignore[attr-defined]
    sb.update = update
    return True


def _wrap_summary(name: str, sb: Any) -> bool:
    orig = getattr(sb, "summarize_for_context", None)
    if not callable(orig) or getattr(orig, "_crew_watch", False):
        return False

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        try:
            line = context_line(name)
            if line and isinstance(text, str):
                return f"{text}\n{line}"
        except Exception:
            pass
        return text

    summarize_for_context._crew_watch = True  # type: ignore[attr-defined]
    for mark in ("_human_view", "_kill_site"):
        if getattr(orig, mark, False):
            setattr(summarize_for_context, mark, True)
    sb.summarize_for_context = summarize_for_context
    return True


def install(agents: Sequence[Any], cfg: Optional[WatchConfig] = None, store: Any = None) -> List[str]:
    """クルーに取り付ける（human_view より後に呼ぶ）。store は記録係（write_line を持つもの。なければ記録しない）"""
    global _cfg
    if cfg is not None:
        _cfg = cfg
    reset()
    write = getattr(store, "write_line", None) if store is not None else None
    done = []
    for a in agents:
        if getattr(a, "role", None) == "imposter":
            continue
        name = getattr(a, "bot_name", "?")
        ok = False
        if _cfg.glance:
            ok = _wrap_run(a) or ok
        sb = getattr(a, "state_builder", None)
        if _cfg.follow and sb is not None:
            ok = _wrap_update(name, sb, write) or ok
            ok = _wrap_summary(name, sb) or ok
        if ok:
            done.append(name)
    return done
