"""人間と同じ見え方（mineland/aria/human_view.py）のテスト。

尾行とキルの JS は、node があれば偽物の bot で実際に動かして確かめる。"""

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import human_view as hv  # noqa: E402


@pytest.fixture(autouse=True)
def _reset():
    hv._builders.clear()
    hv._installed["kill_js"] = False
    hv._cfg = hv.HumanViewConfig()
    yield
    hv._builders.clear()


def P(name, pos, seen, dead=False):
    return NS(name=name, position=pos, last_seen_tick=seen, is_dead=dead)


def builder(tick=1000, own=(0.0, 0.0, 0.0), players=(), mate=None, name="James"):
    return NS(tick=tick, own_position=own, bot_name=name, teammate=mate,
              players={p.name: p for p in players}, _dead_players=set(),
              nearest_alive_player=lambda verbose=False: "WALLHACK")


# ── 見え方 ──────────────────────────────────────────────────────────

def test_filter_state_keeps_only_players_and_corpses_in_sight():
    state = NS(visible_players=[NS(name="Steve", in_sight=True), NS(name="Noah", in_sight=False)],
               visible_corpses=[NS(position=(1, 0, 0)), NS(position=(9, 0, 0))])
    raw = {"target_entities": [{"name": "Steve", "in_sight": True}, {"name": "armor_stand", "in_sight": False},
                               {"name": "Noah", "in_sight": False}, {"name": "armor_stand", "in_sight": True}]}
    hv.filter_state(state, raw)
    assert [p.name for p in state.visible_players] == ["Steve"]
    assert [c.position for c in state.visible_corpses] == [(9, 0, 0)]


def test_corpses_untouched_when_raw_does_not_match():
    state = NS(visible_corpses=[NS(position=(1, 0, 0))])
    hv.filter_corpses(state, {"target_entities": []})   # 数が合わなければ触らない
    assert len(state.visible_corpses) == 1
    hv.filter_corpses(state, {})                         # target_entities がなければ触らない
    assert len(state.visible_corpses) == 1


# ── 狙う相手 ─────────────────────────────────────────────────────────

def test_nearest_only_among_recently_seen_alive_non_teammates():
    sb = builder(players=[P("Steve", (30.0, 0, 0), 900), P("Noah", (15.0, 0, 0), 100),   # Noah は 900 tick 前
                          P("Olivia", (2.0, 0, 0), 990), P("Jason", (3.0, 0, 0), 995, dead=True),
                          P("Ethan", None, -1)], mate="Olivia")
    assert hv.nearest_recent(sb, 600) == "Steve"
    assert hv.nearest_recent(sb, 1000) == "Noah"


def test_install_wraps_adapter_and_nearest_and_kill_js():
    sb = builder(players=[P("Steve", (30.0, 0, 0), 900)])
    raw_parse = lambda obs: NS(visible_players=[NS(name="Noah", in_sight=False)], visible_corpses=[])  # noqa: E731
    agent = NS(bot_name="James", state_builder=sb, env_adapter=NS(parse_obs=raw_parse))

    class Adapter:
        @staticmethod
        def build_kill_js(*a, **k):
            return "WALLHACK"

    hv.install([agent], hv.HumanViewConfig(recent_ticks=600), adapter_cls=Adapter)
    assert agent.env_adapter.parse_obs({}).visible_players == []
    assert sb.nearest_alive_player() == "Steve"
    js = Adapter.build_kill_js("James", 30, True, teammate="Olivia", target_name="Steve")
    assert "bot.players['Steve'].entity" not in js and "new Vec3(30.00, 0.00, 0.00)" in js
    hv.install([agent], adapter_cls=Adapter)   # 2回呼んでも二重に包まない
    assert sb.nearest_alive_player() == "Steve"


def test_last_seen_position_is_used_only_when_recent():
    hv._builders["James"] = builder(players=[P("Steve", (30.0, 1.0, 2.0), 300)])
    assert hv.last_seen("James", "Steve") is None              # 700 tick 前は古い
    hv._builders["James"].players["Steve"].last_seen_tick = 800
    assert hv.last_seen("James", "Steve") == (30.0, 1.0, 2.0)
    assert hv.last_seen("Olivia", "Steve") is None


# ── 死亡の知らせ ─────────────────────────────────────────────────────

def test_only_victim_and_killer_learn_the_death():
    def ag(name, role, target=None):
        return NS(bot_name=name, role=role, kill_module=NS(_current_target=target), state_builder=builder(name=name))
    agents = [ag("Steve", "crewmate"), ag("James", "imposter", "Steve"), ag("Olivia", "imposter", "Noah"),
              ag("Noah", "crewmate")]
    knows = hv.who_knows_death(agents, "Steve")
    assert [a.bot_name for a in knows] == ["Steve", "James"]
    hv.mark_dead(knows, "Steve")
    assert "Steve" in agents[1].state_builder._dead_players and not agents[2].state_builder._dead_players


# ── 尾行とキルの JS（node で偽物の bot を動かす） ────────────────────────

_HARNESS = r"""
const fs = require('fs');
const sc = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
class Vec3 {
  constructor(x, y, z) { this.x = x; this.y = y; this.z = z; }
  offset(dx, dy, dz) { return new Vec3(this.x + dx, this.y + dy, this.z + dz); }
  distanceTo(o) { return Math.hypot(this.x - o.x, this.y - o.y, this.z - o.z); }
  clone() { return new Vec3(this.x, this.y, this.z); }
}
class GoalNear { constructor(x, y, z, r) { this.x = x; this.y = y; this.z = z; this.r = r; } }
const log = { goto: [], attack: [], console: [] };
const mk = (name, p, inv) => ({ username: name, position: new Vec3(...p), metadata: [inv ? 0x20 : 0] });
const players = {};
for (const [n, p] of Object.entries(sc.players)) players[n] = { entity: mk(n, p.pos, p.invisible) };
const me = { position: new Vec3(...sc.me), yaw: sc.yaw ?? Math.PI };
const walls = sc.walls || [];   // [x の範囲の始まり, 終わり]：この x をまたぐ見通しはさえぎられる
const bot = {
  username: sc.name, entity: me, players,
  world: { raycast: (from, dir, range) => {
    const to = from.offset(dir.x * range, dir.y * range, dir.z * range);
    for (const [a, b] of walls) {
      if ((from.x < a && to.x > b) || (from.x > b && to.x < a)) return { name: 'stone' };
    }
    return null;
  } },
  pathfinder: { goto: async (g) => {
    log.goto.push([g.x, g.y, g.z]);
    me.position = new Vec3(g.x - 1, g.y, g.z);   // ゴールのすぐそばに着く
    for (const [n, p] of Object.entries(sc.after_goto || {})) players[n].entity.position = new Vec3(...p);
  } },
  lookAt: async () => {},
  attack: (e) => { log.attack.push(e.username); if (sc.fall) players[e.username].gamemode = 3; },
  waitForTicks: async () => {},
  entities: {},
};
const origLog = console.log;
console.log = (...a) => log.console.push(a.join(' '));
(async () => {
  await eval("(async () => {" + sc.code + "\n})()");
  console.log = origLog;
  process.stdout.write(JSON.stringify(log));
})().catch(e => { console.log = origLog; process.stdout.write(JSON.stringify({ error: String(e) })); });
"""


SOUTH = math.pi   # mineflayer の yaw：0 は北（-z）、π は南（+z）


def run_js(tmp_path, code, **sc):
    if shutil.which("node") is None:
        pytest.skip("node がない")
    (tmp_path / "h.js").write_text(_HARNESS, encoding="utf-8")
    (tmp_path / "s.json").write_text(json.dumps(dict(sc, code=code)), encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "h.js"), str(tmp_path / "s.json")],
                         capture_output=True, text=True, timeout=30)
    res = json.loads(out.stdout)
    assert "error" not in res, res
    return res


def test_js_kills_visible_target_without_witnesses(tmp_path):
    code = hv.build_kill_js_human("James", 30, True, teammate="Olivia", target_name="Steve")
    # yaw π は +z（南）向き（mineflayer の決まり）。Steve は正面 6 ブロック、相方の Olivia はそばにいてもよい
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], yaw=SOUTH, players={
        "Steve": {"pos": [0, 0, 6]}, "Olivia": {"pos": [1, 0, 1]}})
    assert res["attack"] == ["Steve", "Steve"]


def test_js_writes_killed_only_when_target_fell(tmp_path, monkeypatch):
    out = tmp_path / "hunt"
    monkeypatch.setattr(hv, "KILL_OUT_DIR", str(out))
    code = hv.build_kill_js_human("James", 30, True, target_name="Steve")
    sc = dict(name="James", me=[0, 0, 0], yaw=SOUTH, players={"Steve": {"pos": [0, 0, 6]}})
    res = run_js(tmp_path, code, **sc)
    assert any("but not fallen" in c for c in res["console"]) and not (out / "James.json").exists()
    res = run_js(tmp_path, code, fall=True, **sc)
    rec = json.loads((out / "James.json").read_text())
    assert any("Steve fell" in c for c in res["console"])
    assert rec["result"] == "killed" and rec["target"] == "Steve" and rec["pos"] == [0, 0, 6]
    assert rec["source"] == "vlm" and isinstance(rec["kill_ms"], (int, float))


def test_js_calls_off_kill_when_someone_can_see(tmp_path):
    code = hv.build_kill_js_human("James", 30, True, teammate="Olivia", target_name="Steve")
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], players={
        "Steve": {"pos": [0, 0, 6]}, "Noah": {"pos": [0, 0, -15]}})   # 背中の後ろでも見通しが通れば目撃者
    assert res["attack"] == [] and any("witnesses: Noah" in c for c in res["console"])


def test_js_ignores_witness_behind_wall_and_invisible_ghost(tmp_path):
    code = hv.build_kill_js_human("James", 30, True, teammate="Olivia", target_name="Steve")
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], walls=[[3, 4]], players={
        "Steve": {"pos": [0, 0, 6]}, "Noah": {"pos": [10, 0, 0]}, "Jason": {"pos": [-2, 0, 2], "invisible": True}})
    assert res["attack"] == ["Steve", "Steve"]


def test_js_does_not_chase_through_walls_without_memory(tmp_path):
    code = hv.build_kill_js_human("James", 30, True, target_name="Steve")   # Steve を最近見ていない
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], walls=[[3, 4]], players={"Steve": {"pos": [10, 0, 0]}})
    assert res["goto"] == [] and res["attack"] == []
    assert any("not in sight" in c for c in res["console"])


def test_js_goes_to_last_seen_position_then_reacquires(tmp_path):
    hv._builders["James"] = builder(players=[P("Steve", (20.0, 0.0, 0.0), 900)])
    code = hv.build_kill_js_human("James", 30, False, target_name="Steve")   # 尾行だけ
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], walls=[[3, 4]], players={"Steve": {"pos": [40, 0, 0]}},
                 after_goto={"Steve": [22, 0, 3]})
    assert res["goto"] == [[20, 0, 0]]          # 壁の向こうの本当の位置（40）ではなく、最後に見た位置へ
    assert res["attack"] == []


def test_js_behind_target_is_not_seen_from_afar_but_reacquired_up_close(tmp_path):
    code = hv.build_kill_js_human("James", 30, True, target_name="Steve")
    # 南（+z）を向いていて、Steve は真後ろ（北）15 ブロック：向きの外なので見えず、最近見てもいないので追わない
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], yaw=SOUTH, players={"Steve": {"pos": [0, 0, -15]}})
    assert res["goto"] == []
    # 北を向いていれば（yaw 0）、同じ Steve が見える
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], yaw=0, players={"Steve": {"pos": [0, 0, -15]}})
    assert res["goto"] and res["attack"] == ["Steve", "Steve"]
    # 西（-x、yaw π/2）を向いていて、東（+x）15 ブロックは見えない。yaw が -3π/2 のように範囲の外でも同じ
    for yaw in (math.pi / 2, -1.5 * math.pi):
        res = run_js(tmp_path, code, name="James", me=[0, 0, 0], yaw=yaw, players={"Steve": {"pos": [15, 0, 0]}})
        assert res["goto"] == []
    # 真後ろ 3 ブロックなら、振り向いて見つけられる
    res = run_js(tmp_path, code, name="James", me=[0, 0, 0], yaw=SOUTH, players={"Steve": {"pos": [0, 0, -3]}})
    assert res["attack"] == ["Steve", "Steve"]


# ── エージェントが送る JS の bot のすり替え ────────────────────────────

_WRAP_HARNESS = r"""
const fs = require('fs');
const sc = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
class Vec3 {
  constructor(x, y, z) { this.x = x; this.y = y; this.z = z; }
  offset(dx, dy, dz) { return new Vec3(this.x + dx, this.y + dy, this.z + dz); }
  distanceTo(o) { return Math.hypot(this.x - o.x, this.y - o.y, this.z - o.z); }
}
class GoalNear { constructor(x, y, z, r) { this.x = x; this.y = y; this.z = z; this.r = r; } }
const out = { goto: [], log: [] };
const ents = {}, players = {};
let id = 1;
for (const [n, p] of Object.entries(sc.players)) {
  const e = { type: 'player', username: n, name: 'player', position: new Vec3(...p.pos), metadata: [p.invisible ? 0x20 : 0] };
  ents[id++] = e; players[n] = { username: n, ping: 1, entity: e };
}
for (const c of sc.corpses || []) ents[id++] = { type: 'object', name: 'armor_stand', position: new Vec3(...c), metadata: [] };
ents[id++] = { type: 'object', name: 'item', position: new Vec3(50, 0, 50), metadata: [] };
const me = { username: 'James', type: 'player', position: new Vec3(0, 0, 0), yaw: sc.yaw ?? Math.PI };
players['James'] = { username: 'James', entity: me };
const walls = sc.walls || [];
const bot = {
  username: 'James', entity: me, players, entities: ents,
  nearestEntity(f) {
    let best = null, bd = Infinity;
    for (const e of Object.values(this.entities)) {
      if (e === me || (f && !f(e))) continue;
      const d = e.position.distanceTo(me.position);
      if (d < bd) { best = e; bd = d; }
    }
    return best;
  },
  world: { raycast: (from, dir, range) => {
    const to = from.offset(dir.x * range, dir.y * range, dir.z * range);
    for (const [a, b] of walls) if ((from.x < a && to.x > b) || (from.x > b && to.x < a)) return { name: 'stone' };
    return null;
  } },
  pathfinder: { goto: async (g) => out.goto.push([g.x, g.y, g.z]) },
  waitForTicks: async () => {},
};
console.log = (...a) => out.log.push(a.join(' '));
(async () => {
  try { await eval("(async () =>{" + "\n" + sc.code + "\n" + "})()"); }
  catch (e) { out.error = String(e); }
  process.stdout.write(JSON.stringify(out));
})();
"""


def run_wrapped(tmp_path, code, **sc):
    if shutil.which("node") is None:
        pytest.skip("node がない")
    (tmp_path / "w.js").write_text(_WRAP_HARNESS, encoding="utf-8")
    (tmp_path / "w.json").write_text(json.dumps(dict(sc, code=hv.wrap_agent_js(code))), encoding="utf-8")
    res = subprocess.run(["node", str(tmp_path / "w.js"), str(tmp_path / "w.json")], capture_output=True, text=True,
                         timeout=30)
    out = json.loads(res.stdout)
    assert "error" not in out, out
    return out


# 公式の codegen のプロンプトの例そのもの（壁越しに Jason の今の位置を読む）
CODEGEN_EXAMPLE = """
async function navigateToPlayer(bot) {
  const target = bot.nearestEntity(
    e => e.type === 'player' && e.username === 'Jason'
      && e.position.distanceTo(bot.entity.position) < 120
  );
  if (target) {
    await bot.pathfinder.goto(new GoalNear(target.position.x, target.position.y, target.position.z, 3));
  } else {
    await bot.pathfinder.goto(new GoalNear(90, 0, 60, 1));
  }
}
await navigateToPlayer(bot);
"""


def test_wrapped_codegen_cannot_find_players_behind_walls(tmp_path):
    out = run_wrapped(tmp_path, CODEGEN_EXAMPLE, walls=[[3, 4]], players={"Jason": {"pos": [30, 0, 0]}})
    assert out["goto"] == [[90, 0, 60]]                       # 壁の向こうの Jason は見つからない
    out = run_wrapped(tmp_path, CODEGEN_EXAMPLE, players={"Jason": {"pos": [0, 0, 30]}})
    assert out["goto"] == [[0, 0, 30]]                        # 正面（南）で見通しが通れば見つかる
    out = run_wrapped(tmp_path, CODEGEN_EXAMPLE, players={"Jason": {"pos": [0, 0, -30]}})
    assert out["goto"] == [[90, 0, 60]]                       # 真後ろ 30 ブロックは見えない
    out = run_wrapped(tmp_path, CODEGEN_EXAMPLE, players={"Jason": {"pos": [0, 0, -5]}})
    assert out["goto"] == [[0, 0, -5]]                        # 真後ろでも 10 ブロック以内なら振り向けば見える


def test_wrapped_players_entities_and_corpses(tmp_path):
    code = """
const list = Object.keys(bot.players).map(n => n + ':' + (bot.players[n].entity ? 'seen' : 'hidden'));
console.log(list.sort().join(','));
console.log(Object.values(bot.entities).map(e => e.name === 'armor_stand' ? 'corpse' : (e.username || e.name)).sort().join(','));
console.log(bot.username + ' ' + typeof bot.pathfinder.goto);
"""
    out = run_wrapped(tmp_path, code, walls=[[3, 4]], corpses=[[0, 0, 6], [20, 0, 0]], players={
        "Steve": {"pos": [0, 0, 8]}, "Noah": {"pos": [20, 0, 1]}, "Ethan": {"pos": [1, 0, 3], "invisible": True}})
    assert out["log"][0] == "Ethan:hidden,James:seen,Noah:hidden,Steve:seen"
    assert out["log"][1] == "Steve,corpse,item"               # 壁の向こうの Noah と死体、透明な Ethan は出ない
    assert out["log"][2] == "James function"                  # ほかの機能はそのまま


def test_wrap_skips_own_kill_js_and_empty_code(tmp_path):
    kill = hv.build_kill_js_human("James", 30, True, target_name="Steve")
    assert hv.wrap_agent_js(kill) == kill and hv.wrap_agent_js("") == "" and hv.wrap_agent_js("  ") == "  "
    once = hv.wrap_agent_js("await bot.waitForTicks(1);")
    assert hv.wrap_agent_js(once) == once                     # 二重に包まない


def test_wrap_skips_report_js():
    from mineland.aria import report_fix
    js = report_fix.build_report_js_fixed((1.0, 63.5, 2.0))
    assert hv.wrap_agent_js(js) == js                         # 通報の JS は本物の bot で動かす


def test_install_wraps_run_and_raises_stalk_distance():
    class Act:
        def __init__(self, code):
            self.code = code

    agent = NS(bot_name="James", state_builder=builder(), kill_module=NS(stalk_giveup_distance=10.0),
               run=lambda *a, **k: Act("await bot.waitForTicks(1);"))

    class Adapter:
        build_kill_js = staticmethod(lambda *a, **k: "")

    hv.install([agent], hv.HumanViewConfig(), adapter_cls=Adapter)
    assert hv._WRAP_MARK in agent.run().code and agent.kill_module.stalk_giveup_distance == 40.0
    hv.install([agent], adapter_cls=Adapter)                   # 2回呼んでも二重に包まない
    assert agent.run().code.count(hv._WRAP_MARK) == 1


# ── LLM に見せる記憶と、探索の codegen に渡す座標 ─────────────────────────

def mem_builder(own=(80.0, 0.0, 58.0), visible=()):
    sb = builder(tick=2000, own=own, name="Olivia", players=[
        P("Michael", (82.0, 0.0, 60.0), 1150),    # Weapons、850 tick 前
        P("Steve", (100.0, 0.0, 80.0), 1900),     # Cafeteria、100 tick 前
        P("Noah", (95.0, 0.0, 56.0), 2000),       # 今見えている
        P("Ethan", None, -1),
    ])
    sb._current_visible = [{"name": n, "distance": 15.0} for n in visible]
    return sb


SUMMARY = ("Own position: (80.0, 0.0, 58.0) [Weapons]\nAlive players:\n"
           "  Michael: (82.0, 0.0, 60.0)  (850t ago)\n  Steve: (100.0, 0.0, 80.0)  (100t ago)\n"
           "  Noah: (95.0, 0.0, 56.0)  (0t ago)\n  Ethan: unknown  (never seen)\nRecent chat:\n  (none)")


def test_player_lines_follow_how_old_the_memory_is():
    sb = mem_builder(own=(120.0, 0.0, 80.0), visible=["Noah"])
    out = hv.rewrite_player_lines(SUMMARY, sb)
    assert "  Michael: last seen 850t ago in Weapons  (current position unknown)" in out
    assert "(82.0" not in out                                   # 古い座標は見せない
    assert "  Steve: last seen 100t ago at (100.0, 0.0, 80.0) [Cafeteria]  (may have moved)" in out
    assert "  Noah: (95.0, 0.0, 56.0) [O2]  (in sight now, dist=15)" in out
    assert "  Ethan: never seen" in out
    assert out.startswith("Own position") and out.endswith("Recent chat:\n  (none)")


def test_memory_is_gone_when_standing_on_the_spot_without_seeing_them():
    sb = mem_builder(own=(83.0, 0.0, 59.0))                    # Michael を最後に見た場所に立っている
    sb.players["Michael"].last_seen_tick = 1950                 # 最近でも
    assert hv.memory_of(sb, "Michael")["kind"] == "gone"
    assert "not there anymore" in hv.player_line(sb, "Michael")
    assert hv.nearest_recent(sb, 600) != "Michael"              # キルの相手にも選ばない
    hv._builders["Olivia"] = sb
    assert hv.last_seen("Olivia", "Michael") is None
    sb._current_visible = [{"name": "Michael", "distance": 2.0}]
    assert hv.memory_of(sb, "Michael")["kind"] == "now"


def test_codegen_hint_gives_coordinates_from_memory():
    sb = mem_builder(own=(120.0, 0.0, 80.0))
    assert "GoalNear(100.0, 0.0, 80.0, 2)" in hv.codegen_hint(sb, "Steve")
    old = hv.codegen_hint(sb, "Michael")
    assert "unknown" in old and "GoalNear(82.0, 0.0, 60.0, 3)" in old
    assert "different room" in hv.codegen_hint(sb, "Ethan")
    w = hv.codegen_hint(sb, "wander")
    assert w == hv.CODEGEN_RULE and "Do NOT look players up" in w


def test_install_wraps_summary_and_move_codegen():
    sb = mem_builder(own=(120.0, 0.0, 80.0))
    sb.summarize_for_context = lambda module_name, **k: SUMMARY
    seen = {}

    def gen(plan, obs="", **k):
        seen["plan"] = plan
        return "ACTION"
    agent = NS(bot_name="Olivia", state_builder=sb, move_module=NS(_codegen=NS(generate=gen)),
               run=lambda *a, **k: NS(code=""))
    hv.install([agent], adapter_cls=type("A", (), {"build_kill_js": staticmethod(lambda *a, **k: "")}))
    assert "(current position unknown)" in sb.summarize_for_context("move")
    assert agent.move_module._codegen.generate("Navigate toward 'Steve' safely. reason", "ctx") == "ACTION"
    assert seen["plan"].startswith("Navigate toward 'Steve' safely. reason\n\nHUMAN-VIEW RULE")
    assert "GoalNear(100.0, 0.0, 80.0, 2)" in seen["plan"]
    hv.install([agent], adapter_cls=type("A", (), {"build_kill_js": staticmethod(lambda *a, **k: "")}))
    agent.move_module._codegen.generate("Navigate toward 'Steve' safely.")
    assert seen["plan"].count("HUMAN-VIEW RULE") == 1          # 2回呼んでも二重に包まない
