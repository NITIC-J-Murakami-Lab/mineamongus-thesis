"""クルーの警戒：立ち止まっている間の見回し（②）と、一緒にいた人の記録（③ 同行）。

1. 見回し（--no-glance で外す）
   公式のクルーはタスクの間（ボタンを押してから mission-ticks の間）、一方を向いたまま固まっている。
   観測の視野は前の ±60° なので、後ろから近づくインポスターは見えない。人間のプレイヤーなら時々振り返る。
   クルーの行動の JS の先頭に、一度だけ動く見張りを足す：bot が GLANCE_STILL_TICKS 以上動いていなければ、
   GLANCE_EVERY_TICKS ごとに 90° 向きを変える（足は動かさないので、タスクは途切れない。
   歩いている・pathfinder が動いている・他の JS（見張り・通報）が向きを変えた直後は何もしない）。

2. 一緒にいた人の記録（同行。--no-follow-watch で外す。--condition full のときだけ）
   「ついてきている」かは仕組みでは決めず、事実を見せて LLM に任せる（game8 で、仕組みが 1 ブロック横を一緒に歩く
   クルーを「ついてきている」と決め、会議でその人を疑わせてしまった）。
   同じ人が follow_range 以内に見え続けた時間・その間に自分が歩いた距離・相手がおもに自分の後ろ / 横 / 前のどこにいたか・
   距離の幅を数える（見えない時間が gap_ticks を超えたら、その同行は終わり）。together_ticks 以上一緒にいて、その間に
   together_moved ブロック以上歩いたものだけを、目に留まるほど長いとして扱う（同じ部屋に居合わせただけの人は出さない）。
     - 計画の LLM に見せる状況の末尾に [COMPANIONS] の行と、どう受け取るかは自分で決めるようにという 1 行を足す
     - 同行が終わったとき（見失った・会議が始まった）に、本人の history.log に「同行」の行を 1 行残す（会議サーバーも読む）
     - [Watch] をログに出す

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
    follow: bool = True               # 一緒にいた人の記録（同行）
    follow_range: float = 12.0        # この距離以内に見えていれば「近くにいる」
    gap_ticks: int = 200              # 見えない時間がこれを超えたら、その同行は終わり（視野が前だけなので長め）
    together_ticks: int = 300         # これだけ一緒にいて
    together_moved: float = 20.0      # その間に自分がこれだけ歩いていたら、目に留まるほど長いとして見せる・残す
    min_sightings: int = 3
    show_ticks: int = 400             # 最後に見てからこの間は [COMPANIONS] を見せる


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
        // 会議・投票の間（phase が 0 以外）とゴーストは回さない。止まっていた時間も数え直す（会議明けにすぐ回らない）
        if (Number(__b.phase || 0) !== 0 || Number(__b.ghost || 0) > 0) {{
          __last = null; __yaw = null; __still = 0; return;
        }}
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


# ── 2. 一緒にいた人の記録（同行） ───────────────────────────────────────
#
# 「ついてきている」かは仕組みでは決めない。誰がどれだけ近くにいたか・その間に自分がどれだけ歩いたか・相手がおもに
# 自分の後ろ / 横 / 前のどこにいたかを数えて見せ、どう受け取るかは LLM に任せる。

@dataclass
class _Streak:
    start: int
    last_seen: int
    moved_at_start: float
    moved_last: float = 0.0                            # 最後に見たときの、試合の始めからの歩いた距離
    sightings: int = 1
    behind: int = 0
    beside: int = 0
    ahead: int = 0
    dmin: float = 1e9
    dmax: float = 0.0
    logged: bool = False


@dataclass
class _Track:
    moved: float = 0.0                                 # 試合の始めからの歩いた距離（水平）
    pos: Optional[Tuple[float, float, float]] = None
    heading: Optional[Tuple[float, float]] = None      # 最近の歩く向き（単位ベクトル）
    streaks: Dict[str, _Streak] = field(default_factory=dict)
    tick: int = 0
    place: Optional[str] = None


_tracks: Dict[str, _Track] = {}

HINT = ("Someone staying near you for a long time may simply be going the same way, or may be following you. "
        "Decide for yourself whether it matters.")


def _hdist(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[2]) - float(b[2]))


def track(name: str) -> _Track:
    with _lock:
        return _tracks.setdefault(name, _Track())


def reset() -> None:
    with _lock:
        _tracks.clear()


def notable(t: _Track, s: _Streak) -> bool:
    """目に留まるほど長く一緒にいたか（判定ではなく、見せるかの足切り。同じ部屋に居合わせただけの人は出さない）"""
    return (s.last_seen - s.start >= _cfg.together_ticks and s.moved_last - s.moved_at_start >= _cfg.together_moved
            and s.sightings >= _cfg.min_sightings)


def side_of(s: _Streak) -> Optional[str]:
    """相手がおもにどこにいたか（半分以上を占める向き。なければ None）"""
    n = s.behind + s.beside + s.ahead
    if n == 0:
        return None
    for k in ("behind", "beside", "ahead"):
        if getattr(s, k) * 2 > n:
            return k
    return None


def describe(other: str, t: _Track, s: _Streak) -> Dict[str, Any]:
    return {"who": other, "since": s.start, "last_seen": s.last_seen, "ticks": s.last_seen - s.start,
            "moved": round(s.moved_last - s.moved_at_start, 1), "side": side_of(s),
            "dmin": round(s.dmin, 1), "dmax": round(s.dmax, 1),
            "counts": {"behind": s.behind, "beside": s.beside, "ahead": s.ahead, "sightings": s.sightings}}


def _end(t: _Track, n: str, out: List[Dict[str, Any]]) -> None:
    s = t.streaks.pop(n)
    if notable(t, s):
        out.append(describe(n, t, s))


def on_update(name: str, game_state: Any) -> List[Dict[str, Any]]:
    """state_builder.update の後に呼ぶ。終わった同行（目に留まるほど長かったもの）を返す（history.log に 1 行ずつ残す）"""
    t = track(name)
    tick = int(getattr(game_state, "tick", 0) or 0)
    t.tick = tick
    ended: List[Dict[str, Any]] = []
    if (getattr(game_state, "phase", 0) or 0) != 0 or getattr(game_state, "is_ghost", False):
        for n in list(t.streaks):                        # 会議で全員の位置が変わる・ゴーストは気にしない
            _end(t, n, ended)
        t.pos = None
        return ended
    me = getattr(game_state, "own_position", None)
    if me is None:
        return ended
    if t.pos is not None:
        step = _hdist(me, t.pos)
        if step < 8:                                     # テレポート（会議の後）は数えない
            t.moved += step
            if step > 0.3:
                dx, dz = me[0] - t.pos[0], me[2] - t.pos[2]
                t.heading = (dx / step, dz / step)
    t.pos = tuple(float(v) for v in me)
    t.place = _room(me)
    for n, s in list(t.streaks.items()):
        if tick - s.last_seen > _cfg.gap_ticks:
            _end(t, n, ended)
    for p in getattr(game_state, "visible_players", None) or []:
        n = getattr(p, "name", None)
        pos = getattr(p, "position", None)
        if not n or n == name or pos is None:
            continue
        d = getattr(p, "distance", None)
        d = _hdist(me, pos) if d is None else float(d)
        if d > _cfg.follow_range:
            continue
        s = t.streaks.get(n)
        if s is None:
            s = t.streaks[n] = _Streak(start=tick, last_seen=tick, moved_at_start=t.moved, moved_last=t.moved)
        else:
            s.sightings += 1
            s.last_seen, s.moved_last = tick, t.moved
        s.dmin, s.dmax = min(s.dmin, d), max(s.dmax, d)
        if t.heading is not None and d > 0.5:
            rx, rz = pos[0] - me[0], pos[2] - me[2]
            c = (rx * t.heading[0] + rz * t.heading[1]) / math.hypot(rx, rz)
            if c < -0.5:
                s.behind += 1
            elif c > 0.5:
                s.ahead += 1
            else:
                s.beside += 1
        if not s.logged and notable(t, s):
            s.logged = True
            f = describe(n, t, s)
            print(f"[Watch] {name}: {n} と {f['ticks'] // 20} 秒一緒にいる（自分は {f['moved']:.0f} ブロック歩いた。"
                  f"{_SIDE_JA.get(f['side'], 'あちこち')}、{f['dmin']:.0f}〜{f['dmax']:.0f} ブロック）")
    return ended


_SIDE_EN = {"behind": "mostly behind you", "beside": "mostly beside you", "ahead": "mostly ahead of you"}
_SIDE_JA = {"behind": "おもに後ろ", "beside": "おもに横", "ahead": "おもに前"}


def context_line(name: str, tick: Optional[int] = None) -> Optional[str]:
    """計画の LLM に見せる行。目に留まるほど長く一緒にいる人がいなければ None"""
    t = _tracks.get(name)
    if t is None:
        return None
    now = t.tick if tick is None else tick
    parts = []
    for n, s in t.streaks.items():
        if not notable(t, s) or now - s.last_seen > _cfg.show_ticks:
            continue
        parts.append(f"{n} has been within {_cfg.follow_range:.0f} blocks of you for {(s.last_seen - s.start) // 20}s "
                     f"while you walked {s.moved_last - s.moved_at_start:.0f} blocks "
                     f"({_SIDE_EN.get(side_of(s), 'around you')}, {s.dmin:.0f}-{s.dmax:.0f} blocks away; "
                     f"last seen {(now - s.last_seen) // 20}s ago)")
    if not parts:
        return None
    return "[COMPANIONS] " + "; ".join(parts) + ".\n" + HINT


def history_text(f: Dict[str, Any]) -> str:
    side = _SIDE_JA.get(f["side"])
    where = f"{f['who']} は{side}、" if side else f"{f['who']} の位置はまちまち、"
    return (f"{f['who']} と {f['ticks'] // 20} 秒一緒にいた（自分は {f['moved']:.0f} ブロック歩いた。"
            f"{where}{f['dmin']:.0f}〜{f['dmax']:.0f} ブロック）")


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
                text = history_text(f)
                print(f"[Watch] {name}: {text}")
                if write is not None:
                    try:
                        write(name, int(f["last_seen"]), "together", text, data=f, place=track(name).place)
                    except Exception as e:  # noqa: BLE001
                        print(f"[Watch] {name}: 記録に失敗した（{type(e).__name__}: {e}）")
        except Exception as e:  # noqa: BLE001
            print(f"[Watch] {name}: 数えるのに失敗した（{type(e).__name__}: {e}）")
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
