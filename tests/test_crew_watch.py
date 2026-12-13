"""クルーの警戒（mineland/aria/crew_watch.py）のテスト"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import crew_watch as cw  # noqa: E402

NODE = shutil.which("node")

# setInterval の中身を受け取り、手で回す（1 回 = 10 tick）
HARNESS = r"""
class V { constructor(x,y,z){this.x=x;this.y=y;this.z=z}
  distanceTo(o){return Math.hypot(this.x-o.x,this.y-o.y,this.z-o.z)} clone(){return new V(this.x,this.y,this.z)} }
const SC = __SC__;
const cbs = [];
global.setInterval = (f) => { cbs.push(f); return cbs.length };
global.clearInterval = () => {};
const out = {looks: [], yaws: []};
let bot = {
  entity: {position: new V(0, 65, 0), yaw: 0, pitch: 0},
  pathfinder: {isMoving: () => false},
  once(){},
  look(y, p){ out.looks.push(+y.toFixed(3)); this.entity.yaw = y },
};
(async () => {
  for (let i = 0; i < SC.runs; i++) { __CODE__ }
  out.intervals = cbs.length;
  const real = bot;
  if (SC.abort) bot = undefined;            // bot_manager は中断した JS の bot を undefined にする
  { const bot = real;
  for (let k = 0; k < SC.steps; k++) {
    if (SC.walk_until && k < SC.walk_until) bot.entity.position = bot.entity.position.clone(), bot.entity.position.x += 1;
    if (SC.turn_at === k) bot.entity.yaw += 1.0;
    cbs.forEach(f => f());
    out.yaws.push(+bot.entity.yaw.toFixed(3));
  }
  }
  process.stdout.write(JSON.stringify(out));
})();
"""


def glance(**sc):
    base = {"runs": 1, "steps": 20, "walk_until": 0, "turn_at": -1, "abort": False}
    base.update(sc)
    js = HARNESS.replace("__SC__", json.dumps(base)).replace("__CODE__", cw.build_glance_js(cw.WatchConfig()))
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


needs_node = pytest.mark.skipif(NODE is None, reason="node がない")


@needs_node
def test_glance_turns_90_every_60_ticks_after_standing_40():
    out = glance(steps=17)
    # 1 回目の呼び出しは前の位置がないので止まっている 1 回目。4 回（40 tick）で 1 回目の見回し、その後 6 回ごと
    assert out["looks"] == pytest.approx([1.571, 3.142, 4.712], abs=1e-3)
    assert out["yaws"][3] == pytest.approx(1.571, abs=1e-3)
    assert out["intervals"] == 1


@needs_node
def test_glance_keeps_working_after_the_js_is_aborted():
    out = glance(steps=17, abort=True)
    assert out["looks"] == pytest.approx([1.571, 3.142, 4.712], abs=1e-3)


@needs_node
def test_glance_installs_once_even_if_code_runs_many_times():
    assert glance(runs=3)["intervals"] == 1


@needs_node
def test_glance_waits_while_walking():
    out = glance(steps=10, walk_until=8)
    assert out["looks"] == []                 # 8 回目まで歩き、止まってから 4 回たっていない
    assert glance(steps=12, walk_until=8)["looks"] == pytest.approx([1.571], abs=1e-3)


@needs_node
def test_glance_waits_after_another_js_turned_the_bot():
    out = glance(steps=6, turn_at=2)          # 見張りの JS が向きを変えたら、また 40 tick 待つ
    assert out["looks"] == []
    assert glance(steps=7, turn_at=2)["looks"] == pytest.approx([1.0 + 1.571], abs=1e-3)


def test_run_wrapper_prepends_only_to_real_code():
    actions = iter([NS(code="await bot.chat('x')"), NS(code="  "), NS(code=None)])
    agent = NS(run=lambda *a, **k: next(actions), role="crewmate", bot_name="Martin", state_builder=None)
    agent.run._human_view = True
    cw.install([agent], cw.WatchConfig(follow=False))
    a1 = agent.run()
    assert a1.code.startswith("{\n  if (!bot.__crewGlance)") and a1.code.endswith("await bot.chat('x')")
    assert agent.run().code == "  "
    assert agent.run().code is None
    assert agent.run._human_view is True


# ── つけられていることへの気づき ─────────────────────────────────────

def gs(tick, me, others=(), phase=0, ghost=False):
    return NS(tick=tick, phase=phase, is_ghost=ghost, own_position=me,
              visible_players=[NS(name=n, position=p, distance=None) for n, p in others])


def walk(name, frames):
    found = []
    for f in frames:
        found += cw.on_update(name, f)
    return found


def setup_function(_):
    cw._cfg = cw.WatchConfig()
    cw.reset()


def test_follower_behind_is_detected_once():
    frames = [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 6, 65, 0))]) for t in range(0, 420, 20)]
    found = walk("Martin", frames)
    assert [f["who"] for f in found] == ["Olivia"]
    f = found[0]
    assert f["ticks"] >= 300 and f["moved"] >= 20 and f["behind"] is True and f["dist"] == 6.0
    line = cw.context_line("Martin")
    assert line.startswith("[WATCH] You may be being followed: Olivia has stayed behind you")


def test_standing_next_to_someone_is_not_following():
    frames = [gs(t, (0, 65, 0), [("Olivia", (3, 65, 0))]) for t in range(0, 1000, 20)]
    assert walk("Martin", frames) == []
    assert cw.context_line("Martin") is None


def test_gap_longer_than_limit_restarts_the_count():
    frames = [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 6, 65, 0))] if t < 200 or t > 420 else [])
              for t in range(0, 640, 20)]
    found = walk("Martin", frames)
    assert found == []                         # 200〜420 の間見えず、数え直したのでまだ 300 tick たっていない


def test_short_gaps_are_bridged():
    frames = [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 5, 65, 0))] if t % 100 == 0 else [])
              for t in range(0, 420, 20)]
    found = walk("Martin", frames)
    assert [f["who"] for f in found] == ["Olivia"] and found[0]["behind"] is True


def test_someone_ahead_is_not_following_me():
    frames = [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 + 5, 65, 0))]) for t in range(0, 420, 20)]
    assert walk("Martin", frames) == []                 # 前を歩く人について行っているのは自分


def test_walking_side_by_side_is_not_following():
    # game8：Jason（クルー）が 1 ブロック横を一緒に歩いていたのを「ついてきている」とした
    frames = [gs(t, (t / 10, 65, 0), [("Jason", (t / 10 - 0.5, 65, 1))]) for t in range(0, 420, 20)]
    assert walk("Michael", frames) == []


def test_meeting_and_far_players_reset():
    frames = [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 6, 65, 0)), ("Far", (t / 10 + 30, 65, 0))])
              for t in range(0, 200, 20)]
    frames.append(gs(200, (0, 65, 0), phase=1))
    frames += [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 6, 65, 0))]) for t in range(220, 420, 20)]
    assert walk("Martin", frames) == []


def test_context_line_disappears_after_show_ticks():
    walk("Martin", [gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 6, 65, 0))]) for t in range(0, 420, 20)])
    assert cw.context_line("Martin", tick=420) is not None
    assert cw.context_line("Martin", tick=400 + cw._cfg.show_ticks + 20) is None


def test_install_wraps_crew_only_and_writes_history():
    lines = []
    store = NS(write_line=lambda *a, **k: lines.append((a, k)))

    def builder():
        sb = NS(tick=0)
        sb.update = lambda g: None
        sb.summarize_for_context = lambda: "STATE"
        sb.summarize_for_context._kill_site = True
        return sb

    crew = NS(run=lambda: NS(code="x"), role="crewmate", bot_name="Martin", state_builder=builder())
    imp = NS(run=lambda: NS(code="x"), role="imposter", bot_name="Olivia", state_builder=builder())
    assert cw.install([crew, imp], store=store) == ["Martin"]
    assert imp.run().code == "x"
    for t in range(0, 420, 20):
        crew.state_builder.update(gs(t, (t / 10, 65, 0), [("Olivia", (t / 10 - 6, 65, 0))]))
    assert len(lines) == 1
    (name, tick, kind, text), kw = lines[0]
    assert (name, kind) == ("Martin", "followed") and "Olivia が" in text and "ついてきていた" in text
    out = crew.state_builder.summarize_for_context()
    assert out.startswith("STATE\n[WATCH]")
    assert crew.state_builder.summarize_for_context._kill_site is True
