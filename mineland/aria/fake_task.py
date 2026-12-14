"""インポスターのタスクのふり（--fake-task-ticks）。

公式の Aria では、インポスターの mode="mission" が壊れている。
  1. 「未完了のタスク」の一覧は観測の自分のタスクの状態から作るので、タスクのないインポスターはいつも空。
     LLM が何を選んでも一覧にないので mission=none になり、行き先が codegen に渡らない
  2. 座標の読み取り（mission_module._lookup_mission_coords）は「行の先頭の番号」しか読まないので、
     インポスターの personal message（1行に4つずつ並ぶ「Fake Mission Locations」）からは 1・5・9・13・17 しか読めない
  3. codegen への指示はクルーと同じ「ボタンを押したら 90 秒（1800 tick）完全に動くな」なので、
     何も起きないボタンの前で 90 秒立ち止まる
その結果、ふりのたびにカフェテリア（mission1 か、近くのボタン）で長く止まっていた。

ここでは公式のファイルを書き換えず、インポスターの mission_module だけを包む。
  1. 一覧：MissionModule.run の間だけ、state_builder.pending_missions() を偽タスクの 20 か所
     （直前に使った avoid_recent か所を除く）にする。どこを選ぶかは LLM のまま
  2. 座標：番号が行の途中にあっても読む（クルーの書き方は公式の読み取りが先に当たるので変わらない）
  3. 立ち止まり：インポスターのときだけ、90 秒の指示を「ふり。ボタンを押したら stay_ticks だけいて終わる」に替える
     （stay_ticks=0 なら公式の 90 秒の指示のまま）
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

_LOC = re.compile(r"(?<!\d)(\d+):\s*\((-?\d+),\s*(-?\d+),\s*(-?\d+)\)")
_STAY = re.compile(r"IMPORTANT: After pressing the button.*$", re.S)


@dataclass
class FakeTaskConfig:
    stay_ticks: int = 200     # ボタンを押したあと、その場にいる tick（0 なら公式の 90 秒の指示のまま）
    avoid_recent: int = 2     # 直前に使ったこの数の場所は選ばせない（cycle=False のとき）
    cycle: bool = False       # 配られた偽タスク（--official-fake-list でないとき）：ふりをした場所は一覧から消し、
                              # 全部やり終えたら最初に戻す（クルーのタスクが減っていくのと同じ見え方。見回る範囲も広がる）


_cfg = FakeTaskConfig()


def parse_locations(personal_message: Optional[str]) -> Dict[int, Tuple[int, int, int]]:
    """personal message の「…mission locations」以降から、番号 → 座標。1行にいくつ並んでいても読む"""
    text = personal_message or ""
    m = re.search(r"mission locations?", text, re.I)
    if m is None:
        return {}
    out: Dict[int, Tuple[int, int, int]] = {}
    for g in _LOC.finditer(text[m.end():]):
        out.setdefault(int(g.group(1)), (int(g.group(2)), int(g.group(3)), int(g.group(4))))
    return out


def lookup_coords(orig, personal_message: str, mission_id):
    """公式の _lookup_mission_coords を先に使い、見つからなければ行の途中の番号も読む"""
    hit = orig(personal_message, mission_id)
    if hit is not None or mission_id is None:
        return hit
    return parse_locations(personal_message).get(int(mission_id))


def stay_text(stay_ticks: int) -> str:
    return (
        f"This is a FAKE task: you are an imposter and the button does nothing. Walk to the location, "
        f"press the button so you look busy, wait with bot.waitForTicks({int(stay_ticks)}), then finish. "
        f"Do NOT wait longer than {int(stay_ticks)} ticks."
    )


def fake_plan(plan_text: str, stay_ticks: int) -> str:
    if stay_ticks <= 0 or not isinstance(plan_text, str):
        return plan_text
    new, n = _STAY.subn(stay_text(stay_ticks), plan_text)
    return new if n else f"{plan_text} {stay_text(stay_ticks)}"


class _FakePending:
    """run の間だけ state_builder.pending_missions / done_missions を差し替える"""

    def __init__(self, sb: Any, keys: List[str]):
        self.sb, self.keys = sb, keys

    def __enter__(self):
        self.had = {k: k in vars(self.sb) for k in ("pending_missions", "done_missions")} if hasattr(self.sb, "__dict__") else {}
        self.saved = {k: vars(self.sb)[k] for k, h in self.had.items() if h}
        self.sb.pending_missions = lambda: list(self.keys)
        self.sb.done_missions = lambda: []
        return self

    def __exit__(self, *exc):
        for k in ("pending_missions", "done_missions"):
            if k in self.saved:
                setattr(self.sb, k, self.saved[k])
            else:
                try:
                    delattr(self.sb, k)
                except AttributeError:
                    pass
        return False


def _wrap(agent: Any, locs: Dict[int, Tuple[int, int, int]]) -> None:
    mm = agent.mission_module
    if getattr(mm.run, "_fake_task", False):
        return
    orig_run = mm.run
    recent: List[str] = []
    faked: List[str] = []        # cycle：今の周でふりをした場所
    name = getattr(agent, "bot_name", "?")

    def run(raw_obs, game_state, state_builder, *args, **kwargs):
        every = [f"mission{i}" for i in sorted(locs)]
        if _cfg.cycle:
            keys = [k for k in every if k not in faked]
            if not keys:                                 # 全部やり終えたら最初に戻す（直前の 1 か所は続けて選ばせない）
                last = faked[-1:]
                faked.clear()
                keys = [k for k in every if k not in last] or every
                print(f"[FakeTask] {name}: 配られた偽タスクを全部ふりし終えたので、最初に戻す")
        else:
            keys = [k for k in every if k not in recent] or every
        # キルの現場の近くは外す（kill_site.py。キルからしばらくの間・次の会議まで）
        try:
            from mineland.aria import kill_site
            tick = int(getattr(state_builder, "tick", 0) or 0)
            away = [k for k in keys if not kill_site.near_active_site(name, tick, locs[int(k[7:])])]
            if len(away) < len(keys):
                print(f"[FakeTask] {name}: キルの現場に近い {len(keys) - len(away)} か所を外す")
            keys = away or keys
        except Exception:
            pass
        with _FakePending(state_builder, keys):
            res = orig_run(raw_obs, game_state, state_builder, *args, **kwargs)
        key = ((res or {}).get("metadata") or {}).get("mission")
        if key and key != "none":
            if _cfg.cycle and key not in faked:
                faked.append(key)
            recent.append(key)
            while len(recent) > max(0, _cfg.avoid_recent):
                recent.pop(0)
            try:
                pos = locs.get(int(key.replace("mission", "")))
            except ValueError:
                pos = None
            stay = f"{_cfg.stay_ticks} tick" if _cfg.stay_ticks > 0 else "公式どおり 1800 tick"
            left = f"、残り {len([k for k in every if k not in faked])} か所" if _cfg.cycle else ""
            print(f"[FakeTask] {name} → {key} {pos}、{stay}{left}")
        else:
            print(f"[FakeTask] {name} → 選べなかった（{key}）")
        return res

    run._fake_task = True  # type: ignore[attr-defined]
    mm.run = run

    cg = getattr(mm, "_codegen", None)
    gen = getattr(cg, "generate", None)
    if callable(gen) and not getattr(gen, "_fake_task", False):
        def generate(short_term_plan, *args, **kwargs):
            return gen(fake_plan(short_term_plan, _cfg.stay_ticks), *args, **kwargs)
        generate._fake_task = True  # type: ignore[attr-defined]
        cg.generate = generate


_patched = {"lookup": False}


def install(agents: Sequence[Any], cfg: Optional[FakeTaskConfig] = None, mission_mod: Any = None) -> List[str]:
    """インポスターの mission_module を包む。包んだ人の名前を返す。mission_mod はテスト用（公式の mission_module）"""
    global _cfg
    if cfg is not None:
        _cfg = cfg
    if mission_mod is None:
        from mineland.aria.modules import mission_module as mission_mod
    if not _patched["lookup"]:
        orig = mission_mod._lookup_mission_coords
        mission_mod._lookup_mission_coords = lambda pm, mid: lookup_coords(orig, pm, mid)
        _patched["lookup"] = True
    done = []
    for a in agents:
        mm = getattr(a, "mission_module", None)
        if getattr(a, "role", None) != "imposter" or mm is None:
            continue
        locs = parse_locations(getattr(mm, "personal_message", None))
        if not locs:
            print(f"[FakeTask] {getattr(a, 'bot_name', '?')}: personal message に偽タスクの場所がないので包まない")
            continue
        _wrap(a, locs)
        done.append(getattr(a, "bot_name", "?"))
    return done
