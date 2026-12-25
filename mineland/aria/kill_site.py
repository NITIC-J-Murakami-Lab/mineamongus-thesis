"""キルの後：現場から離れ、しばらく近づかない（インポスターだけ。--no-kill-escape で外す）。

キルの検知（正本）：自分の「アタック可能」が、会議以外で 1→0 になったら、自分がキルした。
  データパックのキルは「CT が明けた状態で 1 回叩く」で、叩いた 1 発だけが imposter_on_hit で CT を設定し、
  combat_tick が次の tick に atk_ready を 0 にする（game_timing が combat_tick の数字を CT に合わせた場合）。
  会議の後（meeting_cleanup が CT を設定する）は、phase が 0 以外だったのが meeting_guard_ticks 以内なら除く。
  現場は、1→0 を見たときの自分の位置。狩りの JS（hunt.py）が倒したのを確かめたときは、その場所と相手で上書きする。
補助：JS（狩りの JS と、VLM の確認からのキルの JS）は、叩いた後に相手が倒れた（観戦・透明・死体の armor_stand）のを
  確かめると /tmp/aria_hunt/<名前>.json に killed と時刻（kill_ms）を書く。それを毎回の update で読み、
  1→0 が届かなかったキルも記録する。さらに、そのキルから kill_cooldown の間は atk_ready を 0 として扱う
  （死体の処理が右側の表示を ghost に替えると atk_ready の変化が届かなくなる問題の保険。本命は game_timing の relay）。

キルの後にすること
  1. 逃げる：狩りの JS は倒したのを確かめたら、その JS の中で逃げ先へ歩く。それ以外のキル（VLM の確認からの
     キルなど）は、次にエージェントが新しい JS を出すときに、それを逃げる JS に差し替える（その 1 回だけ）。
     逃げ先は偽タスクの場所のうち、現場から avoid_radius 以上離れていて、今いる場所から一番近いところ
  2. 状態の文に「X の現場（部屋）に近づくな」の 1 行を足す（自分で通報するつもりなら別、と書く）
  3. 偽タスクの場所選び（fake_task.py）で、現場から avoid_radius 以内の場所を外す
  期間はキルから avoid_ticks か、次の会議まで。
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

ESCAPE_MARK = "async function aiEscape(bot)"


@dataclass
class KillSiteConfig:
    avoid_ticks: int = 1800          # キルから、この間は現場に近づかない（次の会議が来たらそこで終わり）
    avoid_radius: float = 25.0       # 現場からこの距離以内を避ける。逃げ先もこれ以上離れた場所
    escape_ticks: int = 180          # 逃げる JS の長さの上限
    meeting_guard_ticks: int = 200   # 会議の後、この間の 1→0 はキルとみなさない
    start_guard_ticks: int = 200     # 試合の始め、この間の 1→0 はキルとみなさない
    kill_cooldown: int = 3600        # JS が倒したのを確かめたキルから、この間は atk_ready を 0 として扱う（0 で外す）
    near_range: float = 5.0          # atk_ready の 1→0 をキルとみなすのは、仲間以外がこの距離以内にいたときだけ
    near_ticks: int = 100            # 「いた」は、この tick 以内に見えていたこと（倒れた相手はすぐ見えなくなる）


@dataclass
class Site:
    pos: Tuple[float, float, float]
    tick: int
    victim: Optional[str] = None
    escaped: bool = False
    source: str = "atk_ready"
    over: bool = False               # 会議が来た


@dataclass
class _Track:
    prev_ready: Optional[bool] = None
    last_meeting_tick: int = -10 ** 9
    site: Optional[Site] = None
    locs: List[Tuple[float, float, float]] = field(default_factory=list)
    seen_kill_ms: Optional[int] = None   # 読んだ JS の結果（kill_ms）。同じ結果を 2 回数えない
    confirmed_tick: Optional[int] = None  # JS が倒したのを確かめたキルの tick（CT の見張りに使う）
    last_near_tick: int = -10 ** 9        # 仲間以外が near_range 以内に見えていた最後の tick


_cfg = KillSiteConfig()
_tracks: Dict[str, _Track] = {}
_lock = threading.Lock()


def _room(pos) -> str:
    from mineland.aria.recorder.rooms import room_of
    return room_of(pos) or "?"


def _hdist(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[2]) - float(b[2]))


def track(name: str) -> _Track:
    with _lock:
        return _tracks.setdefault(name, _Track())


def _someone_near(game_state: Any, mate: Optional[str]) -> Optional[bool]:
    """仲間以外が near_range 以内に見えているか。見えている人の一覧がなければ None（確かめられない）"""
    players = getattr(game_state, "visible_players", None)
    if players is None:
        return None
    me = getattr(game_state, "own_position", None)
    for p in players:
        if getattr(p, "name", None) in (None, mate):
            continue
        d = getattr(p, "distance", None)
        if d is None and me is not None and getattr(p, "position", None) is not None:
            d = _hdist(me, p.position)
        if d is not None and float(d) <= _cfg.near_range:
            return True
    return False


def on_update(name: str, game_state: Any, mate: Optional[str] = None) -> Optional[Site]:
    """state_builder.update の後に呼ぶ。新しいキルを見つけたら Site を返す。
    atk_ready の 1→0 は、直前に仲間以外が近くにいたときだけキルとみなす（会議の後にデータパックが CT を
    設定したときの 1→0 を、キルと取り違えないため。見えている人の一覧がない呼び方では確かめない）"""
    t = track(name)
    tick = int(getattr(game_state, "tick", 0) or 0)
    phase = getattr(game_state, "phase", 0) or 0
    ready = bool(getattr(game_state, "attack_ready", False))
    near = _someone_near(game_state, mate)
    if near:
        t.last_near_tick = tick
    found = None
    if phase != 0:
        t.last_meeting_tick = tick
        if t.site is not None and tick >= t.site.tick:
            t.site.over = True
    elif (t.prev_ready and not ready and tick - t.last_meeting_tick > _cfg.meeting_guard_ticks
          and tick > _cfg.start_guard_ticks and getattr(game_state, "own_position", None) is not None):
        if near is None or tick - t.last_near_tick <= _cfg.near_ticks:
            found = record_kill(name, tuple(game_state.own_position), tick, source="atk_ready")
        else:
            print(f"[KillSite] {name}: atk_ready が 1→0 になったが、近くに誰もいなかったのでキルとみなさない（tick {tick}）")
    t.prev_ready = ready
    return found


def record_kill(name: str, pos, tick: int, victim: Optional[str] = None, escaped: bool = False,
                source: str = "atk_ready") -> Site:
    """キルを記録する。同じキル（近い時刻・近い場所）を 2 回知ったら、1 つにまとめる"""
    t = track(name)
    s = t.site
    if s is not None and not s.over and abs(tick - s.tick) <= 400 and _hdist(s.pos, pos) <= 8:
        if source in ("hunt", "vlm"):        # JS が確かめた方が、場所と相手が正確
            s.pos, s.victim = tuple(pos), victim or s.victim
        s.escaped = s.escaped or escaped
        return s
    t.site = Site(pos=tuple(pos), tick=int(tick), victim=victim, escaped=escaped, source=source)
    who = f"{victim} を" if victim else ""
    print(f"[KillSite] {name} が {_room(pos)} {tuple(round(v, 1) for v in pos)} で{who}キルした（tick {tick}、{source}）")
    return t.site


def on_outcome(name: str, game_state: Any, out: Optional[dict], now_ms: Optional[float] = None) -> Optional[Site]:
    """JS（狩りの JS か、VLM の確認からのキルの JS）が書いた結果を読む。新しい「倒した」ならキルとして記録する。
    atk_ready の 1→0 が mineflayer に届かなかったときも、キルを取りこぼさない"""
    if not out or out.get("result") != "killed" or not out.get("pos") or out.get("kill_ms") is None:
        return None
    t = track(name)
    kill_ms = int(out["kill_ms"])
    if t.seen_kill_ms is not None and kill_ms <= t.seen_kill_ms:
        return None
    t.seen_kill_ms = kill_ms
    tick = int(getattr(game_state, "tick", 0) or 0)
    now = time.time() * 1000 if now_ms is None else float(now_ms)
    est = max(0, tick - int(max(0.0, now - kill_ms) / 50))       # 1 tick = 50 ms
    t.confirmed_tick = est
    src = "hunt" if out.get("source", "hunt") == "hunt" else "vlm"
    return record_kill(name, out["pos"], est, victim=out.get("target"), escaped=bool(out.get("escaped")), source=src)


def in_cooldown(name: str, tick: int) -> bool:
    """JS が確かめたキルから kill_cooldown の間か"""
    c = track(name).confirmed_tick
    return c is not None and _cfg.kill_cooldown > 0 and 0 <= tick - c < _cfg.kill_cooldown


def active_site(name: str, tick: int) -> Optional[Site]:
    s = track(name).site
    if s is None or s.over or tick - s.tick > _cfg.avoid_ticks:
        return None
    return s


def near_active_site(name: str, tick: int, pos) -> bool:
    s = active_site(name, tick)
    return s is not None and _hdist(s.pos, pos) <= _cfg.avoid_radius


def site_line(name: str, tick: int) -> Optional[str]:
    s = active_site(name, tick)
    if s is None:
        return None
    who = f"{s.victim} " if s.victim else ""
    room = _room(s.pos)
    return (f"KILL SITE: you killed {who}in {room} at ({s.pos[0]:.0f}, {s.pos[2]:.0f}) {max(0, tick - s.tick)} ticks ago. "
            f"Stay at least {_cfg.avoid_radius:.0f} blocks away from it and do not fake tasks or wander near {room}: "
            f"being seen near the body is the easiest way to get caught (unless you deliberately choose to self-report).")


def set_escape_points(name: str, points: Sequence[Sequence[float]]) -> None:
    track(name).locs = [tuple(float(v) for v in p) for p in points]


def escape_point(name: str, kill_pos, own_pos) -> Optional[Tuple[float, float, float]]:
    """偽タスクの場所のうち、現場から avoid_radius 以上離れていて、今いる場所から一番近いところ"""
    locs = track(name).locs
    far = [p for p in locs if _hdist(p, kill_pos) >= _cfg.avoid_radius]
    if not far:
        far = sorted(locs, key=lambda p: -_hdist(p, kill_pos))[:1]
    if not far:
        return None
    return min(far, key=lambda p: _hdist(p, own_pos if own_pos is not None else kill_pos))


def build_escape_js(name: str, point, room: str) -> str:
    x, y, z = point
    say = f"I am leaving the kill site and walking to {room} so nobody sees me near the body"
    return (
        f"console.log('[ARIA_SAY:' + bot.username + '] ' + {json.dumps(say)});\n"
        f"{ESCAPE_MARK} {{\n"
        f"  const goal = bot.pathfinder.goto(new GoalNear({x:.1f}, {y:.1f}, {z:.1f}, 2)).catch(() => {{}});\n"
        f"  await Promise.race([goal, bot.waitForTicks({int(_cfg.escape_ticks)})]);\n"
        f"  try {{ bot.pathfinder.setGoal(null); }} catch (e) {{}}\n"
        f"  console.log('[KillSite] ' + {json.dumps(name)} + ' escaped toward ' + {json.dumps(room)});\n"
        f"}}\n"
        f"await aiEscape(bot);"
    )


# ── 取り付け ─────────────────────────────────────────────────────────

def _wrap_update(name: str, sb: Any, hunt_outcome=None) -> None:
    orig = getattr(sb, "update", None)
    if not callable(orig) or getattr(orig, "_kill_site", False):
        return

    def update(game_state, *a, **k):
        res = orig(game_state, *a, **k)
        try:
            on_update(name, game_state, getattr(sb, "teammate", None))
            if hunt_outcome is not None:
                on_outcome(name, game_state, hunt_outcome(name))
            tick = int(getattr(game_state, "tick", 0) or 0)
            # CT の見張り：キルの直後に atk_ready が 1 のまま届いても、CT の間は 0 として扱う
            if getattr(sb, "_attack_ready", False) and in_cooldown(name, tick):
                sb._attack_ready = False
                try:
                    game_state.attack_ready = False
                except Exception:
                    pass
                t = track(name)
                if t.confirmed_tick is not None and getattr(t, "_warned", None) != t.confirmed_tick:
                    t._warned = t.confirmed_tick  # type: ignore[attr-defined]
                    print(f"[KillSite] {name}: キルの後なのに atk_ready=1 が届いた。CT の間（tick {t.confirmed_tick}"
                          f"+{_cfg.kill_cooldown}）は 0 として扱う")
        except Exception as e:  # noqa: BLE001
            print(f"[KillSite] {name}: 検知に失敗した（{type(e).__name__}: {e}）")
        return res

    update._kill_site = True  # type: ignore[attr-defined]
    sb.update = update


def _wrap_summary(name: str, sb: Any) -> None:
    orig = getattr(sb, "summarize_for_context", None)
    if not callable(orig) or getattr(orig, "_kill_site", False):
        return

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        try:
            line = site_line(name, int(getattr(sb, "tick", 0) or 0))
            if line and isinstance(text, str):
                return f"{text}\n{line}"
        except Exception:
            pass
        return text

    summarize_for_context._kill_site = True  # type: ignore[attr-defined]
    # human_view が「--human-view が入っているか」をこの印で見るので、引き継ぐ
    if getattr(orig, "_human_view", False):
        summarize_for_context._human_view = True  # type: ignore[attr-defined]
    sb.summarize_for_context = summarize_for_context


def _wrap_run(agent: Any, name: str, sb: Any, hunt_outcome=None) -> None:
    orig = getattr(agent, "run", None)
    if not callable(orig) or getattr(orig, "_kill_site", False):
        return

    def run(*a, **k):
        action = orig(*a, **k)
        try:
            tick = int(getattr(sb, "tick", 0) or 0)
            s = active_site(name, tick)
            if s is None or s.escaped:
                return action
            out = hunt_outcome(name) if hunt_outcome else None
            if out and out.get("result") == "killed" and out.get("pos") and _hdist(out["pos"], s.pos) <= 8:
                record_kill(name, out["pos"], s.tick, victim=out.get("target"),
                            escaped=bool(out.get("escaped")), source="hunt")
            if s.escaped or getattr(sb, "phase", 0) not in (0, None):
                return action
            if getattr(agent, "_last_mode", "") == "REPORT":   # 自分で通報すると決めた（self-report）なら邪魔しない
                s.escaped = True
                print(f"[KillSite] {name}: 自分で通報する（self-report）ので、逃げる JS には差し替えない")
                return action
            code = getattr(action, "code", None)
            if not isinstance(code, str) or not code.strip():
                return action                 # JS が動いている間（RESUME）は、次の新しい JS で差し替える
            p = escape_point(name, s.pos, getattr(sb, "own_position", None))
            if p is None:
                return action
            action.code = build_escape_js(name, p, _room(p))
            s.escaped = True
            print(f"[KillSite] {name}: 次の行動を、現場から {_room(p)} {p} へ逃げる JS に差し替えた")
        except Exception as e:  # noqa: BLE001
            print(f"[KillSite] {name}: 逃げる JS を作れなかった（{type(e).__name__}: {e}）")
        return action

    run._kill_site = True  # type: ignore[attr-defined]
    agent.run = run


def install(agents: Sequence[Any], cfg: Optional[KillSiteConfig] = None, hunt_outcome=None) -> List[str]:
    """インポスターに取り付ける。hunt_outcome は名前 → 狩りの JS の最後の結果（hunt.last_outcome）"""
    global _cfg
    if cfg is not None:
        _cfg = cfg
    from mineland.aria.fake_task import parse_locations
    with _lock:
        _tracks.clear()
    done = []
    for a in agents:
        if getattr(a, "role", None) != "imposter":
            continue
        name = getattr(a, "bot_name", "?")
        sb = getattr(a, "state_builder", None)
        if sb is None:
            continue
        pm = getattr(getattr(a, "mission_module", None), "personal_message", None)
        set_escape_points(name, [(x, y, z) for x, y, z in parse_locations(pm).values()])
        _wrap_update(name, sb, hunt_outcome)
        _wrap_summary(name, sb)
        _wrap_run(a, name, sb, hunt_outcome)
        done.append(name)
    return done
