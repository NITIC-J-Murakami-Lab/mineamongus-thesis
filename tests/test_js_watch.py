"""行動の JS の打ち切りのログ（mineland/aria/js_watch.py）のテスト"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import js_watch as jw  # noqa: E402

NODE = shutil.which("node")

# bot_manager.js の runCodeByOrder のまね：eval の中のコードは外の `let bot` を見る。中断すると bot = undefined
HARNESS = r"""
const SC = __SC__;
class GoalNear { constructor(x, y, z) { this.x = x; this.y = y; this.z = z } }
const out = [];
console.log = (m) => out.push(String(m));
const real = {
  username: 'Martin', entity: {position: {x: 1, y: 65, z: 2}},
  pathfinder: {goal: new GoalNear(10, 65, 20), isMoving: () => true},
  waitForTicks: (n) => new Promise(r => setTimeout(r, n)),
};
function runCode(code) {
  let bot = real;
  const ctl = {abort() { bot = undefined }};
  const p = eval("(async () =>{\n" + code + "\n})()").catch(() => {});
  return {p, ctl};
}
(async () => {
  const codes = SC.codes;
  const runs = [];
  for (const c of codes) {
    runs.push(runCode(c));
    if (SC.abort_first && runs.length === 1) runs[0].ctl.abort();
    await new Promise(r => setTimeout(r, 5));
  }
  await new Promise(r => setTimeout(r, SC.wait));
  process.stdout.write(JSON.stringify(out));
})();
"""


def run(codes, wait=120, abort_first=False):
    sc = {"codes": codes, "wait": wait, "abort_first": abort_first}
    js = HARNESS.replace("__SC__", json.dumps(sc))
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


needs_node = pytest.mark.skipif(NODE is None, reason="node がない")

LONG = "async function completeMission(bot) { await bot.waitForTicks(100); }\nawait completeMission(bot);"
SHORT = "await bot.waitForTicks(1);"


@needs_node
def test_running_js_is_reported_with_state():
    out = run([jw.wrap(LONG, "MISSION", warn_ms=30)])
    assert len(out) == 1
    line = out[0]
    assert line.startswith("[JSTimeout] Martin: running mode=MISSION js=completeMission t=0s pos=1.0,65.0,2.0")
    assert "moving=true goal=GoalNear x=10.0 y=65.0 z=20.0 newer=0" in line


@needs_node
def test_finished_js_says_nothing():
    assert run([jw.wrap(SHORT, "EXPLORE", warn_ms=60)]) == []


@needs_node
def test_superseded_and_aborted_are_told_apart():
    out = run([jw.wrap(LONG, "MISSION", warn_ms=40), jw.wrap(SHORT, "EXPLORE", warn_ms=40)])
    assert len(out) == 1 and "superseded mode=MISSION" in out[0] and "newer=1" in out[0]
    out = run([jw.wrap(LONG, "KILL", warn_ms=40)], abort_first=True)
    assert len(out) == 1 and "aborted mode=KILL" in out[0]


@needs_node
def test_wrapped_code_still_runs_and_returns():
    code = "function f() { return 3 }\nconsole.log('v=' + f());\nreturn;\nconsole.log('never');"
    assert run([jw.wrap(code, warn_ms=60)]) == ["v=3"]


def test_wrap_once_and_skip_empty():
    w = jw.wrap(SHORT, "X")
    assert jw.wrap(w, "X") == w and jw.wrap("  ") == "  " and jw.wrap(None) is None
    assert jw.label_of("// c\n{\nawait bot.chat('hi')\n}") == "await bot.chat('hi')"


def test_install_wraps_run_with_last_mode():
    agent = NS(bot_name="Martin", _last_mode="REPORT")
    agent.run = lambda: NS(code="async function reportCorpse(bot) {}\nawait reportCorpse(bot);")
    agent.run._human_view = True
    assert jw.install([agent]) == ["Martin"] and jw.install([agent]) == []
    code = agent.run().code
    assert code.startswith("// [js_watch]") and "mode=REPORT js=reportCorpse" in code
    assert agent.run._human_view is True
