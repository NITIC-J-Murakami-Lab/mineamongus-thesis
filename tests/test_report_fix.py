"""死体の通報の JS（mineland/aria/report_fix.py）のテスト。Node で偽の bot に対して動かす"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import report_fix  # noqa: E402

NODE = shutil.which("node")

HARNESS = r"""
class V { constructor(x,y,z){this.x=x;this.y=y;this.z=z}
  distanceTo(o){return Math.hypot(this.x-o.x,this.y-o.y,this.z-o.z)}
  offset(a,b,c){return new V(this.x+a,this.y+b,this.z+c)} clone(){return new V(this.x,this.y,this.z)} }
const Vec3 = V;
class GoalNear { constructor(x,y,z,r){this.x=x;this.y=y;this.z=z;this.r=r} }
const SC = __SC__;
const out = {logs: [], uses: 0, gotos: []};
console.log = (m) => out.logs.push(String(m));
const corpse = {id: 5, name: 'armor_stand', position: new V(...SC.corpse)};
const dummy = {id: 6, name: 'armor_stand', position: new V(...SC.dummy)};
const ents = SC.no_entity ? {6: dummy} : {5: corpse, 6: dummy};
const bot = {
  username: 'Martin', entity: {position: new V(...SC.me)}, entities: ents,
  heldItem: null, slot: 0,
  nearestEntity(f){ let b=null,bd=1e9; for (const e of Object.values(this.entities)) { if (!f(e)) continue;
    const d=e.position.distanceTo(this.entity.position); if (d<bd){bd=d;b=e} } return b },
  pathfinder: { async goto(g){ out.gotos.push([g.x,g.y,g.z,g.r]);
    if (SC.goto_fails) throw Object.assign(new Error('x'), {name: 'NoPath'});
    bot.entity.position = new V(g.x + g.r * 0.9, g.y, g.z) } },
  setQuickBarSlot(s){ this.slot = s; this.heldItem = s === 8 ? {name: SC.item} : null },
  async waitForTicks(){}, async lookAt(){},
  activateItem(){ out.uses++;
    if (out.uses >= SC.works_on && this.slot === 8 && corpse.position.distanceTo(this.entity.position) <= 4) delete this.entities[5] },
  deactivateItem(){},
};
(async () => { __CODE__ ; process.stdout.write(JSON.stringify(out)) })();
"""


def run(known=None, **sc):
    base = {"corpse": [100.5, 63.5, 50.5], "dummy": [101, 66, 50], "me": [106, 65, 50],
            "goto_fails": False, "item": "carrot_on_a_stick", "works_on": 1}
    base.update(sc)
    js = HARNESS.replace("__SC__", json.dumps(base)).replace("__CODE__", report_fix.build_report_js_fixed(known))
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


pytestmark = pytest.mark.skipif(NODE is None, reason="node がない")


def test_reports_after_walking_at_foot_level_ignoring_cctv_stand():
    out = run()
    assert out["uses"] == 1 and "成立（1 回目）" in out["logs"][-1]
    # 死体（y=63.5）の真上ではなく、足の高さで水平 1.5 を目指す（CCTV の armor_stand は選ばない）
    assert out["gotos"] == [[100.5, 65, 50.5, 1.5]]


def test_goto_failure_still_right_clicks_when_within_range():
    out = run(me=[103, 65, 50], goto_fails=True)        # 3D 2.9 < 3.5
    assert out["uses"] == 1 and any("止まった" in x for x in out["logs"])


def test_retries_until_the_corpse_disappears_and_gives_up_far_away():
    assert run(works_on=2)["uses"] == 2
    far = run(me=[109, 65, 50], goto_fails=True)
    assert far["uses"] == 0 and "成立しなかった" in far["logs"][-1]


def test_wrong_item_does_not_click():
    out = run(item="paper")
    assert out["uses"] == 0 and "REPORT の棒ではない" in out["logs"][-1]


def test_install_replaces_build_report_js_once():
    class Adapter:
        @staticmethod
        def build_report_js():
            return "official"
    report_fix._installed["report_js"] = False
    assert report_fix.install(Adapter) is True
    assert Adapter.build_report_js() == report_fix.build_report_js_fixed()
    assert report_fix.install(Adapter) is False


def test_falls_back_to_any_nearby_armor_stand_and_logs_what_it_saw():
    out = run(corpse=[100.5, 62.0, 50.5], dummy=[140, 66, 50])        # y が想定（63.5）と違う
    assert out["uses"] == 1 and any("を死体として通報する" in x for x in out["logs"])
    assert any("armor_stand@62.00" in x for x in out["logs"])


def test_uses_the_position_seen_when_deciding_if_the_entity_is_missing():
    # game4・game5：判断したときは見えていたのに、JS では bot.entities に死体がなかった
    out = run(known=[100.5, 63.5, 50.5], no_entity=True, dummy=[140, 66, 50])
    assert out["uses"] == 1 and out["gotos"] == [[100.5, 65, 50.5, 1.5]]
    assert any("判断したときの位置へ向かう" in x for x in out["logs"]) and "右クリックした" in out["logs"][-1]
    assert run(no_entity=True, dummy=[140, 66, 50])["uses"] == 0          # 位置もわからなければ何もしない


def test_wrapper_passes_the_nearest_visible_corpse_to_the_js():
    seen = {}

    class RM:
        def run(self, game_state, *a, **k):
            seen["code"] = report_fix.build_report_js_fixed()
            return {"code": seen["code"]}
    agent = NS(report_module=RM())
    assert report_fix._wrap_report(agent) and not report_fix._wrap_report(agent)
    gs = NS(own_position=(0, 65, 0), visible_corpses=[NS(position=(30, 63.5, 0), distance=30.0),
                                                      NS(position=(3, 63.5, 1), distance=3.2)])
    agent.report_module.run(gs)
    assert "new Vec3(3.00, 63.50, 1.00)" in seen["code"]
    assert "const KNOWN = null" in report_fix.build_report_js_fixed()     # 包みの外では渡さない
