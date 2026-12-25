"""MineLand の環境を包んで、step() のたびに全員の観測を記録係に渡す。

公式の試合スクリプト（scripts/amongus_2_imposter_6_crewmates_Aria.py など）は、
エージェントが考えるステップのほかに、コードの実行を待つ RESUME のステップでも mland.step() を呼ぶ。
移動中の観測もすべて拾うため、エージェントの run() ではなく mland.step() の後ろで記録する。

組み込み（スクリプト側の変更はこれだけ）:

    from mineland.aria.recorder import RecordingEnv, RunHistory

    history = RunHistory(run_dir, roles={c["name"]: c["role"] for c in CHARACTERS})
    mland = RecordingEnv(mland, history, names=agents_name, agents=agents)
    ...
    mland.close()   # 試合の終わり。truth.md を作る

記録の途中で例外が起きても、試合は止めない（警告を出して、その観測だけ捨てる）。
"""

from __future__ import annotations

import math
import re
import sys
import threading
import traceback
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..human_view import filter_corpses
from .recorder import ActionRecorder, RecorderConfig
from .rooms import distance, room_of
from .store import RunHistory


# サーバーの正式な投票の結果（公式の env_adapter の VOTE_REVEAL_RE / VOTE_SKIPPED_TEXT を、文の途中でも拾えるようにしたもの）
_VOTE_REVEAL = re.compile(r"\b([A-Za-z0-9_]+) was (?:a|an) (Crewmate|Imposter)\b", re.I)
_VOTE_SKIP = re.compile(r"No one was ejected", re.I)
_PLAYER_CHAT = re.compile(r"<[A-Za-z0-9_]+>")

CALL_WINDOW_TICKS = 1200    # 緊急会議を開くと決めてから始まるまでの上限（brain/emergency.py と同じ）
BUTTON_POS = (87, 66, 76)   # 緊急会議のボタン（公式の env_adapter.EMERGENCY_BUTTON_POS と同じ）


def _raw_corpses(obs: Any) -> list:
    """観測の target_entities の死体（armor_stand）を、in_sight と距離つきで返す（壁越しに見えていないかを後で確かめる用）"""
    out = []
    for e in _raw(obs, "target_entities") or []:
        get = (lambda k, d=None: e.get(k, d)) if isinstance(e, dict) else (lambda k, d=None: getattr(e, k, d))
        if get("name") != "armor_stand":
            continue
        p = get("position")
        if isinstance(p, dict):
            pos = [p.get("x"), p.get("y"), p.get("z")]
        elif p is not None and hasattr(p, "x"):
            pos = [p.x, p.y, p.z]
        else:
            pos = [get("x"), get("y"), get("z")]
        try:
            pos = [round(float(v), 1) for v in pos]
        except (TypeError, ValueError):
            pos = None
        d = get("distance")
        rec = {"pos": pos, "dist": round(float(d), 1) if isinstance(d, (int, float)) else None,
               "in_sight": get("in_sight")}
        if get("sight") is not None:
            rec["sight"] = get("sight")   # 直した observation_utils.js だけが出す、見えない理由
        out.append(rec)
    return out


# track.jsonl の "raw" に残す、観測の元の値（公式の env_adapter が読む得点板の値）
_RAW_KEYS = ("tick", "phase", "ghost", "atk_ready", "attack_ready", "doing_mission", "talk", "meeting_1min",
             "reported_id")
# サーバーの通報の知らせ「(SERVER) X reported Y's body!」（観測に届かないことが多い。届けば使う）
_REPORT_TEXT = re.compile(r"\b([A-Za-z0-9_]+)\s+reported\s+([A-Za-z0-9_]+?)(?:'s)?\s+body")


def _raw(obs: Any, key: str) -> Any:
    if isinstance(obs, dict):
        return obs.get(key)
    getter = getattr(obs, "get", None)
    if callable(getter):
        try:
            return getter(key)
        except Exception:
            pass
    return getattr(obs, key, None)


def _attr(o: Any, name: str) -> Any:
    """getattr。途中の wrapper が例外を投げても None を返す。"""
    if o is None:
        return None
    try:
        return getattr(o, name, None)
    except Exception:
        return None


def _plain(v: Any) -> Any:
    """JSON に書ける形にする（Event などのオブジェクトは辞書か文字列に）。"""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    d = getattr(v, "__dict__", None)
    if isinstance(d, dict):
        return {k: _plain(x) for k, x in d.items() if not k.startswith("_")}
    return str(v)


def _default_adapter_factory(name: str, player_id_map: Optional[dict] = None):
    from mineland.aria.env_adapter import AmongUsEnvAdapter  # 公式実装（Docker の中）にある
    return AmongUsEnvAdapter(name, player_id_map) if player_id_map else AmongUsEnvAdapter(name)


def _id_map_of(agents: Optional[Sequence[Any]]) -> Dict[str, int]:
    """エージェントの player_id_map（名前 → 番号）。公式の env_adapter の初期値は4人分しかないので、
    スクリプトがエージェントに渡した8人分を使う"""
    for a in agents or []:
        for holder in (_attr(a, "env_adapter"), _attr(a, "vote_module"), a):
            m = _attr(holder, "player_id_map")
            if isinstance(m, dict) and m:
                return {str(k): int(v) for k, v in m.items()}
    return {}


class RecordingEnv:
    def __init__(self, env: Any, history: RunHistory, names: Sequence[str],
                 agents: Optional[Sequence[Any]] = None,
                 config: Optional[RecorderConfig] = None,
                 adapter_factory: Callable[[str], Any] = _default_adapter_factory):
        self._env = env
        self.history = history
        self.names = list(names)
        self.agents = list(agents) if agents is not None else None
        self.recorders: Dict[str, ActionRecorder] = {
            n: ActionRecorder(n, history.roles.get(n, "crewmate"), history, config) for n in self.names
        }
        self._id_map = _id_map_of(self.agents)
        if adapter_factory is _default_adapter_factory:
            self._adapters = {n: _default_adapter_factory(n, self._id_map or None) for n in self.names}
        else:
            self._adapters = {n: adapter_factory(n) for n in self.names}
        self._id_to_name = {v: k for k, v in self._id_map.items()}
        self._reported_prev: Dict[str, Any] = {}   # 名前 → 前の観測の reported_id
        self._last_report: Optional[dict] = None   # 最後に知らせた通報（同じ通報を何度も知らせない）
        self._plan_seen = {n: 0 for n in self.names}  # planner._history のどこまで書き出したか
        self._server_seen = 0                          # server_manager.outputs のどこまで書き出したか
        self._last_tick = 0
        self.config = config or RecorderConfig()
        self._prev: Dict[str, dict] = {}               # 名前 → 前の観測の {ghost, phase, pos}
        # 名前 → 最近の観測（tick・phase・ghost・位置・kill モジュールとプランナーの狙い）。
        # 犯人の判定は、ゴーストになった瞬間ではなく、その前の観測で行う（ゴーストの知らせは遅れて届くことがあり、
        # 試合の終わりには全員が待機場所へテレポートされるため）
        self._snaps: Dict[str, deque] = {n: deque(maxlen=3000) for n in self.names}
        self._dead_names: set = set()       # 死亡・追放として扱い済みの人
        self._ejected_names: set = set()    # 投票で追放された（される）人
        self._meeting_start: Optional[int] = None  # 今の会議が始まった tick（探索中は None）
        self._meeting_voted = False                # 今の会議の投票の結果が届いたか
        self._meeting_count = 0                    # これまでに始まった会議の数
        self._vote_delivered: Dict[int, tuple] = {}  # 会議の番号 → 書いた投票の結果（同じ結果を何度も書かない）
        self._errors = 0
        self._lock = threading.Lock()
        self._kill_decisions: Dict[str, List[dict]] = {n: [] for n in self.names}  # キルの実行を決めた記録
        self._calls: List[tuple] = []                 # (tick, 名前, 理由)：緊急会議を開くと決めた記録
        self._opener: Optional[tuple] = None          # (会議の tick, (開いた人, 理由) か None)。最後に調べた緊急会議
        for r in self.recorders.values():
            r.opener_of = self._opener_of
        # キルの待ち時間（CT）の手がかり。atk_ready は1人ずつで、キルすると数分以内に 1→0 になり、
        # キルのちょうど cooldown_ticks 後に 0→1（atk_ready_up）に戻る
        self._atk_prev: Dict[str, Optional[bool]] = {}
        self._drops: Dict[str, List[int]] = {n: [] for n in self.names}   # atk_ready が 1→0 になった tick
        self._ups: Dict[str, set] = {n: set() for n in self.names}         # atk_ready_up の tick
        self._kills: Dict[str, List[int]] = {n: [] for n in self.names}   # 犯人と決まったキルの tick
        self._pending: List[dict] = []                                     # 犯人がまだ決まらないキル
        self._vote_pending: Optional[dict] = None   # スクリプトが数えた仮の投票の結果（正式な結果を待っている）
        self._vote_auth_tick: Optional[int] = None  # 最後にサーバーの正式な投票の結果が届いた tick
        self._bodies: List[dict] = []              # 次の会議までの死体 {victim, pos, killers（決まっていなければ None）}
        for n, r in self.recorders.items():
            r.body_owner = lambda pos, _n=n: self.body_owner(_n, pos)
        self._near_watch: List[dict] = []           # キルのすぐ後に、犯人から誰が見えるかを見ている分
        self._sight_listeners: List[Callable[[str, dict], None]] = []   # キルの目撃を知らせる先（kill_witness.py）
        self._vote_listeners: List[Callable[[dict], None]] = []  # 投票の結果を知らせる先（会議サーバーなど）
        for i, n in enumerate(self.names):
            self._hook_memory(i, n)
            self._hook_state_builder(i, n)

    def step(self, *args: Any, **kwargs: Any):
        result = self._env.step(*args, **kwargs)
        try:
            self.record(result[0], result[1] if len(result) > 1 else None, _actions_of(args, kwargs))
        except Exception:  # 記録のせいで試合を止めない
            self._warn()
        return result

    def record(self, obs_list: Sequence[Any], code_info: Optional[Sequence[Any]] = None,
               actions: Optional[Sequence[Any]] = None) -> None:
        """code_info・actions は step() の結果と引数（各人のコードが動いているか、新しいコードを渡したか）。
        track.jsonl に残し、探索の1ステップの長さや、行動を終えて待たされていた時間を調べるのに使う（step_stats.py）。"""
        # 1. 全員の観測を先に読む（キルの判定には全員の位置と狙いが要る）
        states: Dict[str, Any] = {}
        for i, name in enumerate(self.names):
            if i >= len(obs_list) or obs_list[i] is None:
                continue
            try:
                states[name] = self._adapters[name].parse_obs(obs_list[i])
                # 死体も、人と同じく見えている（in_sight）ものだけを記録する（公式の adapter は死体の in_sight を捨てる）
                filter_corpses(states[name], obs_list[i])
                self._last_tick = max(self._last_tick, int(getattr(states[name], "tick", 0) or 0))
            except Exception:
                self._warn(name)
        plans = {}
        for i, name in enumerate(self.names):
            try:
                plans[name] = self._plan_of(i, name)
            except Exception:
                self._warn(name)

        try:
            self._scan_vote_text(obs_list)
        except Exception:
            self._warn("vote")
        try:
            self._scan_reports(obs_list, states)
        except Exception:
            self._warn("report")

        # 2. 探索中にゴーストになった人がいれば、犯人を決めて犯人の記録に書く。
        #    決まらなかったキルは、キルの待ち時間（atk_ready）の変化から後で確定する
        try:
            self._update_cooldowns(obs_list, states)
            self._resolve_kills(states, plans)
            self._resolve_pending()
            self._watch_after_kill(states)
        except Exception:
            self._warn("kill")

        # 最近の観測を残す（次の観測でゴーストになったときの判定に使う）
        for i, name in enumerate(self.names):
            st = states.get(name)
            if st is None:
                continue
            plan = plans.get(name) or {}
            self._snaps[name].append({
                "tick": int(getattr(st, "tick", 0) or 0), "phase": int(getattr(st, "phase", 0) or 0),
                "ghost": bool(getattr(st, "is_ghost", False)), "pos": getattr(st, "own_position", None),
                "kill_target": self._kill_target_of(i),
                "sees": {p.name: tuple(p.position) for p in getattr(st, "visible_players", None) or []
                         if getattr(p, "in_sight", True) and getattr(p, "position", None) is not None
                         and getattr(p, "name", None)},
                "plan_mode": str(plan.get("mode", "")).lower() or None, "plan_target": plan.get("target"),
            })

        # 3. 各自の記録係に観測を渡す
        for i, name in enumerate(self.names):
            if name not in states:
                continue
            try:
                obs, state = obs_list[i], states[name]
                tick = int(getattr(state, "tick", 0) or 0)
                self._last_tick = max(self._last_tick, tick)
                raw_events = _raw(obs, "event") or []
                if raw_events:
                    self.history.write_events(name, tick, [_plain(e) for e in raw_events])
                extra = {"raw": {k: _plain(_raw(obs, k)) for k in _RAW_KEYS if _raw(obs, k) is not None},
                         "kill_target": self._kill_target_of(i)}
                rc = _raw_corpses(obs)
                if rc:
                    extra["raw_corpses"] = rc   # 見えていない（in_sight でない）ものも含めた、観測の中の死体
                running = _running_of(code_info, i)
                if running is not None:
                    extra["running"] = running
                act = _action_type_of(actions, i)
                if act is not None:
                    extra["action"] = act
                self.recorders[name].observe(state, self._mode_of(i), plans.get(name), extra)
            except Exception:
                self._warn(name)
        try:
            self._record_server()
        except Exception:
            self._warn("server")
        try:
            self._flush_vote()
        except Exception:
            self._warn("vote")

    def _hook_memory(self, i: int, name: str) -> None:
        """エージェントの memory.add_module_entry を横から写し取る（元の処理はそのまま呼ぶ）。

        公式の kill モジュールは、キルの実行を決めると memory.add_module_entry("kill", {"killable": True,
        "target": ..., "tick": ...}) を書いてから、キルの JS を出す。これは記憶の方式が none でも呼ばれるので、
        ここで写し取れば、どの設定でも「誰がキルを実行したか」が分かる。
        ほかのモジュールの判断（キルの見送り、監視など）も modules.jsonl に残す。
        """
        if not self.agents or i >= len(self.agents):
            return
        mem = getattr(self.agents[i], "memory", None)
        orig = getattr(mem, "add_module_entry", None)
        if not callable(orig) or getattr(orig, "_recorder_hook", False):
            return

        def add_module_entry(module_name, entry, *args, **kwargs):
            try:
                rec = _plain(entry) if isinstance(entry, dict) else {"value": _plain(entry)}
                self.history.write_module(name, str(module_name), rec)
                if module_name == "kill" and isinstance(entry, dict) and entry.get("killable"):
                    with self._lock:
                        self._kill_decisions[name].append(rec)
                if module_name == "emergency" and isinstance(entry, dict) and entry.get("action") == "call":
                    with self._lock:
                        self._calls.append((int(entry.get("tick") or 0), name, str(entry.get("reasoning") or "")))
            except Exception:
                self._warn(name)
            return orig(module_name, entry, *args, **kwargs)

        add_module_entry._recorder_hook = True
        try:
            setattr(mem, "add_module_entry", add_module_entry)
        except Exception:
            self._warn(name)

    def _opener_of(self, tick: int) -> Optional[tuple]:
        """tick に始まった緊急会議を開いた (人, 理由)。分からなければ None（人間が押したときなど）。

        サーバーは「緊急会議が始まった」としか知らせないので、直前に開くと決めた人とみなす。何人もいたら、始まる直前に
        ボタンにいちばん近かった人（brain/emergency.py と同じ決め方）。全員の記録で同じ答えにする。"""
        if self._opener and abs(tick - self._opener[0]) <= 100:
            return self._opener[1]
        with self._lock:
            calls = {n: (t, why) for t, n, why in self._calls if tick - CALL_WINDOW_TICKS <= t <= tick}
            self._calls = []              # 使い終わった記録を、次の会議に持ち越さない

        def distance(n: str) -> float:
            pos = next((s["pos"] for s in reversed(self._snaps[n]) if s["phase"] == 0 and s["pos"]), None)
            return sum((float(a) - b) ** 2 for a, b in zip(pos, BUTTON_POS)) if pos else float("inf")

        who = min(calls, key=distance) if calls else None
        self._opener = (tick, (who, calls[who][1]) if who else None)
        return self._opener[1]

    def _hook_state_builder(self, i: int, name: str) -> None:
        """エージェントの state_builder._process_event を横から写し取る（元の処理はそのまま呼ぶ）。

        公式スクリプトは、会議のあとに各自の投票先を数えた「仮の投票の結果」を、観測を通さずに
        state_builder._process_event(GameEvent(type="vote_result", ...)) で直接渡している。
        それを拾って、記録係に投票の結果として書かせる。8人分同じものが届くが、記録係が会議ごとに1回だけ書く。
        """
        if not self.agents or i >= len(self.agents):
            return
        sb = getattr(self.agents[i], "state_builder", None)
        orig = getattr(sb, "_process_event", None)
        if not callable(orig) or getattr(orig, "_recorder_hook", False):
            return

        def _process_event(event, *args, **kwargs):
            try:
                if getattr(event, "type", None) == "vote_result":
                    data = dict(getattr(event, "data", {}) or {})
                    self._on_vote(data, authoritative=bool(data.get("authoritative")))
            except Exception:
                self._warn(name)
            return orig(event, *args, **kwargs)

        _process_event._recorder_hook = True
        try:
            setattr(sb, "_process_event", _process_event)
        except Exception:
            self._warn(name)

    def _on_vote(self, data: dict, authoritative: bool) -> None:
        """投票の結果を受け取る。正式な結果はすぐ書き、仮の結果は vote_wait_ticks だけ正式な結果を待つ。"""
        rec = {"tick": self._last_tick, "ejected": data.get("ejected"), "role": data.get("ejected_role"),
               "skipped": bool(data.get("skipped")) or not data.get("ejected"),
               "source": data.get("source") or ("server" if authoritative else "orchestration")}
        if not rec["skipped"] and rec["ejected"] in self.recorders:
            # 追放される人は、このあとゴーストになってもキルではない（仮の集計の段階から伝えておく）
            self._ejected_names.add(rec["ejected"])
            self.recorders[rec["ejected"]].expect_ejection()
        if authoritative:
            self._vote_pending = None
            self._vote_auth_tick = self._last_tick
            self._deliver_vote(rec)
        elif self._vote_auth_tick is None or self._last_tick - self._vote_auth_tick > 2000:
            self._vote_pending = self._vote_pending or rec

    def _flush_vote(self) -> None:
        p = self._vote_pending
        if p and self._last_tick - p["tick"] >= self.config.vote_wait_ticks:
            self._vote_pending = None
            self._deliver_vote(p)

    def add_vote_listener(self, fn: Callable[[dict], None]) -> None:
        """投票の結果が決まったら fn({"tick", "ejected", "role", "skipped", "source"}) を呼ぶ（会議サーバーへの連絡など）"""
        self._vote_listeners.append(fn)

    def _deliver_vote(self, v: dict) -> None:
        # 正式な結果の文は、観測した全員のイベントに入り、何ステップか続けて届くことがある。同じ会議の同じ結果は1回だけ
        key = (None, True) if v["skipped"] or not v["ejected"] else (v["ejected"], False)
        prev = self._vote_delivered.get(self._meeting_count)
        if prev == key:
            return
        self._vote_delivered[self._meeting_count] = key
        fix = prev is not None
        self._meeting_voted = True
        if not v["skipped"] and v["ejected"]:
            self._ejected_names.add(v["ejected"])
        for r in self.recorders.values():
            r.record_vote_result(v["tick"], v["ejected"], v["role"], v["skipped"], v["source"])
        for fn in self._vote_listeners:
            try:
                fn(dict(v))
            except Exception:
                self._warn("vote_listener")
        text = ("投票の結果、誰も追放されなかった" if key[1]
                else f"投票の結果、{v['ejected']} が追放された（{v['role']}）")
        self.history.write_system(v["tick"], "vote_result_fix" if fix else "vote_result",
                                  ("（訂正）" if fix else "") + text, dict(v, meeting=self._meeting_count))

    def _scan_reports(self, obs_list: Sequence[Any], states: Dict[str, Any]) -> None:
        """誰が通報したかを見つけて、全員の記録係に知らせる。

        MineLand のデータパックは、通報した人の得点板 reported_id にだけ被害者の番号を入れる（公式の bot_manager.js の
        説明では、これが通報者の正解）。サーバーの「X reported Y's body!」の文は観測に届かないことが多いが、届けば使う。"""
        for i, name in enumerate(self.names):
            if i >= len(obs_list) or obs_list[i] is None:
                continue
            tick = int(getattr(states.get(name), "tick", 0) or 0) or self._last_tick
            v = _raw(obs_list[i], "reported_id")
            first = name not in self._reported_prev
            prev = self._reported_prev.get(name)
            self._reported_prev[name] = v
            if not first and v is not None and v != prev:
                try:
                    vid = int(v)
                except (TypeError, ValueError):
                    vid = 0
                if vid > 0:
                    self._on_report(tick, name, self._id_to_name.get(vid), "reported_id")
            for e in _raw(obs_list[i], "event") or []:
                ev = _plain(e)
                msg = ev.get("message", "") if isinstance(ev, dict) else str(ev)
                if not msg or "reported" not in msg or _PLAYER_CHAT.search(msg):
                    continue
                m = _REPORT_TEXT.search(msg)
                if m and m.group(1) in self.recorders:
                    victim = m.group(2) if m.group(2) in self.recorders else None
                    self._on_report(tick, m.group(1), victim, "server_text")

    def _on_report(self, tick: int, reporter: str, victim: Optional[str], source: str) -> None:
        last = self._last_report
        if last and last["reporter"] == reporter and tick - last["tick"] <= self.config.report_hint_ticks:
            if victim and not last.get("victim"):
                last["victim"] = victim
            return
        self._last_report = {"tick": tick, "reporter": reporter, "victim": victim, "source": source}
        self.history.write_system(tick, "report", f"{reporter} が{f' {victim} の' if victim else ''}死体を通報した",
                                  dict(self._last_report))
        for rec in self.recorders.values():
            rec.note_report(tick, reporter, victim)

    def _scan_vote_text(self, obs_list: Sequence[Any]) -> None:
        """観測のイベントの文から、サーバーの正式な投票の結果を探す（文の途中にあっても拾う）。"""
        for i in range(len(self.names)):
            if i >= len(obs_list) or obs_list[i] is None:
                continue
            for e in _raw(obs_list[i], "event") or []:
                ev = _plain(e)
                msg = ev.get("message", "") if isinstance(ev, dict) else str(ev)
                if not msg or _PLAYER_CHAT.search(msg):
                    continue  # プレイヤーの発言（<名前> …）は、結果を言っていても数えない
                m = _VOTE_REVEAL.search(msg)
                if m and m.group(1) in self.recorders:
                    self._on_vote({"ejected": m.group(1), "ejected_role": m.group(2).lower(),
                                   "skipped": False, "source": "server_text"}, authoritative=True)
                    return
                if _VOTE_SKIP.search(msg):
                    self._on_vote({"ejected": None, "skipped": True, "source": "server_text"}, authoritative=True)
                    return

    def _decided_kill(self, imp: str, victim: str, tick: int, since: Optional[int] = None) -> Optional[dict]:
        """imp が、since（省略すると tick - kill_exec_window_ticks）から tick までの間に、
        victim（か "nearest"）へのキルの実行を決めていたか。"""
        lo = tick - self.config.kill_exec_window_ticks if since is None else min(since, tick - self.config.kill_exec_window_ticks)
        with self._lock:
            decs = list(self._kill_decisions.get(imp, []))
        for d in reversed(decs):
            t = d.get("tick")
            if not isinstance(t, (int, float)) or not (lo <= t <= tick):
                continue
            if d.get("target") in (victim, "nearest", None, ""):
                return d
        return None

    def _update_cooldowns(self, obs_list: Sequence[Any], states: Dict[str, Any]) -> None:
        """インポスターの atk_ready の 1→0 と、atk_ready_up のイベントを集める。"""
        for name, st in states.items():
            if self.history.roles.get(name) != "imposter":
                continue
            atk = getattr(st, "attack_ready", None)
            if atk is None:
                continue
            atk = bool(atk)
            if self._atk_prev.get(name) is True and atk is False:
                self._drops[name].append(int(getattr(st, "tick", 0) or 0))
            self._atk_prev[name] = atk
        for i, name in enumerate(self.names):
            if i >= len(obs_list) or obs_list[i] is None:
                continue
            for e in _raw(obs_list[i], "event") or []:
                ev = _plain(e)
                if isinstance(ev, dict) and ev.get("type") == "atk_ready_up" and ev.get("entity_name") in self._ups:
                    t = ev.get("tick")
                    if not isinstance(t, (int, float)):
                        t = getattr(states.get(name), "tick", 0) or 0
                    self._ups[ev["entity_name"]].add(int(t))

    def _resolve_pending(self) -> None:
        """犯人の決まらなかったキルを、キルの待ち時間から確定する。

        候補のうち1人だけが、キルのあと cooldown_ticks 以内に atk_ready が 1→0 になった
        （ほかのキルで説明できるものは除く）、または、キルのちょうど cooldown_ticks 後に atk_ready_up が出たら、
        その人がとどめを刺した。本人も自分の得点板（atk_ready）を見て気づける情報なので、本人の記録に書き足す。
        cooldown_ticks を過ぎても決まらなければ、あきらめる（truth にだけ残る）。
        """
        cfg = self.config
        now = self._last_tick
        for p in list(self._pending):
            end = p["tick"] + cfg.cooldown_ticks + cfg.cooldown_tol_ticks
            hits = []
            for c in p["cands"]:
                if any(abs(t - (p["tick"] + cfg.cooldown_ticks)) <= cfg.cooldown_tol_ticks for t in self._ups[c]):
                    hits.append((c, "cooldown_up"))
                elif any(p["tick"] - 40 <= t <= end and not self._explained(c, t) for t in self._drops[c]):
                    hits.append((c, "cooldown_drop"))
            if len(hits) == 1:
                self._pending.remove(p)
                self._confirm(p, hits[0][0], hits[0][1])
            elif len(hits) >= 2 or now > end:
                self._pending.remove(p)
                self.history.write_system(now, "kill_cooldown_unresolved",
                                          f"{p['victim']} のキルの犯人は、キルの待ち時間からも決められなかった",
                                          {"victim": p["victim"], "kill_tick": p["tick"],
                                           "hits": [h[0] for h in hits]})

    def _explained(self, imp: str, t: int) -> bool:
        """imp の atk_ready の 1→0（tick t）が、すでに犯人と決まったほかのキルで説明できるか。"""
        cfg = self.config
        return any(k - 40 <= t <= k + cfg.cooldown_ticks + cfg.cooldown_tol_ticks for k in self._kills[imp])

    def _confirm(self, p: dict, killer: str, evidence: str) -> None:
        now = max(self._last_tick, p["tick"])
        victim, k = p["victim"], p["tick"]
        self._kills[killer].append(k)
        for b in self._bodies:
            if b["victim"] == victim and b["killers"] is None:
                b["killers"] = [killer]
        how = "キルの待ち時間が始まっていた" if evidence == "cooldown_drop" else "キルの待ち時間が明けた（ちょうどキルの待ち時間の分だけ前にキルしていた）"
        if p["wrote_shared"]:
            self.recorders[killer].record_note(
                now, "kill_confirmed", f"自分の{how}。tick {k} の {victim} へのとどめは自分だった",
                victim=victim, kill_tick=k, evidence=evidence)
            for o in p["cands"]:
                if o != killer:
                    self.recorders[o].record_note(
                        now, "kill_confirmed_other",
                        f"自分のキルの待ち時間は始まっていない。tick {k} の {victim} へのとどめは {killer} だった",
                        victim=victim, kill_tick=k, killer=killer, evidence=evidence)
        else:
            self.recorders[killer].record_note(
                now, "kill_late", f"自分の{how}。tick {k} に {p['place']} で {victim} をキルしていた",
                victim=victim, kill_tick=k, place=p["place"], evidence=evidence)
        self.history.write_system(now, "kill_resolved", f"{victim} のキルの犯人は {killer}（キルの待ち時間から）",
                                  {"victim": victim, "killer": killer, "kill_tick": k, "evidence": evidence})

    def _resolve_kills(self, states: Dict[str, Any], plans: Dict[str, Optional[dict]]) -> None:
        """誰かがゴーストになったら、キルか追放かを見分け、キルなら犯人のインポスターを決める。

        キルか追放か:
          - 投票で追放された（される）人は、いつゴーストになってもキルではない
            （追放された人のゴーストの知らせが、試合の終わりまで来ないこともある）
          - 会議の間にゴーストになったときは、投票の結果が届いた後、または会議が始まって
            meeting_kill_window_ticks より後なら追放。会議の始まりの直後なら、会議の前のキル
            （ゴーストの知らせは遅れて届き、会議の始まりにずれ込むことがある）
          - 探索中にゴーストになったらキル

        犯人の決め手（強い順。被害者が最後に生きて探索していた時点の観測で判定する）:
          0. kill モジュールがキルの実行を決めていた（killable=True）
             （2人とも決めていたら、被害者を名指ししていた方。それでも決まらなければ距離の差）
          1. kill モジュールかプランナーが被害者を狙っていて、被害者から kill_target_reach 以内にいた
             （2人とも狙っていたら、kill_margin 以上の差で近い方）
          2. 狙いが分からないとき、被害者から kill_radius 以内にいたインポスターがはっきり1人
             （2人いたら、kill_margin 以上の差で近い方）
          探索中のキルは、ゴーストになる1つ前の観測を見る（試合の終わりのテレポートの前）。
          会議の前のキルは、被害者が最後に探索していた時点から late_kill_window_ticks さかのぼって、
          一番近づいたときの距離と、その間の狙い・実行の決定を見る。
        決まらないとき:
          - 2人以上がキルの実行を決めていた（または狙っていた）なら、その全員の記録に
            「襲った。どちらのとどめか分からない」と書く（全員が実際に襲っているので事実）
          - それ以外は誰の history.log にも書かず、truth.jsonl に「犯人不明」と残す
          どちらも、あとでキルの待ち時間（_resolve_pending）から確定できれば書き足す。
        """
        cfg = self.config
        now = self._last_tick
        # 会議の始まりと終わり
        phases = [int(getattr(st, "phase", 0) or 0) for st in states.values()]
        if any(p == 1 for p in phases) and self._meeting_start is None:
            self._meeting_start, self._meeting_voted = now, False
            self._meeting_count += 1
            self._bodies = []                # 会議が始まると、死体は片付けられる
        elif phases and all(p == 0 for p in phases) and self._meeting_start is not None:
            self._meeting_start = None

        for name, st in states.items():
            prev = self._prev.get(name)
            ghost = bool(getattr(st, "is_ghost", False))
            phase = int(getattr(st, "phase", 0) or 0)
            pos = getattr(st, "own_position", None)
            self._prev[name] = {"ghost": ghost, "phase": phase,
                                "pos": pos if (pos is not None and not ghost) else (prev or {}).get("pos")}
            if not (ghost and prev and not prev["ghost"]) or name in self._dead_names:
                continue
            self._dead_names.add(name)
            if name in self._ejected_names:
                continue  # 投票で追放された
            in_meeting = phase == 1 or prev["phase"] == 1
            if in_meeting and (self._meeting_voted or (self._meeting_start is not None
                                                       and now - self._meeting_start > cfg.meeting_kill_window_ticks)):
                continue  # 会議の終わりのほう＝投票で追放された（結果があとから届くこともある）
            self._judge_kill(name, late=in_meeting)

    def _alive_snaps(self, name: str) -> list:
        return [s for s in self._snaps[name] if s["phase"] == 0 and not s["ghost"] and s["pos"] is not None]

    def _judge_kill(self, victim: str, late: bool) -> None:
        cfg = self.config
        now = self._last_tick
        alive = self._alive_snaps(victim)
        if not alive:
            self.history.write_system(now, "kill_unresolved", f"{victim} がキルされた（犯人を決められなかった）",
                                      {"victim": victim, "evidence": "unresolved", "kill_tick": now})
            return
        ref = alive[-1]                  # 被害者が最後に生きて探索していた観測
        vpos, t_ref = ref["pos"], ref["tick"]
        t_lo = t_ref - cfg.late_kill_window_ticks if late else t_ref
        cands = []
        for imp in self.names:
            if imp == victim or self.history.roles.get(imp) != "imposter" or imp in self._dead_names:
                continue
            snaps = [s for s in self._alive_snaps(imp) if t_lo <= s["tick"] <= t_ref]
            if not snaps:  # その時間の観測がなければ、それより前の一番新しい観測
                older = [s for s in self._alive_snaps(imp) if s["tick"] <= t_ref]
                snaps = older[-1:]
            if not snaps:
                continue
            close = min(snaps, key=lambda s: distance(s["pos"], vpos))
            d = distance(close["pos"], vpos)
            aimed = None
            for s in snaps:
                if s.get("kill_target") == victim:
                    aimed = "kill_target"
                elif aimed is None and s.get("plan_mode") == "kill" and s.get("plan_target") == victim:
                    aimed = "plan_target"
            dec = self._decided_kill(imp, victim, now, since=t_lo - cfg.kill_exec_window_ticks)
            # キルの時刻：探索中のキルはゴーストになった時刻。会議の前のキルは、実行を決めた時刻か一番近づいた時刻
            if not late:
                t_kill = now
            elif dec and isinstance(dec.get("tick"), (int, float)):
                t_kill = int(dec["tick"])
            else:
                t_kill = close["tick"]
            cands.append((imp, d, aimed, dec, t_kill))

        killer, evidence, dist, t_kill = None, "unresolved", None, (t_ref if late else now)
        decided = sorted((c for c in cands if c[3] and c[1] <= cfg.kill_target_reach), key=lambda c: c[1])
        named = [c for c in decided if c[3].get("target") == victim]
        aimed = sorted((c for c in cands if c[2] and c[1] <= cfg.kill_target_reach), key=lambda c: c[1])
        pick = None
        if len(decided) == 1:
            pick, evidence = decided[0], "kill_decision"
        elif len(named) == 1:
            pick, evidence = named[0], "kill_decision"
        elif len(decided) >= 2:
            if decided[1][1] - decided[0][1] >= cfg.kill_margin:
                pick, evidence = decided[0], "kill_decision"
        elif aimed:
            # 2人とも被害者を狙っていたら、はっきり近い方だけを犯人にする（差が小さければ決めない）。
            # 公式の kill モジュールは一番近いクルーを狙うので、2人が同じ人を狙うことはよくある。
            if len(aimed) == 1 or aimed[1][1] - aimed[0][1] >= cfg.kill_margin:
                pick, evidence = aimed[0], aimed[0][2]
        else:
            near = sorted((c for c in cands if c[1] <= cfg.kill_radius), key=lambda c: c[1])
            if len(near) == 1 or (len(near) >= 2 and near[1][1] - near[0][1] >= cfg.kill_margin):
                pick, evidence = near[0], "nearest"
        if pick:
            killer, dist, t_kill = pick[0], pick[1], pick[4]
        place = room_of(vpos)
        info = {"victim": victim, "victim_pos": [round(v, 1) for v in vpos], "late": late, "kill_tick": t_kill,
                "candidates": [{"name": n, "dist": round(d, 1), "aimed": a,
                                "decided": (dec or {}).get("policy") if dec else None}
                               for n, d, a, dec, _ in cands]}
        if not late:
            self._bodies.append({"victim": victim, "pos": tuple(vpos), "killers": [killer] if killer else None})
        if killer and not late:
            noticed = self._kill_sight([killer], victim, vpos, now)
        elif killer:
            noticed = {}
        if killer:
            self.recorders[killer].record_kill(now, victim, vpos, evidence, round(dist, 1),
                                               candidates=info["candidates"],
                                               kill_tick=t_kill if late else None, place=place if late else None,
                                               maybe_seen_by=noticed.get(killer))
            self._kills[killer].append(t_kill)
            return
        strong = decided if len(decided) >= 2 else (aimed if len(aimed) >= 2 else [])
        names = [c[0] for c in strong]
        if names and not late:
            self._bodies[-1]["killers"] = list(names)      # 2 人とも実際に襲った
        if names:
            noticed = {} if late else self._kill_sight(names, victim, vpos, now)
            for c in strong:
                self.recorders[c[0]].record_kill(now, victim, vpos, "shared", round(c[1], 1),
                                                 candidates=info["candidates"],
                                                 shared_with=[n for n in names if n != c[0]],
                                                 kill_tick=c[4] if late else None, place=place if late else None,
                                                 maybe_seen_by=noticed.get(c[0]))
        else:
            names = [c[0] for c in cands if c[1] <= cfg.kill_target_reach]
        self.history.write_system(now, "kill_unresolved", f"{victim} がキルされた（犯人を決められなかった）",
                                  dict(info, evidence="shared" if strong else "unresolved", place=place,
                                       attackers=[c[0] for c in strong]))
        if names:
            self._pending.append({"victim": victim, "tick": t_kill, "cands": names, "place": place,
                                  "wrote_shared": bool(strong)})

    def body_owner(self, name: str, pos: Any) -> Optional[tuple]:
        """pos の死体が name のキルしたものか。(True, 被害者) / (False, None) / 分からなければ None。

        死体は被害者の最後の位置から 0.5 ブロック以内に出る（12/25 までの試合で確かめた）。
        本人の知っていること（自分がキルしたか）だけを返し、ほかの人のキルの被害者の名前は返さない。"""
        if pos is None:
            return None
        near = [(math.hypot(b["pos"][0] - pos[0], b["pos"][2] - pos[2]), i, b) for i, b in enumerate(self._bodies)]
        near = [x for x in near if x[0] <= self.config.body_radius]
        if not near:
            return None
        b = min(near)[2]
        if b["killers"] is None:
            return None
        return (True, b["victim"]) if name in b["killers"] else (False, None)

    # ── キルの目撃 ─────────────────────────────────────────
    def add_sight_listener(self, fn: Callable[[str, dict], None]) -> None:
        """クルーがキルを目の前で見たときに fn(名前, {tick, killers, victim, pos, dist}) を呼ぶ（step() の中から呼ばれる）"""
        self._sight_listeners.append(fn)

    def _alive_crew(self, *but: str) -> List[str]:
        return [n for n in self.names if self.history.roles.get(n) == "crewmate" and n not in self._dead_names
                and n not in self._ejected_names and n not in but]

    def _kill_sight(self, killers: List[str], victim: str, vpos, now: int) -> Dict[str, List[dict]]:
        """誰がキルを見たか、犯人から誰が見えていたかを決める。戻り値は 犯人 → 見られたかもしれない相手。

        目撃：キルの直前の観測で、犯人（共同なら全員）と被害者の両方が見えていた、生きているクルー。
        正解（truth.jsonl の kill_sight）には、設定によらず両方を残す。本人の記録と知らせは cfg.kill_witness のときだけ。"""
        cfg = self.config
        seen_by = []
        for n in self._alive_crew(victim):
            snaps = self._alive_snaps(n)
            snaps = [s for s in snaps if now - s["tick"] <= cfg.sight_before_ticks] or \
                    [s for s in snaps[-1:] if now - s["tick"] <= cfg.sight_gap_ticks]
            for s in reversed(snaps):
                if victim in s["sees"] and all(k in s["sees"] for k in killers):
                    d = max(distance(s["pos"], s["sees"][x]) for x in [victim, *killers])
                    if d <= cfg.sight_range:
                        seen_by.append({"name": n, "dist": round(distance(s["pos"], s["sees"][victim]), 1)})
                        break
        noticed: Dict[str, List[dict]] = {}
        for k in killers:
            last: Dict[str, dict] = {}
            for s in self._alive_snaps(k):
                if now - s["tick"] > cfg.noticed_ticks:
                    continue
                for n in self._alive_crew(victim):
                    if n in s["sees"] and (d := distance(s["pos"], s["sees"][n])) <= cfg.sight_range:
                        ago = now - s["tick"]
                        last[n] = {"name": n, "ago": 0 if ago <= cfg.sight_before_ticks else ago, "dist": round(d, 1)}
            noticed[k] = sorted(last.values(), key=lambda x: (x["ago"], x["dist"]))
            self._near_watch.append({"killer": k, "victim": victim, "tick": now, "known": set(last)})
        if seen_by or any(noticed.values()):
            self.history.write_system(
                now, "kill_sight", f"{' と '.join(killers)} が {victim} をキルしたのを見たクルー："
                + ("、".join(x["name"] for x in seen_by) or "なし") + "。犯人から見えていたクルー："
                + ("、".join(sorted({x["name"] for v in noticed.values() for x in v})) or "なし"),
                {"victim": victim, "killers": killers, "kill_tick": now, "seen_by": seen_by, "killer_noticed": noticed})
        if not cfg.kill_witness:
            return {}
        for x in seen_by:
            self.recorders[x["name"]].record_witness(now, killers, victim, vpos, x["dist"])
            for fn in self._sight_listeners:
                try:
                    fn(x["name"], {"tick": now, "killers": list(killers), "victim": victim, "pos": tuple(vpos), "dist": x["dist"]})
                except Exception:
                    self._warn("sight")
        return noticed

    def _watch_after_kill(self, states: Dict[str, Any]) -> None:
        """キルのすぐ後（noticed_ticks）に、犯人から新しく見えたクルーを、犯人の記録に足す"""
        keep = []
        for w in self._near_watch:
            st = states.get(w["killer"])
            t = int(getattr(st, "tick", 0) or 0) if st is not None else self._last_tick
            if t - w["tick"] > self.config.noticed_ticks or w["killer"] in self._dead_names \
                    or int(getattr(st, "phase", 0) or 0) == 1:
                continue
            keep.append(w)
            pos = getattr(st, "own_position", None)
            if st is None or pos is None or t <= w["tick"]:
                continue
            crew = self._alive_crew(w["victim"])
            for p in getattr(st, "visible_players", None) or []:
                n, pp = getattr(p, "name", None), getattr(p, "position", None)
                if n in w["known"] or n not in crew or pp is None or not getattr(p, "in_sight", True):
                    continue
                d = distance(pos, tuple(pp))
                if d > self.config.sight_range:
                    continue
                w["known"].add(n)
                self.history.write_system(t, "kill_sight_after", f"{w['killer']} が {w['victim']} をキルした後、{n} が見えた",
                                          {"killer": w["killer"], "victim": w["victim"], "crew": n, "after": t - w["tick"],
                                           "dist": round(d, 1)})
                if self.config.kill_witness:
                    self.recorders[w["killer"]].record_kill_near(t, w["victim"], n, t - w["tick"], round(d, 1))
        self._near_watch = keep

    def _record_server(self) -> None:
        """Minecraft サーバーの出力のうち、まだ書いていない行を server_log.jsonl に足す。"""
        # 公式の MineLand は server_manager を直接持つ（タスクの gym.Wrapper 経由で mland.server_manager として届く）。
        # mland.sim.server_manager という書き方は公式スクリプトにもあるが、MineLand に sim はないので届かない。
        sm = _attr(self._env, "server_manager") or _attr(_attr(self._env, "sim"), "server_manager")
        outputs = getattr(sm, "outputs", None)
        if not isinstance(outputs, list):
            return
        if len(outputs) < self._server_seen:  # 誰かが get(clear=True) で消した
            self._server_seen = 0
        new = outputs[self._server_seen:]
        self._server_seen += len(new)
        if new:
            self.history.write_server(self._last_tick, new)

    def _kill_target_of(self, i: int) -> Optional[str]:
        if not self.agents or i >= len(self.agents):
            return None
        return getattr(getattr(self.agents[i], "kill_module", None), "_current_target", None) or None

    def _mode_of(self, i: int) -> Optional[str]:
        if not self.agents or i >= len(self.agents):
            return None
        return getattr(self.agents[i], "_last_mode", None) or None

    def _plan_of(self, i: int, name: str) -> Optional[dict]:
        """プランナーの新しい判断を plans.jsonl に書き出し、最新の判断を返す。"""
        if not self.agents or i >= len(self.agents):
            return None
        hist = getattr(getattr(self.agents[i], "planner", None), "_history", None)
        if not isinstance(hist, list) or not hist:
            return None
        for entry in hist[self._plan_seen[name]:]:
            if isinstance(entry, dict):
                self.history.write_plan(name, entry)
        self._plan_seen[name] = len(hist)
        return hist[-1] if isinstance(hist[-1], dict) else None

    def _warn(self, name: str = "") -> None:
        self._errors += 1
        if self._errors <= 5:
            print(f"[recorder] 記録に失敗した {name}:\n{traceback.format_exc()}", file=sys.stderr)
        elif self._errors == 6:
            print("[recorder] 記録の失敗が続いているので、以降の警告は出さない", file=sys.stderr)

    def close(self, *args: Any, **kwargs: Any):
        for r in self.recorders.values():
            try:
                r.close()
            except Exception:
                self._warn(r.name)
        try:
            self.history.finalize(cooldown_ticks=self.config.cooldown_ticks,
                                  cooldown_tol_ticks=self.config.cooldown_tol_ticks)
        except Exception:
            self._warn()
        close = getattr(self._env, "close", None)
        return close(*args, **kwargs) if close else None

    def __getattr__(self, item: str) -> Any:
        return getattr(self._env, item)


def _actions_of(args: tuple, kwargs: dict) -> Optional[Sequence[Any]]:
    a = kwargs.get("action", kwargs.get("actions", args[0] if args else None))
    return a if isinstance(a, (list, tuple)) else None


def _running_of(code_info: Optional[Sequence[Any]], i: int) -> Optional[bool]:
    """MineLand の code_info から、i 番目の人のコードがまだ動いているか"""
    if not code_info or i >= len(code_info) or code_info[i] is None:
        return None
    ci = code_info[i]
    v = ci.get("is_running") if isinstance(ci, dict) else getattr(ci, "is_running", None)
    return None if v is None else bool(v)


def _action_type_of(actions: Optional[Sequence[Any]], i: int) -> Optional[str]:
    """i 番目の人に渡した行動の種類（"new"：新しいコード、"resume"：前のコードの続きか何もしない）。
    mineland.Action の種類は RESUME = 0、NEW = 1"""
    if not actions or i >= len(actions) or actions[i] is None:
        return None
    a = actions[i]
    t = getattr(a, "type", None)
    if t is None:
        return None
    return "new" if int(t) == 1 and str(getattr(a, "code", "") or "").strip() else "resume"
