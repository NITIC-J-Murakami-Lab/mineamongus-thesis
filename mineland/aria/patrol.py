"""インポスターの探索：タスクの場所を巡回する（既定で入る。--official-explore で公式のまま）。

公式の MoveModule は、LLM が「近づく相手の名前」か「wander」を選び、codegen の LLM が JS を書く。
game3 では、キルできる時間の 6 割以上を「誰も見えないので隣の部屋へ」の探索に使い、クルーが見えていたのは 1〜2 割だった。
クルーはタスクのたびにボタンの前で 90 秒止まるので、人間のインポスターはタスクの場所を回って一人でいるクルーを探す。

1. 候補：インポスターは personal message で 20 か所のタスクの場所を全部知っている。各場所に点をつけ、上位 3 つを
   patrol1〜3 として LLM に見せる（判断は LLM に残す。相手の名前を選べば公式どおり）
     + 最近クルーを見た場所の近く（自分の目で見たものだけ）
     + しばらく見に行っていない場所
     - 遠い場所
     - 相棒（もう一人のインポスター）を最近見た場所の近く（手分けする。相棒の位置は自分の目で見たときだけ。
       インポスター同士は試合中に話せないので、人間と同じく見えた情報だけを使う）
     × 自分のキルの現場の近く（kill_site が避けている間）
2. LLM が patrolN か wander を選んだら、codegen の LLM を呼ばずに決まった JS を使う：その場所へ歩き、途中で
   仲間以外のプレイヤーが見えたら止まる（次の判断でキルを考えられる）。着いたら 90° ずつ 3 回見回す。
3. 選んだ候補と点を [Patrol] でログに出し、history/system/patrol.jsonl に残す。
"""

from __future__ import annotations

import json
import math
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

Pos = Tuple[float, float, float]


@dataclass
class PatrolConfig:
    options: int = 3                 # LLM に見せる候補の数
    crew_radius: float = 12.0        # クルーを見た位置がこの距離以内なら、その場所の近くで見たとみなす
    crew_memory: int = 1200          # クルーを見た記録が効く長さ（tick）
    checked_radius: float = 8.0      # この距離まで行ったら、その場所は見に行ったとみなす
    stale_ticks: int = 1200          # 見に行ってからこの tick で「しばらく見ていない」になる
    mate_radius: float = 15.0        # 相棒を見た位置からこの距離以内の場所は後回し
    mate_memory: int = 300
    here_radius: float = 6.0         # 今いる場所の近くは候補にしない
    walk_ticks: int = 400            # 巡回の JS で歩く長さの上限（bot_manager は 30 秒で打ち切る）
    stop_range: float = 14.0         # 歩く途中、この距離以内に仲間以外が見えたら止まる
    w_crew: float = 1.5
    w_stale: float = 1.0
    w_mate: float = 1.0
    dist_scale: float = 60.0         # 距離の減点：hd / dist_scale


@dataclass
class _Memory:
    locs: Dict[int, Pos] = field(default_factory=dict)
    crew_seen: Dict[int, Tuple[int, str]] = field(default_factory=dict)   # 場所 → (tick, 名前)
    checked: Dict[int, int] = field(default_factory=dict)                 # 場所 → 見に行った tick
    mate_seen: Optional[Tuple[int, Pos]] = None
    options: List[dict] = field(default_factory=list)                     # 今見せている候補


_cfg = PatrolConfig()
_mem: Dict[str, _Memory] = {}
_lock = threading.Lock()
_log_path: Optional[Path] = None

PATROL_RE = re.compile(r"^patrol\s*([1-9])$", re.I)
_TARGET_RE = re.compile(r"Navigate toward '([^']*)'")


def _hdist(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[2]) - float(b[2]))


def _room(pos) -> str:
    try:
        from mineland.aria.recorder.rooms import room_of
        return room_of(pos) or "?"
    except Exception:
        return "?"


def memory(name: str) -> _Memory:
    with _lock:
        return _mem.setdefault(name, _Memory())


# ── 1. 見たものを覚える ───────────────────────────────────────────────

def observe(name: str, tick: int, me: Optional[Pos], players: Sequence[Any], mate: Optional[str]) -> None:
    """state_builder.update の後に呼ぶ。見えている人（human_view なら視界の中だけ）と、自分の位置を覚える"""
    m = memory(name)
    if me is not None:
        for i, loc in m.locs.items():
            if _hdist(me, loc) <= _cfg.checked_radius:
                m.checked[i] = tick
    for p in players or []:
        pname = getattr(p, "name", None)
        pos = getattr(p, "position", None)
        if not pname or pos is None or pname == name:
            continue
        pos = tuple(float(x) for x in pos)
        if pname == mate:
            m.mate_seen = (tick, pos)
            continue
        for i, loc in m.locs.items():
            if _hdist(pos, loc) <= _cfg.crew_radius:
                m.crew_seen[i] = (tick, pname)


# ── 2. 候補を選ぶ ─────────────────────────────────────────────────────

def _avoid_site(name: str, tick: int, loc: Pos) -> bool:
    try:
        from mineland.aria import kill_site
        return kill_site.near_active_site(name, tick, loc)
    except Exception:
        return False


def score(name: str, tick: int, me: Pos, i: int) -> Optional[dict]:
    m = memory(name)
    loc = m.locs[i]
    hd = _hdist(me, loc)
    if hd < _cfg.here_radius or _avoid_site(name, tick, loc):
        return None
    crew = 0.0
    seen = m.crew_seen.get(i)
    if seen is not None and tick - seen[0] < _cfg.crew_memory:
        crew = 1.0 - (tick - seen[0]) / _cfg.crew_memory
    last = m.checked.get(i)
    stale = 1.0 if last is None else min(1.0, (tick - last) / _cfg.stale_ticks)
    mate = 0.0
    if m.mate_seen is not None and tick - m.mate_seen[0] < _cfg.mate_memory \
            and _hdist(m.mate_seen[1], loc) <= _cfg.mate_radius:
        mate = 1.0
    s = _cfg.w_crew * crew + _cfg.w_stale * stale - _cfg.w_mate * mate - hd / _cfg.dist_scale
    return {"id": i, "pos": loc, "room": _room(loc), "dist": round(hd, 1), "score": round(s, 3),
            "crew": seen[1] if crew > 0 else None, "crew_age": tick - seen[0] if crew > 0 else None,
            "checked_age": None if last is None else tick - last, "mate_near": bool(mate)}


def choose(name: str, tick: int, me: Optional[Pos]) -> List[dict]:
    m = memory(name)
    if me is None or not m.locs:
        m.options = []
        return []
    cands = [c for c in (score(name, tick, me, i) for i in m.locs) if c is not None]
    cands.sort(key=lambda c: -c["score"])
    m.options = cands[:_cfg.options]
    for k, c in enumerate(m.options, 1):
        c["key"] = f"patrol{k}"
    return m.options


def option_line(c: dict) -> str:
    x, y, z = (int(round(v)) for v in c["pos"])
    notes = []
    if c["crew"]:
        notes.append(f"you saw {c['crew']} near here {c['crew_age']} ticks ago")
    notes.append("you have not checked it yet" if c["checked_age"] is None
                 else f"you last checked it {c['checked_age']} ticks ago")
    if c["mate_near"]:
        notes.append("your fellow imposter was recently near here")
    return f"  {c['key']}: task spot {c['id']} in {c['room']} ({x}, {y}, {z}), {c['dist']:.0f} blocks away — " \
           + "; ".join(notes)


def context_text(options: Sequence[dict]) -> str:
    if not options:
        return ""
    return ("\n\n[PATROL OPTIONS]\nCrewmates stand still for about 90 seconds at task buttons, so visiting task spots "
            "is the best way to find a crewmate who is alone. If no crewmate is worth approaching right now, set "
            "target_player to one of these instead of 'wander':\n" + "\n".join(option_line(c) for c in options))


def resolve(name: str, target: str) -> Optional[dict]:
    """LLM の target を候補に直す。patrolN はその候補、wander は一番上。名前なら None（公式どおり）"""
    opts = memory(name).options
    if not opts:
        return None
    t = (target or "").strip().strip("'\"")
    m = PATROL_RE.match(t)
    if m:
        k = int(m.group(1))
        return opts[k - 1] if k <= len(opts) else opts[0]
    if t.lower() in ("wander", "", "explore", "none"):
        return opts[0]
    return None


# ── 3. 巡回の JS ─────────────────────────────────────────────────────

def build_patrol_js(name: str, mate: Optional[str], option: dict) -> str:
    from mineland.aria import human_view as hv
    x, y, z = option["pos"]
    say = f"I am heading to the task spot in {option['room']} to look around"
    c = _cfg
    return (
        f"console.log('[ARIA_SAY:' + bot.username + '] ' + {json.dumps(say)});\n"
        f"async function patrolTaskSpot(bot) {{\n"
        f"{hv._JS_HELPERS}"
        f"  const ME = {json.dumps(name)}, MATE = {json.dumps(mate or '')};\n"
        f"  const log = (m) => console.log('[Patrol] ' + ME + ': ' + m);\n"
        f"  const crewInView = () => _players().find(e => e.username !== MATE && _dist(e) <= {c.stop_range}"
        f" && _canSee(e, true));\n"
        f"  let spotted = null;\n"
        f"  const watch = setInterval(() => {{ const e = crewInView();"
        f" if (e && !spotted) {{ spotted = e.username; bot.pathfinder.setGoal(null); }} }}, 250);\n"
        f"  const limit = setTimeout(() => bot.pathfinder.setGoal(null), {int(c.walk_ticks) * 50});\n"
        f"  try {{ await bot.pathfinder.goto(new GoalNear({x:.1f}, {y:.1f}, {z:.1f}, 2)); }} catch (err) {{}}\n"
        f"  clearInterval(watch); clearTimeout(limit);\n"
        f"  if (spotted) {{ log('歩く途中で ' + spotted + ' が見えたので止まった'); return; }}\n"
        f"  for (let i = 0; i < 3; i++) {{\n"
        f"    await bot.look(bot.entity.yaw + Math.PI / 2, 0);\n"
        f"    await bot.waitForTicks(8);\n"
        f"    const e = crewInView();\n"
        f"    if (e) {{ log('task spot {option['id']} で ' + e.username + ' が見えた'); return; }}\n"
        f"  }}\n"
        f"  log('task spot {option['id']} には誰もいなかった');\n"
        f"}}\n"
        f"await patrolTaskSpot(bot);"
    )


# ── 取り付け ─────────────────────────────────────────────────────────

class _ChainWithPatrol:
    """MoveModule._chain の代わり。invoke の直前に、人間側のメッセージの最後へ候補を足す"""

    def __init__(self, chain: Any, name: str):
        self._inner = chain
        self._name = name

    def invoke(self, messages, *a, **k):
        text = context_text(memory(self._name).options)
        if text and messages:
            msg = messages[-1]
            content = getattr(msg, "content", None)
            try:
                if isinstance(content, str):
                    msg.content = content + text
                elif isinstance(content, list) and content and isinstance(content[0], dict):
                    content[0]["text"] = str(content[0].get("text", "")) + text
            except Exception:
                pass
        return self._inner.invoke(messages, *a, **k)

    def __getattr__(self, item):
        return getattr(self._inner, item)


def _record(name: str, tick: int, target: str, chosen: Optional[dict]) -> None:
    opts = memory(name).options
    if chosen is not None:
        print(f"[Patrol] {name} → {chosen['key']}（LLM: {target}）: task spot {chosen['id']} {chosen['room']}、"
              f"{chosen['dist']:.0f} ブロック、点 {chosen['score']}")
    if _log_path is not None:
        try:
            with _log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"tick": tick, "who": name, "target": target,
                                    "chosen": chosen and chosen["key"], "options": opts},
                                   ensure_ascii=False) + "\n")
        except Exception:
            pass


def _wrap(agent: Any, name: str, mate_of) -> bool:
    mm = getattr(agent, "move_module", None)
    sb = getattr(agent, "state_builder", None)
    cg = getattr(mm, "_codegen", None)
    if mm is None or sb is None or cg is None or getattr(mm, "_patrol", False):
        return False
    from mineland.aria.fake_task import parse_locations
    m = memory(name)
    m.locs = {i: tuple(float(v) for v in p)
              for i, p in parse_locations(getattr(mm, "personal_message", None)).items()}
    if not m.locs:
        return False
    if not isinstance(getattr(mm, "_chain", None), _ChainWithPatrol):
        mm._chain = _ChainWithPatrol(mm._chain, name)

    orig_update = sb.update

    def update(game_state, *a, **k):
        res = orig_update(game_state, *a, **k)
        try:
            if (getattr(game_state, "phase", 0) or 0) == 0:
                observe(name, int(getattr(game_state, "tick", 0) or 0), getattr(game_state, "own_position", None),
                        getattr(game_state, "visible_players", None) or [], mate_of(sb))
        except Exception as e:
            print(f"[Patrol] {name}: 記録に失敗 {e}")
        return res

    sb.update = update

    orig_run = mm.run

    def run(raw_obs, game_state, *a, **k):
        try:
            choose(name, int(getattr(game_state, "tick", 0) or 0), getattr(game_state, "own_position", None))
        except Exception as e:
            print(f"[Patrol] {name}: 候補を選べなかった {e}")
            memory(name).options = []
        return orig_run(raw_obs, game_state, *a, **k)

    mm.run = run

    orig_gen = cg.generate

    def generate(plan_text, *a, **k):
        mt = _TARGET_RE.search(str(plan_text))
        target = mt.group(1) if mt else ""
        chosen = resolve(name, target)
        tick = int(k.get("tick") or 0)
        _record(name, tick, target, chosen)
        if chosen is not None:
            try:
                from mineland.sim.data.action import Action
                return Action(Action.NEW, build_patrol_js(name, mate_of(sb), chosen))
            except Exception as e:
                print(f"[Patrol] {name}: 巡回の JS を作れなかった {e}")
        return orig_gen(plan_text, *a, **k)

    cg.generate = generate
    mm._patrol = True
    return True


def install(agents: Sequence[Any], cfg: Optional[PatrolConfig] = None,
            log_path: Optional[str] = None) -> List[str]:
    """インポスターの MoveModule に取り付ける（human_view より後に呼ぶ）"""
    global _cfg, _log_path
    if cfg is not None:
        _cfg = cfg
    _log_path = Path(log_path) if log_path else None
    with _lock:
        _mem.clear()
    done = []
    for a in agents:
        if getattr(a, "role", None) != "imposter":
            continue
        name = getattr(a, "bot_name", "?")
        if _wrap(a, name, lambda sb: getattr(sb, "teammate", None)):
            done.append(name)
    return done
