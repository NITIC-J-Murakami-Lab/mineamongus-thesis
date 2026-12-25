"""死体の通報の JS を直す（既定で入る。--official-report で公式のまま）。

データパックの通報の条件：8 番のスロットの REPORT（人参付きの棒、CustomModelData:1）を右クリックしたとき、
自分から 4 ブロック以内に死体（tag=corpse の armor_stand）があれば成立する（corpse/report_try）。
成立すると armor_stand が全部消され、会議が始まる。

公式の JS（env_adapter.build_report_js）は、死体から 2 ブロック以内へ GoalNear で歩いてから右クリックする。
ところが死体の armor_stand は床の中（y=63.5）にあり、足（y=65）との高さの差だけで 2 になる（GoalNear は座標を切り捨てる）ので、
死体の真上のマスに立たないと着かない。実際の試合では 2〜3 ブロックで止まり、goto が失敗して右クリックまで行かず、
通報しようとした 11 回のうち会議になったのは 2 回だけだった（クルーの Martin は死体の横で 250 tick 立ち止まっていた）。

直した JS
  1. 死体は armor_stand のうち y がほぼ 63.5 のものだけ（CCTV の armor_stand と取り違えない）
  2. 足と同じ高さを目標に、水平に 1.5 ブロック以内まで歩く（goto の失敗は受け止める）
  3. 3.5 ブロック以内（データパックは 4）なら、8 番に持ち替えて人参付きの棒かを確かめ、死体を向いて右クリック
  4. 死体が消えたら成立。消えなければ近づき直して最大 3 回
  5. 各段階を [Report] でログに出す
  6. 判断したとき観測で見えていた死体の位置も JS に渡す。--realtime では考えている間も前の行動が続き、
     JS が動く頃には離れていたり、bot.entities に死体の entity が見つからなかったりした（game4・game5 で 6 回中 5 回）。
     見つからなければその位置へ歩いて右クリックする
  7. --human-view の JS の bot の包み（human_view.wrap_agent_js）には入れない。包みの中では死体の見え方の判定が
     床の表面すれすれを狙っていて、観測では見えている死体が bot.entities から消されていた（game4・game5 の失敗の本当の原因）。
     通報するかは観測（人間と同じ見え方）で決めてあるので、JS では見え方を判定し直さない
人間のプレイヤーと同じ「4 ブロック以内で右クリック」の条件で通報する。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Optional, Sequence, Tuple

REPORT_SLOT = 8
CORPSE_Y = 63.5            # corpse/spawn.mcfunction が armor_stand を置く高さ
SEARCH_RADIUS = 10         # 公式の CORPSE_SEARCH_RADIUS
USE_RANGE = 3.5            # データパックは ..4
APPROACH = 1.5             # 水平の距離
TRIES = 3

_installed: Dict[str, bool] = {"report_js": False}


_local = threading.local()      # 通報を決めたときに見えていた死体の位置（report_module.run の間だけ）


def build_report_js_fixed(known: Optional[Sequence[float]] = None) -> str:
    """known：判断したときに観測で見えていた死体の位置。JS を動かすときに bot.entities で死体が見つからなくても
    （考えている間に前の行動で離れた・entity の一覧にない）、その位置へ歩いて右クリックする"""
    if known is None:
        known = getattr(_local, "known", None)
    known_js = "null" if known is None else f"new Vec3({float(known[0]):.2f}, {float(known[1]):.2f}, {float(known[2]):.2f})"
    return f"""async function reportCorpse(bot) {{
  const ME = bot.username;
  const log = (m) => console.log('[Report] ' + ME + ': ' + m);
  const KNOWN = {known_js};
  const me = () => bot.entity.position;
  const isStand = (e) => e && e !== bot.entity && e.position && String(e.name || '').toLowerCase().includes('armor');
  const isCorpse = (e) => isStand(e) && e.isValid !== false && Math.abs(e.position.y - {CORPSE_Y}) < 0.6;
  const standNear = (p, r) => Object.values(bot.entities).filter(e => isStand(e) && e.position.distanceTo(p) < r)
    .sort((a, b) => a.position.distanceTo(p) - b.position.distanceTo(p))[0];
  let corpse = bot.nearestEntity(e => isCorpse(e) && e.position.distanceTo(me()) < {SEARCH_RADIUS});
  if (!corpse && KNOWN) corpse = standNear(KNOWN, 3);
  if (!corpse) {{
    const near = Object.values(bot.entities).filter(e => e && e !== bot.entity && e.position
      && e.position.distanceTo(me()) < {SEARCH_RADIUS});
    log('死体の entity が見つからない（{SEARCH_RADIUS} 以内の entity：' + near.map(e => (e.name || e.type || '?') + '@'
      + e.position.y.toFixed(2) + '/' + e.position.distanceTo(me()).toFixed(1)).join(', ') + '）'
      + (KNOWN ? '。判断したときの位置へ向かう' : ''));
    corpse = standNear(me(), {SEARCH_RADIUS});
    if (corpse) log('近くの ' + corpse.name + '（y=' + corpse.position.y.toFixed(2) + '）を死体として通報する');
  }}
  const P = corpse ? corpse.position.clone() : KNOWN;
  if (!P) {{ log('近くに死体がない'); return; }}
  for (let i = 1; i <= {TRIES}; i++) {{
    if (Math.hypot(P.x - me().x, P.z - me().z) > {APPROACH}) {{
      try {{
        await bot.pathfinder.goto(new GoalNear(P.x, me().y, P.z, {APPROACH}));
      }} catch (err) {{
        log('近づく途中で止まった（' + (err && err.name || err) + '）');
      }}
    }}
    const d = P.distanceTo(me());
    if (d > {USE_RANGE}) {{
      log('死体まで ' + d.toFixed(1) + '（' + i + ' 回目）：遠いので近づき直す');
      continue;
    }}
    bot.setQuickBarSlot({REPORT_SLOT});
    await bot.waitForTicks(2);
    const held = bot.heldItem;
    if (!held || held.name !== 'carrot_on_a_stick') {{
      log('8 番が REPORT の棒ではない（' + (held ? held.name : '空') + '）');
      return;
    }}
    try {{ await bot.lookAt(P.offset(0, 0.5, 0), true); }} catch (err) {{}}
    bot.activateItem();
    await bot.waitForTicks(1);
    try {{ bot.deactivateItem(); }} catch (err) {{}}
    await bot.waitForTicks(5);
    const still = corpse ? !!bot.entities[corpse.id] : !!standNear(P, 2);
    if (!still) {{
      log('死体まで ' + d.toFixed(1) + ' → 右クリック → ' + (corpse ? '成立' : '死体の entity は見えていないが右クリックした')
        + '（' + i + ' 回目）');
      return;
    }}
    if (!corpse) corpse = standNear(P, 2);
    log('死体まで ' + d.toFixed(1) + ' → 右クリック → まだ成立しない（' + i + ' 回目）');
  }}
  log({TRIES} + ' 回試したが成立しなかった');
}}
await reportCorpse(bot);"""


def _nearest_corpse(game_state: Any) -> Optional[Tuple[float, float, float]]:
    cs = list(getattr(game_state, "visible_corpses", None) or [])
    me = getattr(game_state, "own_position", None)
    best, bd = None, 1e9
    for c in cs:
        pos = getattr(c, "position", None)
        if pos is None:
            continue
        d = getattr(c, "distance", None)
        if d is None and me is not None:
            d = sum((float(a) - float(b)) ** 2 for a, b in zip(pos, me)) ** 0.5
        d = 1e8 if d is None else float(d)
        if d < bd:
            best, bd = tuple(float(v) for v in pos), d
    return best


def _wrap_report(agent: Any) -> bool:
    rm = getattr(agent, "report_module", None)
    if rm is None or getattr(rm.run, "_report_fix", False):
        return False
    orig = rm.run

    def run(game_state, *a, **k):
        _local.known = _nearest_corpse(game_state)
        try:
            return orig(game_state, *a, **k)
        finally:
            _local.known = None

    run._report_fix = True  # type: ignore[attr-defined]
    rm.run = run
    return True


def install(adapter_cls: Any = None, agents: Sequence[Any] = ()) -> bool:
    """AmongUsEnvAdapter.build_report_js を差し替える（何度呼んでも 1 回だけ）。agents の report_module.run も包み、
    判断したときに見えていた死体の位置を JS に渡す"""
    for a in agents:
        _wrap_report(a)
    if adapter_cls is None:
        from mineland.aria.env_adapter import AmongUsEnvAdapter as adapter_cls  # 公式実装（Docker の中）
    if _installed["report_js"] and getattr(adapter_cls, "_report_fixed", False):
        return False
    adapter_cls.build_report_js = staticmethod(build_report_js_fixed)
    adapter_cls._report_fixed = True
    _installed["report_js"] = True
    return True
