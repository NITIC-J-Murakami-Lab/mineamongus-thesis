"""観測 → 行動履歴の行（P1）。LLM は使わない。

ActionRecorder.observe(state, mode) を、エージェントごとに観測のたびに呼ぶ。
state は公式の AmongUsEnvAdapter.parse_obs() が返す AmongUsGameState
（または同じ名前の属性を持つもの）。使う属性:

    tick, phase(0=探索, 1=会議), is_ghost, own_position, doing_mission,
    visible_players[*].name / .position / .in_sight,
    visible_corpses[*].position,
    events[*].type / .message / .data,
    mission_status {"mission1": 0/1, ...}

mode はプランナーが選んだモード（公式の AriaAgent._last_mode。"KILL"、"MISSION" など）。
plan はプランナーの最新の判断（公式の planner._history の最後の要素。"mode"、"target" など）。
LLM を使わないエージェントでは、どちらも None でよい。

書く行（本人の history.log。「tick [場所] 種類：内容」の1行）:
    自分の行動 : スタート、部屋の移動、タスクの開始・完了・中断（インポスターは「ふり」）、
                キル、通報、死亡、会議の開始・終了、投票の結果
    目撃       : 人が見えた・見えなくなった（どこからどこへ行ったか）、
                死体を見つけた、人が死体になるのを見た

スタート:
    最初の観測では書かず、待機場所からのテレポートを待つ（最大 start_wait_ticks）。
    テレポートが来たら「ゲームが始まった。<部屋> にいた」と書く。
    来ないまま待ち時間が切れるか、試合が動き出したら（歩いて部屋が変わる、タスク、死体、会議）、
    最初の観測の時点で「<部屋> でスタートした」と書き、そこから先はふつうに記録する。
    試合中のテレポート（1秒あたり teleport_speed ブロックより速い移動）は「移された（テレポート）」と書く。

記録が多くなりすぎないように:
    - 部屋に入ったら、その観測ですぐ確定する（同じ観測で起きた出来事に正しい部屋名を付けるため）
    - Hallway に出たときだけ、room_settle_obs 回続けて観測されてから確定する
      （ドアの境目での「部屋→Hallway→部屋」のちらつきを捨てる）
    - 部屋に入った行は entry_settle_ticks だけ待って、その間に部屋の中に見えた人をまとめて書く
      （待っている間に別の出来事が起きたら、その前に書き出す。そのときは「誰もいなかった」とは言い切らない）
    - 人が見えなくなったと判断するのは lost_after_ticks 見えない状態が続いてから
    - 自分が部屋を移ったせいで見えなくなっただけの人は書かない（相手が動いた・とどまっていた場合は書く）
    - 隣の部屋に入ってすぐ戻った（entry_settle_ticks 以内）、または戸口から Hallway に出て
      short_trip_ticks 以内に同じ部屋へ戻ったときは、出入りを書かない
    - 他人が Hallway にいるときは「<自分のいる部屋> の外の Hallway」と書く
    - 会議の間（phase=1）は目撃を記録しない（全員 Cafeteria に集められるため）
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .rooms import HALLWAY, distance, room_of
from .store import SEEN_END, RunHistory, nearest

Pos = Tuple[float, float, float]


@dataclass
class RecorderConfig:
    room_settle_obs: int = 2          # Hallway に出たと確定するまでに、Hallway が続けて観測される回数
    entry_settle_ticks: int = 20      # 部屋に入った行を書くまで待つ時間（中にいる人をまとめるため）
    lost_after_ticks: int = 20        # この時間見えなければ「見えなくなった」とする
    stay_radius: float = 2.0          # この距離しか動いていなければ「とどまっていた」
    stay_ticks: int = 200             # とどまっていたと言うのに必要な時間（10秒）
    corpse_notice_radius: float = 10.0  # 死体に気づく距離（公式の CORPSE_SEARCH_RADIUS と同じ）
    kill_radius: float = 4.0          # 狙いが分からないとき、被害者からこの距離以内にいたインポスターが1人だけなら犯人とする
    kill_target_reach: float = 10.0   # 被害者を狙っていたインポスターが、被害者からこの距離以内にいたら犯人とする
    kill_margin: float = 1.0          # 候補が2人のとき、近い方がこれ以上近くなければ犯人を決めない
    kill_exec_window_ticks: int = 600 # 死ぬ前のこの時間内に kill モジュールがキルの実行を決めていたら、それを決め手にする（JS の制限時間 30 秒）
    cooldown_ticks: int = 3600        # キルの待ち時間。キルから この時間以内に atk_ready が 1→0 になった人が犯人
    cooldown_tol_ticks: int = 200     # 待ち時間が明ける（atk_ready_up）tick の許容のずれ
    vote_wait_ticks: int = 200        # スクリプトが数えた仮の投票の結果は、サーバーの正式な結果をこの時間待ってから使う
    meeting_kill_window_ticks: int = 600   # 会議が始まってこの時間内にゴーストになった人は、追放ではなく会議の前にキルされた
                                           # （ゴーストの知らせは遅れて、会議の始まりにずれ込むことがある）
    late_kill_window_ticks: int = 1500     # 会議の前のキルの犯人を探すとき、被害者が最後に探索していた時点からさかのぼる時間
    kill_window_ticks: int = 60       # 自分のキルの直後、この時間内に近くに見えた死体は自分のキルのものとみなす
    kill_witness: bool = False        # キルの目撃を history.log に書く（クルー：誰が誰を殺すのを見たか、犯人：見られたかもしれない）
    body_radius: float = 2.0          # 被害者の最後の位置からこの距離の死体を、その人の死体とみなす（実測のずれは 0.5 以内）
    sight_range: float = 24.0         # 目撃とみなす距離（キルの直前の目撃者の確認 human_view の witness_range と同じ）
    sight_before_ticks: int = 10      # キルの直前のこの時間に、犯人と被害者の両方が見えていたら目撃（観測の間が空いたら最後の観測で見る）
    sight_gap_ticks: int = 40         # 最後の観測がこれより古ければ、見ていたとはいえない
    noticed_ticks: int = 100          # 犯人に「見られたかもしれない」と書く、キルの前後の時間（5 秒）
    victim_window_ticks: int = 60     # 死体のそばで、この時間内まで見えていた人を被害者と推定する
    corpse_confirm_obs: int = 2       # 同じ場所にこの回数続けて見えたものだけを死体とみなす（動くものを除く）
    report_hint_ticks: int = 1500     # 通報の知らせ（reported_id）から、これ以内に始まった会議をその通報によるものとみなす
    meeting_event_grace_obs: int = 3  # phase=1 なのに会議開始のイベントが来ないとき、何回待ってから書くか
    start_wait_ticks: int = 600       # 最初の観測からこの時間は、待機場所からのテレポートを待ってからスタートの行を書く
    teleport_speed: float = 15.0      # 1秒あたりこのブロック数より速く動いたらテレポートとみなす（歩きは約4.3）
    teleport_min_dist: float = 8.0    # テレポートとみなす最小の距離
    lobby_jump_dist: float = 16.0     # 試合の始まる前は、続けて観測した2点がこれだけ離れていれば時間に関係なくテレポートとみなす
    short_trip_ticks: int = 60        # 部屋を出てこの時間内に同じ部屋へ戻ったら、出入りを書かない


@dataclass
class _Sighting:
    first_tick: int
    first_pos: Pos
    first_room: str
    last_tick: int
    last_pos: Pos
    last_room: str
    first_label: str = ""
    last_label: str = ""


@dataclass
class _Pending:
    tick: int
    text: str
    room: str
    deadline: int
    kind: str = "move"
    names: List[str] = field(default_factory=list)
    queue: List[tuple] = field(default_factory=list)  # 待っている間に出た軽い行（見た・見えなくなった）
    prev_room: Optional[str] = None       # 入る前の部屋（すぐ戻ったときに取り消すため）
    prev_hall_from: Optional[str] = None


_MISSION_RE = re.compile(r"mission\s*(\d{1,2})", re.I)


def _get(o: Any, key: str, default: Any = None) -> Any:
    if isinstance(o, dict):
        return o.get(key, default)
    return getattr(o, key, default)


def _pos(p: Any) -> Optional[Pos]:
    if p is None:
        return None
    if isinstance(p, dict):
        return (float(p.get("x", 0)), float(p.get("y", 0)), float(p.get("z", 0)))
    return (float(p[0]), float(p[1]), float(p[2]))


def _names(names: List[str]) -> str:
    return " と ".join(names)


class ActionRecorder:
    def __init__(self, name: str, role: str, store: RunHistory, config: Optional[RecorderConfig] = None):
        self.name = name
        self.role = role
        self.store = store
        self.cfg = config or RecorderConfig()

        self._started = False
        self._phase = 0
        self._ghost = False
        self._room: Optional[str] = None          # 確定した今の部屋
        self._hall_from: Optional[str] = None     # Hallway に出る前にいた部屋
        self._cand: Optional[str] = None          # 確定前の部屋の候補
        self._cand_tick = 0
        self._cand_count = 0
        self._pending: Optional[_Pending] = None
        self._seen: Dict[str, _Sighting] = {}
        self._corpses: List[Pos] = []
        self._mode: Optional[str] = None
        self._doing = False
        self._fake = False
        self._task_place: Optional[str] = None  # タスク（またはふり）を始めた場所
        self._missions: Dict[str, Optional[int]] = {}
        self._recent_flip: Optional[tuple] = None  # (tick, [完了になったタスク]) 直前にタスクが完了になった印
        self._vote_written: Dict[int, tuple] = {}  # 会議の番号 → 書いた投票の結果
        self._ejected_self = False                 # 自分が投票で追放された
        self._meeting_open_tick: Optional[int] = None
        self._ejection_expected = False            # 投票の結果（仮の集計を含む）で、自分が追放されると分かった
        self._dead_known: set = set()
        self._meeting_no = 0
        self._meeting_open = False
        self._report_hint: Optional[tuple] = None   # (tick, 通報者, 被害者)。RecordingEnv が reported_id から知らせる
        self.opener_of: Any = None   # tick → (緊急会議を開いた人, 理由) か None。RecordingEnv が付ける
        self._meeting_reporter: Optional[str] = None  # 今の会議の通報者（分かっていれば）
        self._meeting_wait = 0
        self._last_tick = 0
        self._first_tick: Optional[int] = None
        self._first_obs: Optional[tuple] = None  # (tick, pos, visible) スタートの行を後から書くため
        self._last_pos: Optional[Pos] = None
        self._last_pos_tick = 0
        self._last_move_tick: Optional[int] = None  # 自分の部屋が最後に変わった tick
        self._hall_since = 0
        self._my_kill: Optional[tuple] = None       # (tick, 被害者の位置) 自分の最後のキル
        self.body_owner: Any = None                  # 死体の位置 → 自分のキルか（RecordingEnv.body_owner）
        self._saw_dead: set = set()                  # 目の前で殺されるのを見た人
        self._saw_kill: List[tuple] = []             # (tick, 被害者の位置) 目の前で見たキル（死体を「見つけた」とは書かない）
        self._visible_now: Dict[str, Any] = {}       # 最後の観測で見えていた人（record_kill で使う）
        self._corpse_cands: List[list] = []         # [pos, 最初に見えた tick, 続けて見えた回数, この観測で見えたか]

    # ── 入口 ────────────────────────────────────────────────
    def observe(self, state: Any, mode: Optional[str] = None, plan: Optional[Dict[str, Any]] = None,
                extra: Optional[Dict[str, Any]] = None) -> None:
        """extra は track.jsonl にそのまま足す値（観測の元の値、kill モジュールの狙いなど。調査用）。"""
        tick = int(_get(state, "tick", 0) or 0)
        phase = int(_get(state, "phase", 0) or 0)
        pos = _pos(_get(state, "own_position"))
        visible = {p_name: p for p in (_get(state, "visible_players") or [])
                   if (p_name := _get(p, "name")) and p_name != self.name and _get(p, "in_sight", True)}
        mode = (mode or "").upper() or None
        self._plan = plan or {}

        self._track(tick, phase, pos, mode, visible, state, extra)
        if mode != self._mode and mode:
            self.store.write_intent(self.name, tick, mode)

        if self._pending and tick >= self._pending.deadline:
            self._flush_pending()

        teleported = self._is_teleport(tick, pos)
        if pos is not None and not self._started:
            if self._first_obs is None:
                self._first_tick = tick
                self._first_obs = (tick, pos, visible)
            if teleported:
                # 待機場所から移された。ここをスタートにする
                self._start(tick, pos, visible, after_teleport=True)
                teleported = False
            elif self._activity(tick, phase, pos, state):
                # テレポートの前に動き出した（待機場所がない）。最初の観測をスタートにして、この観測から記録する
                self._start(*self._first_obs)

        if phase == 0 and self._phase == 1:
            self._meeting_end(tick, pos)
        elif phase == 1 and self._phase == 0:
            self._flush_pending()
            self._end_seen(tick, why="会議")  # 会議の間は目撃を数えない

        self._ghost_check(tick, state, phase)

        if phase == 0 and pos is not None and self._started and not self._ghost and not self._ejected_self:
            # 死んだあと（ゴースト）と追放されたあとは、移動・目撃・死体・タスクを記録しない
            # （追放された人のゴーストの知らせが試合の終わりまで来ないことがある）
            if teleported and self._phase == 0:
                self._teleport(tick, pos)
            self._update_room(tick, pos)
            self._corpse_check(tick, pos, mode, visible, state)
            self._sightings(tick, visible)
            self._mission_check(tick, state, mode)
        self._visible_now = visible

        self._events(tick, phase, state)
        if phase == 1 and not self._meeting_open:
            self._meeting_wait += 1
            if self._meeting_wait >= self.cfg.meeting_event_grace_obs:
                self._open_meeting(tick, None, None)

        self._phase = phase
        self._mode = mode
        self._last_tick = tick
        if pos is not None:
            self._last_pos, self._last_pos_tick = pos, tick

    def close(self) -> None:
        """試合の終わり。ためている行を書き出す。"""
        self._flush_pending()

    # ── 書き出し ─────────────────────────────────────────────
    _LIGHT = ("seen", "lost", SEEN_END)  # 部屋に入った行を早めに書き出させない、軽い行

    def _emit(self, tick: int, kind: str, text: str, **data: Any) -> None:
        if self._pending:
            if kind in self._LIGHT:
                self._pending.queue.append((tick, kind, text, data))  # 入った行のあとに書く
                return
            self._flush_pending(early=tick < self._pending.deadline)
        self.store.write_line(self.name, tick, kind, text, data, place=self._row_place(data))

    def _end_seen(self, tick: int, names: Optional[Iterable[str]] = None, why: str = "") -> None:
        """「見えなくなった」とは書かずに目撃を忘れるとき（自分が部屋を移った・会議・テレポート・被害者）。
        history.log の行にはしないが、目撃の行の終わり（最後に見えた tick）に使うので seen_end として残す"""
        for n in sorted(list(self._seen) if names is None else names):
            s = self._seen.pop(n, None)
            if s is not None:
                self._emit(tick, SEEN_END, f"{n} の目撃の終わり（{why}）", player=n, first_tick=s.first_tick,
                           last_tick=s.last_tick, last_room=s.last_room, why=why)

    def _row_place(self, data: Dict[str, Any]) -> str:
        """表の「場所」の列。出来事の場所（キル・死体・タスク）があればそれ、会議中は「会議」、ほかは自分のいる場所。
        離れた所の死体が見えたときは、死体の場所ではなく自分のいた場所（seen_from）にする（場所の列は自分の居場所）。"""
        if data.get("seen_from"):
            return str(data["seen_from"])
        if data.get("place"):
            return str(data["place"])
        if self._meeting_open:
            return "会議"
        return self._place()

    def _flush_pending(self, early: bool = False) -> None:
        p, self._pending = self._pending, None
        if p is None:
            return
        if p.names:
            text = f"{p.text}。{_names(p.names)} がいた"
        elif p.room != HALLWAY and not early:
            text = f"{p.text}。入ったときには誰も見えなかった"
        else:
            text = p.text  # 入ってすぐ別の出来事が起きた。中に誰がいるかはまだ確かめきれていない
        self.store.write_line(self.name, p.tick, p.kind, text, {"room": p.room, "present": list(p.names)},
                              place=p.room)
        for tick, kind, qtext, data in p.queue:
            self.store.write_line(self.name, tick, kind, qtext, data, place=self._row_place(data))

    def _place(self) -> str:
        if self._room == HALLWAY or self._room is None:
            return f"{self._hall_from} の外の Hallway" if self._hall_from else "Hallway"
        return self._room

    def _track(self, tick, phase, pos, mode, visible, state, extra=None) -> None:
        """観測ごとの記録（system/<名前>/track.jsonl）。キルや死体の判定がおかしいときに、元の値をたどれるように残す。"""
        def r(p):
            return [round(v, 1) for v in p] if p else None

        players = {}
        for p in _get(state, "visible_players") or []:
            n = _get(p, "name")
            if n and n != self.name:
                players[n] = {"pos": r(_pos(_get(p, "position"))), "in_sight": bool(_get(p, "in_sight", True))}
        corpses = []
        for c in _get(state, "visible_corpses") or []:
            cp = _pos(_get(c, "position"))
            d = _get(c, "distance")
            corpses.append({"pos": r(cp), "dist": round(float(d), 1) if d is not None
                            else (round(distance(cp, pos), 1) if cp and pos else None)})
        rec = {
            "tick": tick, "phase": phase,
            "pos": r(pos),
            "room": room_of(pos), "mode": mode,
            "visible": sorted(visible),         # in_sight の人だけ（目撃の判定に使う）
            "players": players,                  # 観測に入っていた全員（壁の向こうの人も）
            "corpses": corpses,
            "attack_ready": _get(state, "attack_ready"),
            "doing_mission": bool(_get(state, "doing_mission", False)),
            "ghost": bool(_get(state, "is_ghost", False)),
            "events": [_get(e, "type") for e in (_get(state, "events") or []) if _get(e, "type") != "chat"],
        }
        if extra:
            rec.update(extra)
        self.store.write_track(self.name, rec)

    # ── スタート・部屋 ─────────────────────────────────────────
    def _start(self, tick: int, pos: Pos, visible: Dict[str, Any], after_teleport: bool = False) -> None:
        self._started = True
        self._room = room_of(pos)
        names = sorted(visible)
        text = f"ゲームが始まった。{self._place()} にいた" if after_teleport else f"{self._place()} でスタートした"
        if names:
            text += f"。{_names(names)} がいた"
        self._emit(tick, "start", text, room=self._room, present=names)
        for n, p in visible.items():
            pp = _pos(_get(p, "position")) or pos
            r = room_of(pp)
            label = self._label_of(r)
            self._seen[n] = _Sighting(tick, pp, r, tick, pp, r, label, label)

    def _activity(self, tick: int, phase: int, pos: Pos, state: Any) -> bool:
        """テレポートを待つのをやめる理由があるか（待ち時間切れ、または試合が動き出した）"""
        return (tick - self._first_tick >= self.cfg.start_wait_ticks
                or phase == 1
                or room_of(pos) != room_of(self._first_obs[1])
                or bool(_get(state, "doing_mission", False))
                or bool(_get(state, "visible_corpses"))
                or bool(_get(state, "is_ghost", False)))

    def _is_teleport(self, tick: int, pos: Optional[Pos]) -> bool:
        if pos is None or self._last_pos is None:
            return False
        d = distance(pos, self._last_pos)
        if not self._started:
            return d >= self.cfg.lobby_jump_dist  # 試合前は観測の間隔が長いことがあるので、距離だけで見る
        dt = max(tick - self._last_pos_tick, 1) / 20.0
        return d >= self.cfg.teleport_min_dist and d / dt > self.cfg.teleport_speed

    def _teleport(self, tick: int, pos: Pos) -> None:
        """テレポートで移された。歩いた移動の行は書かず、見えていた人も数え直す。"""
        if self._pending:
            self._flush_pending(early=True)
        before = self._place()
        self._room = room_of(pos)
        self._hall_from = None
        self._cand, self._cand_count = None, 0
        self._last_move_tick = tick
        self._end_seen(tick, why="テレポート")
        self._emit(tick, "teleport", f"{before} から {self._place()} に移された（テレポート）",
                   room=self._room)

    def _label_of(self, room: str) -> str:
        """他人のいる場所の呼び方。Hallway なら、自分のいる部屋を手がかりにする。"""
        if room != HALLWAY:
            return room
        if self._room and self._room != HALLWAY:
            return f"{self._room} の外の Hallway"
        return self._place()

    def _update_room(self, tick: int, pos: Pos) -> None:
        raw = room_of(pos)
        if raw == self._room:
            self._cand, self._cand_count = None, 0
            return
        if raw == HALLWAY:
            # Hallway に出たときだけ、続けて観測されるのを待つ
            if raw != self._cand:
                self._cand, self._cand_tick, self._cand_count = raw, tick, 1
            else:
                self._cand_count += 1
            if self._cand_count < self.cfg.room_settle_obs:
                return
            at = self._cand_tick
        else:
            at = tick
        prev, new, prev_hall = self._room, raw, self._hall_from
        self._cand, self._cand_count = None, 0
        p = self._pending
        if (p is not None and p.kind == "move" and new != HALLWAY and new == p.prev_room
                and at - p.tick < self.cfg.entry_settle_ticks):
            # 隣の部屋に入ってすぐ戻った（境目でのちらつき）。入った行は書かない
            self._pending = None
            self._room, self._hall_from = new, p.prev_hall_from
            for q in p.queue:
                self.store.write_line(self.name, q[0], q[1], q[2], q[3], place=self._row_place(q[3]))
            return
        if p:
            self._flush_pending(early=at < p.deadline)
        self._room = new
        self._last_move_tick = at
        if new == HALLWAY:
            self._hall_from = prev if prev != HALLWAY else self._hall_from
            self._hall_since = at
            return
        if prev == HALLWAY:
            src = self._hall_from
            if src == new and at - self._hall_since < self.cfg.short_trip_ticks:
                self._hall_from = None  # 戸口から少し出て、すぐ戻っただけ
                return
            if src == new:
                text = f"{new} を出て Hallway を歩き、また {new} に戻った"
            elif src:
                text = f"{src} から Hallway を通って {new} に入った"
            else:
                text = f"Hallway から {new} に入った"
        else:
            text = f"{prev} から {new} に入った"
        self._hall_from = None
        self._pending = _Pending(tick=at, text=text, room=new, deadline=at + self.cfg.entry_settle_ticks,
                                 prev_room=prev, prev_hall_from=prev_hall)

    # ── 目撃 ────────────────────────────────────────────────
    def _sightings(self, tick: int, visible: Dict[str, Any]) -> None:
        new_by_room: Dict[str, List[str]] = {}
        for n, p in visible.items():
            pp = _pos(_get(p, "position"))
            if n in self._saw_dead:      # 目の前で殺された人（しばらく観測に残ることがある）
                continue
            if pp is None:
                continue
            r = room_of(pp)
            label = self._label_of(r)
            s = self._seen.get(n)
            if s is not None:
                s.last_tick, s.last_pos, s.last_room, s.last_label = tick, pp, r, label
                continue
            self._seen[n] = _Sighting(tick, pp, r, tick, pp, r, label, label)
            if self._pending and r == self._pending.room and n not in self._pending.names:
                self._pending.names.append(n)
            else:
                new_by_room.setdefault(label, []).append(n)
        for label, names in sorted(new_by_room.items()):
            names.sort()
            if label == self._room and label != HALLWAY:
                text = f"{label} で {_names(names)} を見た"
            else:
                text = f"{label} にいる {_names(names)} を見た"
            self._emit(tick, "seen", text, players=names, room=label)

        plain: Dict[str, List[str]] = {}  # 「見えなくなった」だけの人は、部屋ごとに1行にまとめる
        for n in sorted(n for n, s in self._seen.items()
                        if n not in visible and tick - s.last_tick >= self.cfg.lost_after_ticks):
            s = self._seen[n]
            if (tick - s.last_tick <= self.cfg.victim_window_ticks
                    and any(distance(k[0], s.last_pos) <= 3.0 for k in self._corpse_cands)):
                continue  # すぐそばに死体らしきものがある。死体が確定するまで待つ（被害者かもしれない）
            moved = distance(s.first_pos, s.last_pos)
            info = dict(player=n, first_room=s.first_room, last_room=s.last_room,
                        first_tick=s.first_tick, last_tick=s.last_tick, moved=round(moved, 1))
            if not (s.last_room != s.first_room
                    or (moved < self.cfg.stay_radius and s.last_tick - s.first_tick >= self.cfg.stay_ticks)) and (
                    self._last_move_tick is not None and self._last_move_tick >= s.last_tick - self.cfg.lost_after_ticks
                    and s.last_room != self._room):
                self._end_seen(tick, [n], why="自分が部屋を移った")  # 見えなくなっただけ。「見失った」とは書かない
                continue
            self._seen.pop(n)
            if s.last_room != s.first_room:
                self._emit(tick, "lost", f"{n} が {s.first_label} から {s.last_label} の方へ移動していった", **info)
            elif moved < self.cfg.stay_radius and s.last_tick - s.first_tick >= self.cfg.stay_ticks:
                self._emit(tick, "lost", f"{n} は {s.last_label} でしばらくその場にとどまっていた", **info)
            else:
                plain.setdefault(s.last_label, []).append((n, s.last_tick))
        for r, items in sorted(plain.items()):
            names = [n for n, _ in items]
            self._emit(tick, "lost", f"{_names(names)} が見えなくなった（最後に見たのは {r}）",
                       players=names, last_room=r, last_ticks={n: t for n, t in items})

    # ── 死体・キル ─────────────────────────────────────────────
    def record_kill(self, tick: int, victim: str, victim_pos: Optional[Pos], evidence: str,
                    dist: Optional[float] = None, candidates: Optional[list] = None,
                    shared_with: Optional[List[str]] = None, kill_tick: Optional[int] = None,
                    place: Optional[str] = None, maybe_seen_by: Optional[List[dict]] = None) -> None:
        """maybe_seen_by：キルの直前に自分から見えていた、生きているクルー [{name, ago（何 tick 前まで）, dist}]。

        自分（インポスター）がキルしたと、RecordingEnv が全員の観測から決めたときに呼ばれる。

        キルの判定は1人の観測だけではできない（attack_ready はキルの直後に変わらず、
        2人のインポスターがそろって被害者のそばにいることもある）。そのため、誰かがゴーストになった瞬間に、
        RecordingEnv がインポスターの狙いと距離から犯人を決め、犯人の記録係にこれを呼ぶ。

        shared_with が渡されたら、ほかのインポスターと一緒に襲って、どちらのとどめか分からないことを書く
        （2人とも実際にキルを実行していたので、どちらの記録にとっても事実）。

        kill_tick と place が渡されたら、会議の前のキル（ゴーストの知らせが会議の始まりにずれ込んだ）。
        今の時点ではなく、キルしたころの時刻と場所で書き、そのときに見えていた人は書かない（分からないため）。
        """
        late = kill_tick is not None
        visible = {} if late else self._visible_now
        others = sorted(n for n in visible if n != victim and n not in (shared_with or []))
        place = place or self._place()
        when = f"tick {kill_tick} ごろ、" if late else ""
        if shared_with:
            kind = "kill_shared"
            text = (f"{when}{place} で {victim} を襲った。{victim} は死んだが、自分と {_names(shared_with)} の"
                    f"どちらがとどめを刺したかは分からない")
        else:
            kind = "kill"
            text = f"{when}{place} で {victim} をキルした"
        if not late:
            before = [x for x in maybe_seen_by or [] if x["name"] not in others]
            text += f"。近くに {_names(others)} がいた" if others else ("" if before else "。周りに誰もいなかった")
            for x in before:
                text += f"。約 {max(1, round(x['ago'] / 20))} 秒前まで {x['name']} が近くに見えていた"
            if maybe_seen_by:
                text += f"。{_names([x['name'] for x in maybe_seen_by])} に見られたかもしれない"
        self._emit(tick, kind, text, victim=victim, place=place, witnesses_seen=others,
                   victim_pos=[round(v, 1) for v in victim_pos] if victim_pos else None,
                   evidence=evidence, dist=dist, candidates=candidates or [], shared_with=shared_with or [],
                   kill_tick=kill_tick if late else tick, **({"maybe_seen_by": maybe_seen_by} if maybe_seen_by else {}))
        self._my_kill = (tick, victim_pos or self._last_pos)
        self._end_seen(tick, [victim], why="キル")

    def record_kill_near(self, tick: int, victim: str, name: str, after: int, dist: float) -> None:
        """キルのすぐ後に、まだ見えていなかったクルーが近くに見えた（犯人の記録）"""
        self._emit(tick, "kill_near", f"{victim} をキルした約 {max(1, round(after / 20))} 秒後、近くに {name} が見えた。"
                                      f"{name} に見られたかもしれない", player=name, victim=victim, after=after, dist=dist)

    def record_witness(self, tick: int, killers: List[str], victim: str, victim_pos: Pos, dist: float) -> None:
        """キルを目の前で見た（RecordingEnv が、この人の観測から決めたときに呼ぶ）"""
        here, place = self._place(), self._label_of(room_of(victim_pos))
        text = f"{place} で、" if place == here else f"{here} から、{place} で、"
        text += (f"{killers[0]} が {victim} をキルするところを見た" if len(killers) == 1 else
                 f"{_names(killers)} が {victim} を襲い、{victim} が死ぬところを見た（どちらがとどめを刺したかは分からない）")
        text += f"（自分から約 {max(1, round(dist))} ブロック先）"
        others = sorted(n for n in self._visible_now if n != victim and n not in killers)
        if others:
            text += f"。近くに {_names(others)} もいた"
        self._emit(tick, "kill_witness", text, players=list(killers), victim=victim, place=place, seen_from=here,
                   nearby=others, pos=[round(v, 1) for v in victim_pos], dist=round(dist, 1))
        self._saw_kill.append((tick, victim_pos))
        self._saw_dead.add(victim)
        self._end_seen(tick, [victim], why="キルの目撃")

    def record_note(self, tick: int, kind: str, text: str, **data: Any) -> None:
        """RecordingEnv が後から分かったこと（キルの待ち時間から分かった犯人など）を、本人の記録に書き足す。"""
        self._emit(tick, kind, text, **data)

    def _corpse_check(self, tick: int, pos: Pos, mode: Optional[str], visible: Dict[str, Any], state: Any) -> None:
        """死体（armor_stand）。同じ場所に corpse_confirm_obs 回続けて見えたものだけを死体とみなす
        （ゴーストなど、動いている armor_stand を死体と取り違えないため）。"""
        seen_now = []
        for c in _get(state, "visible_corpses") or []:
            cp = _pos(_get(c, "position"))
            if cp is None or any(distance(cp, k) < 2.0 for k in self._corpses):
                continue
            d = _get(c, "distance")
            d = float(d) if d is not None else distance(cp, pos)
            if d > self.cfg.corpse_notice_radius:
                continue
            cand = next((k for k in self._corpse_cands if distance(k[0], cp) < 1.5), None)
            if cand is None:
                cand = [cp, tick, 0, False]
                self._corpse_cands.append(cand)
            if cand[3]:
                continue
            cand[2] += 1
            cand[3] = True
            seen_now.append((cand, d))
        # この観測で見えなかった候補は数え直し
        self._corpse_cands = [k for k in self._corpse_cands if k[3]]
        for k in self._corpse_cands:
            k[3] = False

        for cand, d in seen_now:
            if cand[2] < self.cfg.corpse_confirm_obs:
                continue
            cp, first_tick = cand[0], cand[1]
            self._corpse_cands.remove(cand)
            self._corpses.append(cp)
            if self._my_kill and self._my_kill[1] and tick - self._my_kill[0] <= self.cfg.kill_window_ticks + 40 \
                    and distance(cp, self._my_kill[1]) <= self.cfg.kill_radius * 2:
                continue  # 自分がキルした死体。「見つけた」とは書かない
            if any(math.hypot(cp[0] - p[0], cp[2] - p[2]) <= self.cfg.kill_radius for _, p in self._saw_kill):
                continue  # 目の前で見たキルの死体（「キルの目撃」の行に書いてある）
            own = self.body_owner(cp) if self.role == "imposter" and self.body_owner else None
            if own and own[0]:
                # 後から自分のキルの死体のそばに戻った。「見つけた」と書くと、会議で他人の死体のように話してしまう
                place = self._label_of(room_of(cp))
                self._emit(first_tick, "own_body", f"{place} に、自分がキルした {own[1]} の死体がまだあった",
                           victim=own[1], place=place, seen_from=self._place(), pos=[round(v, 1) for v in cp])
                continue
            victim = self._guess_victim(tick, cp, visible)
            others = sorted(n for n in visible if n != victim)
            here = self._place()
            place = self._label_of(room_of(cp))  # 死体のある場所（壁越しや戸口から、隣の部屋の死体が見えることがある）
            if victim:
                text = (f"{place} で、さっきまで見えていた {victim} が死体になっているのを見つけた" if place == here
                        else f"{here} から、{place} で、さっきまで見えていた {victim} が死体になっているのが見えた")
            else:
                text = f"{place} で死体を見つけた" if place == here else f"{here} から、{place} に死体が見えた"
            text += f"。近くに {_names(others)} がいた" if others else "。近くに誰もいなかった"
            if own:
                text += "。自分がキルした死体ではない"
            self._emit(first_tick, "corpse", text, victim=victim, place=place, seen_from=here, nearby=others,
                       pos=[round(v, 1) for v in cp])
            if victim:
                self._end_seen(first_tick, [victim], why="死体")

    def _guess_victim(self, tick: int, cp: Pos, visible: Dict[str, Any], radius: float = 3.0) -> Optional[str]:
        """cp のすぐそばで、少し前まで見えていて今は見えない人。いなければ None（名前は書かない）。"""
        cands = [(n, s.last_pos) for n, s in self._seen.items()
                 if n not in visible and tick - s.last_tick <= self.cfg.victim_window_ticks
                 and distance(s.last_pos, cp) <= radius]
        return nearest(cands, cp)

    # ── タスク ──────────────────────────────────────────────
    def _mission_check(self, tick: int, state: Any, mode: Optional[str]) -> None:
        """タスク。

        mission_status は全員で共有された値のようで（実際の試合で、別々の部屋にいるクルー全員が
        同じ tick に同じタスクを「完了」した）、本人のタスクの完了には使えない。
        本人のものとして信用できるのは doing_mission（作業中か）だけなので、
        「作業中 → 作業していない」に変わったときに、そのときどれかのタスクが完了になっていれば完了、
        なっていなければ中断と書く。タスクの番号は文には書かない（データには残す）。
        """
        status = dict(_get(state, "mission_status") or {})
        flipped = sorted(k for k, v in status.items()
                         if v == 1 and self._missions and self._missions.get(k) != 1)
        self._missions = status
        if flipped:
            self._recent_flip = (tick, flipped)
        doing = bool(_get(state, "doing_mission", False))
        # 終わりの行は、始めた場所で書く（離れてから「やめた」と分かることがあるため）
        place = self._task_place if (self._doing or self._fake) and self._task_place else self._place()

        if self.role == "imposter":
            fake = doing or mode == "MISSION"
            if fake and not self._fake:
                self._task_place = place = self._place()
                self._emit(tick, "fake_mission_start", f"{place} でタスクをするふりを始めた", place=place)
            elif self._fake and not fake:
                self._emit(tick, "fake_mission_end", f"{place} でタスクのふりをやめた", place=place)
            self._fake = fake
            return

        if doing and not self._doing:
            self._task_place = place = self._place()
            self._emit(tick, "mission_start", f"{place} でタスクを始めた", place=place)
        elif self._doing and not doing:
            rf = self._recent_flip
            if rf and tick - rf[0] <= self.cfg.kill_window_ticks:
                self._emit(tick, "mission_done", f"{place} でタスクを完了した", place=place, flipped=rf[1])
                self._recent_flip = None
            else:
                self._emit(tick, "mission_stop", f"{place} でのタスクを中断した", place=place)
        self._doing = doing

    # ── 死亡・会議・投票 ────────────────────────────────────────
    def _ghost_check(self, tick: int, state: Any, phase: int = 0) -> None:
        ghost = bool(_get(state, "is_ghost", False))
        if ghost and not self._ghost and not self._ejected_self:
            if (phase == 1 or self._phase == 1) and self._is_ejection(tick):
                # 会議の終わりのほうでゴーストになった＝投票で追放された（キルではない）
                self._emit(tick, "self_ejected", "会議の投票で追放された（ゴーストになった）")
                self._ejected_self = True
            else:
                # 探索中、または会議の始まりの直後（ゴーストの知らせは遅れて届くことがある）＝キルされた
                late = phase == 1 or self._phase == 1
                self._emit(tick, "self_dead",
                           "会議の前に死亡していた（ゴーストになった）" if late else "自分が死亡した（ゴーストになった）",
                           place=self._place())
        self._ghost = ghost

    def _is_ejection(self, tick: int) -> bool:
        """会議の間にゴーストになったのが、投票で追放されたためか。
        投票の結果がもう届いている、または会議が始まってから meeting_kill_window_ticks より後なら追放。
        会議がまだ始まっていない（開始の知らせより先にゴーストの知らせが来た）なら、会議の前のキル。"""
        if self._ejection_expected:
            return True
        if not self._meeting_open or self._meeting_open_tick is None:
            return False
        if self._meeting_no in self._vote_written:
            return True
        return tick - self._meeting_open_tick > self.cfg.meeting_kill_window_ticks

    def expect_ejection(self) -> None:
        """投票の結果（まだ書いていない仮の集計を含む）で、自分が追放されると分かった。
        このあとのゴーストは、キルではなく追放として扱う"""
        self._ejection_expected = True

    def record_vote_result(self, tick: int, ejected: Optional[str], role: Optional[str], skipped: bool,
                           source: str = "") -> None:
        """会議の投票の結果を書く。同じ会議では1回だけ書き、あとから違う結果が届いたら訂正を書く。

        結果は、サーバーの正式な結果（env_adapter の vote_result）と、公式スクリプトが数えた仮の結果
        （state_builder に直接渡される）の2つの経路で届く。RecordingEnv が両方を集めてここに渡す。
        """
        key = (None, True) if (skipped or not ejected) else (ejected, False)
        meeting = self._meeting_no
        if self._vote_written.get(meeting) == key:
            return
        fix = meeting in self._vote_written
        role_ja = {"crewmate": "クルー", "imposter": "インポスター"}.get((role or "").lower(), "役職不明")
        if key[1]:
            text = f"会議{meeting}の投票の結果、誰も追放されなかった"
        elif ejected == self.name:
            text = f"会議{meeting}の投票の結果、自分が追放された"
        else:
            text = f"会議{meeting}の投票の結果、{ejected} が追放された（{role_ja}だった）"
            self._dead_known.add(ejected)
        if fix:
            text = "（訂正）" + text
        self._vote_written[meeting] = key
        if ejected == self.name and not skipped:
            self._ejected_self = True
        self._emit(tick, "vote_result_fix" if fix else "vote_result", text, ejected=ejected,
                   ejected_role=role, skipped=bool(key[1]), meeting=meeting, source=source)

    def _events(self, tick: int, phase: int, state: Any) -> None:
        for e in _get(state, "events") or []:
            etype, data = _get(e, "type"), _get(e, "data") or {}
            if etype == "meeting_start" and not self._meeting_open:
                self._open_meeting(tick, data.get("trigger"), (data.get("reporter"), data.get("victim")))
            elif etype == "player_died":
                who = data.get("player_name")
                # 追放された人も [DEAD] で知らされることがある。投票の結果を書いた人は「死亡」と書かない
                if who and who != self.name and who not in self._dead_known:
                    self._dead_known.add(who)
                    self._emit(tick, "death_notice", f"{who} の死亡が知らされた", player=who)
            elif etype == "vote_result":
                self.record_vote_result(tick, data.get("ejected"), data.get("ejected_role"),
                                        bool(data.get("skipped")) or not data.get("ejected"),
                                        data.get("source") or "adapter")
            elif etype == "mission_completed" and self.role != "imposter":
                # 全員に届くメッセージかもしれないので、本人が作業中のときだけ「完了が近い」印にする
                key = data.get("mission_key")
                if key and self._doing:
                    self._recent_flip = (tick, [key])

    def note_report(self, tick: int, reporter: str, victim: Optional[str]) -> None:
        """通報があったことを知らせてもらう（サーバーの「X reported Y's body!」は観測に届かないことが多いので、
        RecordingEnv が通報者の得点板 reported_id から読んで知らせる）。

        会議がまだ始まっていなければ、次に始まる会議の通報者として覚える。すでに会議が始まっていて
        通報者が分かっていなければ、ここで書き足す。"""
        if self._meeting_open:
            if self._meeting_reporter is None and tick - self._meeting_open_tick <= self.cfg.report_hint_ticks:
                self._meeting_reporter = reporter
                if reporter == self.name:
                    self._emit(tick, "report", self._report_text(victim), victim=victim, place=self._place())
                else:
                    self._emit(tick, "report_notice", f"会議{self._meeting_no}は {reporter} が"
                               f"{f' {victim} の' if victim else ''}死体を通報して始まった", reporter=reporter, victim=victim)
            return
        self._report_hint = (tick, reporter, victim)

    def _report_text(self, victim: Optional[str]) -> str:
        return f"{self._place()} で{f' {victim} の' if victim else ''}死体を通報した"

    def _open_meeting(self, tick: int, trigger: Optional[str], who: Optional[tuple]) -> None:
        if (not who or not who[0]) and self._report_hint and tick - self._report_hint[0] <= self.cfg.report_hint_ticks:
            who, trigger = (self._report_hint[1], self._report_hint[2]), "report"
        self._report_hint = None
        if trigger == "report" and who and who[0] == self.name:
            self._emit(tick, "report", self._report_text(who[1]), victim=who[1], place=self._place())
        self._meeting_reporter = who[0] if who and who[0] else None
        self._meeting_open = True
        self._meeting_open_tick = tick
        self._meeting_wait = 0
        self._meeting_no += 1
        n = self._meeting_no
        opened = (self.opener_of(tick) if trigger == "emergency" and self.opener_of else None) or (None, "")
        if trigger == "report" and who and who[0] == self.name:
            text = f"会議{n}が始まった（自分が{f' {who[1]} の' if who[1] else ''}死体を通報）"
        elif trigger == "report" and who and who[0]:
            text = f"会議{n}が始まった（{who[0]} が{f' {who[1]} の' if who[1] else ''}死体を通報）"
        elif trigger == "emergency" and opened[0] == self.name:   # 理由は本人の記録にだけ書く
            why = " ".join(str(opened[1] or "").replace("|", "/").split())
            text = f"会議{n}が始まった（自分が緊急会議を開いた{f'。開くと決めたときの考え：{why}' if why else ''}）"
        elif trigger == "emergency" and opened[0]:
            text = f"会議{n}が始まった（{opened[0]} が緊急会議を開いた）"
        elif trigger == "emergency":
            text = f"会議{n}が始まった（緊急会議）"
        else:
            text = f"会議{n}が始まった"
        self._emit(tick, "meeting_start", text, meeting=n, trigger=trigger,
                   reporter=who[0] if who else None, victim=who[1] if who else None,
                   **({"opener": opened[0]} if opened[0] else {}))

    def _meeting_end(self, tick: int, pos: Optional[Pos]) -> None:
        self._meeting_open = False
        self._meeting_wait = 0
        self._room = room_of(pos) if pos else self._room
        self._hall_from = None
        self._cand, self._cand_count = None, 0
        self._end_seen(tick, why="会議")
        self._emit(tick, "meeting_end", f"会議{self._meeting_no}が終わった。{self._place()} から探索を再開した",
                   meeting=self._meeting_no)
