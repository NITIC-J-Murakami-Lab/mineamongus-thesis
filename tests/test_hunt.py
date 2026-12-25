"""狩りの JS（mineland/aria/hunt.py）のテスト。

JS は node で、偽物の bot を tick ごとに動かして確かめる（相手は決まった速さで歩き、bot は目標へ歩く）。"""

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
from mineland.aria import hunt  # noqa: E402

_SIM = r"""
const fs = require('fs');
const sc = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
class Vec3 {
  constructor(x, y, z) { this.x = x; this.y = y; this.z = z; }
  offset(dx, dy, dz) { return new Vec3(this.x + dx, this.y + dy, this.z + dz); }
  distanceTo(o) { return Math.hypot(this.x - o.x, this.y - o.y, this.z - o.z); }
  clone() { return new Vec3(this.x, this.y, this.z); }
}
class GoalNear { constructor(x, y, z, r) { this.kind = 'near'; this.x = x; this.y = y; this.z = z; this.r = r; } }
class GoalFollow { constructor(e, r) { this.kind = 'follow'; this.entity = e; this.r = r; } }
const log = { goals: [], attack: [], console: [], looks: 0, ticks: 0 };
const players = {};
for (const [n, p] of Object.entries(sc.players)) {
  players[n] = { entity: { username: n, position: new Vec3(...p.pos), metadata: [p.invisible ? 0x20 : 0],
                           vel: p.vel || [0, 0, 0] } };
}
const me = { position: new Vec3(...sc.me), yaw: sc.yaw ?? Math.PI };
const walls = sc.walls || [];
let goal = null;
const yawTo = (p) => Math.atan2(-(p.x - me.position.x), -(p.z - me.position.z));
const bot = {
  username: sc.name, entity: me, players,
  world: { raycast: (from, dir, range) => {
    const to = from.offset(dir.x * range, dir.y * range, dir.z * range);
    for (const [a, b] of walls) if ((from.x < a && to.x > b) || (from.x > b && to.x < a)) return { name: 'stone' };
    return null;
  } },
  pathfinder: { setGoal: (g) => {
    goal = g;
    if (g) log.goals.push(g.kind === 'follow' ? ['follow', g.entity.username, g.r]
                                              : ['near', +g.x.toFixed(1), +g.z.toFixed(1)]);
  } },
  waitForTicks: async (n) => {
    for (let i = 0; i < n; i++) {
      log.ticks++;
      for (const p of Object.values(players)) {
        const v = p.entity.vel;
        p.entity.position = p.entity.position.offset(v[0], v[1], v[2]);
      }
      if (sc.teleport_at && log.ticks === sc.teleport_at) me.position = new Vec3(100, 0, 100);
      if (!goal) continue;
      const gp = goal.kind === 'follow' ? goal.entity.position : new Vec3(goal.x, goal.y, goal.z);
      const d = me.position.distanceTo(gp);
      const stop = goal.kind === 'follow' ? goal.r : goal.r * 0.5;
      if (d <= stop) continue;
      const s = Math.min(0.3, d - stop);
      me.position = me.position.offset((gp.x - me.position.x) / d * s, 0, (gp.z - me.position.z) / d * s);
      me.yaw = yawTo(gp);
    }
  },
  look: async (yaw) => { me.yaw = yaw; log.looks++; },
  lookAt: async (p) => { me.yaw = yawTo(p); },
  attack: (e) => {
    log.attack.push(e.username);
    // データパックのまね：叩かれた人は（fall なら）スペクテイターになり、足元に死体が出る
    if ((sc.fall ?? true) && log.attack.length > (sc.miss_first || 0)) {
      players[e.username].gamemode = 3;
      players[e.username].entity.vel = [0, 0, 0];
      bot.entities[99] = { name: 'armor_stand', position: e.position.offset(0, -1.5, 0) };
    }
  },
  entities: {},
};
bot.pathfinder.goto = async (g) => { log.goto = [g.x, g.y, g.z]; me.position = new Vec3(g.x, g.y, g.z); };
const origLog = console.log;
console.log = (...a) => log.console.push(a.join(' '));
(async () => {
  await eval("(async () => {" + sc.code + "\n})()");
  console.log = origLog;
  log.out = JSON.parse(fs.readFileSync(sc.out, 'utf8'));
  process.stdout.write(JSON.stringify(log));
})().catch(e => { console.log = origLog; process.stdout.write(JSON.stringify({ error: String(e && e.stack || e) })); });
"""


@pytest.fixture(autouse=True)
def _reset(tmp_path):
    hv._cfg = hv.HumanViewConfig()
    hunt._cfg = hunt.HuntConfig(out_dir=str(tmp_path / "hunt"))
    yield


ESC = [(0, 0, 40), (30, 0, 0), (0, 0, -60)]


def sim(tmp_path, *, kill=True, last=None, **sc):
    if shutil.which("node") is None:
        pytest.skip("node がない")
    code = hunt.build_hunt_js("James", "Steve", last, kill, 7, teammate="Olivia", escape=ESC, escape_min=25)
    (tmp_path / "sim.js").write_text(_SIM, encoding="utf-8")
    sc = dict(sc, code=code, name="James", out=str(tmp_path / "hunt" / "James.json"))
    (tmp_path / "s.json").write_text(json.dumps(sc), encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "sim.js"), str(tmp_path / "s.json")],
                         capture_output=True, text=True, timeout=60)
    res = json.loads(out.stdout)
    assert "error" not in res, res
    return res


def test_follows_a_walking_target_and_kills_when_alone(tmp_path):
    # Steve は 12 ブロック南を、さらに南へ歩いている（毎 tick 0.15）。James は南向き
    r = sim(tmp_path, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 12], "vel": [0, 0, 0.15]}})
    assert r["attack"] == ["Steve"] and r["out"]["result"] == "killed" and r["out"]["seq"] == 7
    assert r["goals"][0] == ["follow", "Steve", 1] and r["looks"] == 1        # 1 回振り向いた
    assert any("[ARIA_SAY:James]" in c for c in r["console"])


def test_witness_behind_stops_without_killing_when_shadow_is_off(tmp_path):
    # Noah は James の真後ろ（北）8 ブロック。前を向いているうちは見えないが、振り向くと見える
    hunt._cfg.shadow = False
    r = sim(tmp_path, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 2]}, "Noah": {"pos": [0, 0, -8]},
                                              "Olivia": {"pos": [1, 0, 1]}})
    assert r["attack"] == [] and r["out"]["result"] == "witness"
    assert r["out"]["witnesses"] == ["Noah"] and r["out"]["behind"] == ["Noah"]   # 相方は数えない


def test_witness_starts_shadowing_at_a_distance(tmp_path):
    # 既定：目撃者がいたら JS を終えず、6 ブロックあけてついて行く。Noah がいる間はキルしない
    r = sim(tmp_path, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 2], "vel": [0, 0, 0.1]},
                                              "Noah": {"pos": [0, 0, -8], "vel": [0, 0, 0.1]},
                                              "Olivia": {"pos": [1, 0, 1]}})
    assert r["attack"] == [] and r["out"]["result"] == "timeout"
    assert r["out"]["shadow"] is True and r["out"]["witnesses"] == ["Noah"]
    assert ["follow", "Steve", 6.0] in r["goals"]
    assert any("shadowing" in c for c in r["console"])


def test_shadow_closes_in_and_kills_when_the_witness_leaves(tmp_path):
    # Noah は北へ歩き去る（毎 tick 0.4）。24 ブロックより離れたら一人とみなし、近づいて確かめてからキル
    r = sim(tmp_path, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 2]},
                                              "Noah": {"pos": [0, 0, -8], "vel": [0, 0, -0.4]}})
    assert r["attack"] == ["Steve"] and r["out"]["result"] == "killed"
    assert any("alone, closing in" in c for c in r["console"]) and r["looks"] == 2   # 目撃者で 1 回、キルの前に 1 回


def test_shadow_ends_as_lost_when_the_target_disappears(tmp_path):
    # 尾行中に Steve が壁の向こうへ消える → 最後に見えた位置へ急ぎ、見えなければ「見失った」（尾行していたと残す）
    r = sim(tmp_path, me=[0, 0, 0], yaw=-math.pi / 2, walls=[[9, 10]],
            players={"Steve": {"pos": [2, 0, 0], "vel": [0.25, 0, 0]}, "Noah": {"pos": [-8, 0, 0]}})
    assert r["out"]["result"] == "lost" and r["out"]["shadow"] is True and r["attack"] == []
    assert r["goals"][-1][0] == "near"


def test_people_behind_walls_or_far_or_ghosts_are_not_witnesses(tmp_path):
    r = sim(tmp_path, me=[0, 0, 0], walls=[[-6, -5]],
            players={"Steve": {"pos": [0, 0, 2]}, "Noah": {"pos": [-8, 0, -3]},      # 壁の向こう
                     "Ethan": {"pos": [0, 0, -30]}, "Jason": {"pos": [1, 0, -4], "invisible": True}})
    assert r["attack"] == ["Steve"] and r["out"]["result"] == "killed"


def test_switches_to_last_seen_spot_when_target_turns_a_corner(tmp_path):
    # Steve は東へ歩いて x=5 の壁の向こうへ消え、そのまま遠ざかる。見えなくなってからは本当の位置を追わない
    r = sim(tmp_path, me=[0, 0, 0], yaw=-math.pi / 2, walls=[[5, 6]],
            players={"Steve": {"pos": [3, 0, 0], "vel": [0.4, 0, 0]}})
    assert r["out"]["result"] == "lost" and r["attack"] == []
    kinds = [g[0] for g in r["goals"]]
    assert kinds[0] == "follow" and kinds[-1] == "near"
    near = [g for g in r["goals"] if g[0] == "near"][-1]
    assert near[1] < 7                                         # 壁の手前（最後に見えた位置）へ向かった


def test_follow_only_when_attack_is_not_ready_and_teleport_ends(tmp_path):
    r = sim(tmp_path, kill=False, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 2]}})
    assert r["attack"] == [] and r["out"]["result"] == "timeout" and r["looks"] == 0
    assert r["goals"][0] == ["follow", "Steve", 6.0] and r["out"]["shadow"] is True   # CT の間も距離をあける
    r = sim(tmp_path, me=[0, 0, 0], teleport_at=20, players={"Steve": {"pos": [0, 0, 30], "vel": [0, 0, 0.3]}})
    assert r["out"]["result"] == "teleported"


def test_recheck_is_skipped_within_valid_ticks(tmp_path):
    # 振り向いている間に Steve が離れる（毎 tick 0.5、4 tick で 3.5 ブロック先へ）→ 追いつき直して、確かめ直さずにキル
    r = sim(tmp_path, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 1.5], "vel": [0, 0, 0.25]}})
    assert r["out"]["result"] == "killed" and r["looks"] == 1


# ── kill_module.run の包み方 ──────────────────────────────────────────

class Mem:
    def __init__(self):
        self.entries = []

    def add_module_entry(self, m, e):
        self.entries.append((m, e))


def make_agent(tmp_path, ready=True, players=None, own=(0.0, 0.0, 0.0)):
    calls = []
    km = NS(teammate="Olivia", _current_target=None, _scan_phase=0)

    def orig(gs, sb, mem, verbose=False, target=None):
        calls.append(target)
        km._scan_phase = 1 if len(calls) % 2 else 0           # 2 回で VLM の確認が終わる
        return {"code": "SCAN", "metadata": {"action": "scan_behind"}}
    km.run = orig
    sb = NS(tick=1000, own_position=own, bot_name="James", teammate="Olivia", _current_visible=[],
            players=players or {"Steve": NS(name="Steve", position=(15.0, 0.0, 0.0), last_seen_tick=990, is_dead=False)},
            get_attack_ready=lambda: ready, get_tick=lambda: 1000, nearest_alive_player=lambda: "Steve")
    agent = NS(bot_name="James", role="imposter", kill_module=km, state_builder=sb)
    return agent, sb, calls


def write_out(rec):
    d = Path(hunt._cfg.out_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "James.json").write_text(json.dumps(rec), encoding="utf-8")


def test_wrapper_hunts_then_hands_witness_to_vlm_then_hunts_again(tmp_path):
    agent, sb, calls = make_agent(tmp_path)
    assert hunt.install([agent, NS(bot_name="Steve", role="crewmate", kill_module=NS(run=None))]) == ["James"]
    mem = Mem()
    res = agent.kill_module.run(None, sb, mem)
    assert res["metadata"] == {"action": "hunt", "target": "Steve"} and hunt.HUNT_MARK in res["code"]
    assert mem.entries[-1][1]["killable"] is True and agent.kill_module._current_target == "Steve"
    assert "new Vec3(15.00, 0.00, 0.00)" in res["code"]
    write_out({"seq": 1, "result": "witness", "target": "Steve", "witnesses": ["Noah"]})
    assert agent.kill_module.run(None, sb, mem)["code"] == "SCAN" and calls == ["Steve"]   # VLM の確認へ
    assert agent.kill_module.run(None, sb, mem)["code"] == "SCAN" and len(calls) == 2       # 確認の続き
    assert agent.kill_module.run(None, sb, mem)["metadata"]["action"] == "hunt"             # 終わったら狩りに戻る
    assert hv.wrap_agent_js(res["code"]) == res["code"]       # human_view の bot のすり替えはかけない


def test_wrapper_defers_when_lost_or_unknown_and_follows_when_not_ready(tmp_path):
    agent, sb, _ = make_agent(tmp_path)
    hunt.install([agent])
    mem = Mem()
    agent.kill_module.run(None, sb, mem)
    write_out({"seq": 1, "result": "lost", "target": "Steve"})
    assert agent.kill_module.run(None, sb, mem)["metadata"]["action"] == "kill_defer_far_target"
    sb.players["Steve"].last_seen_tick = 100                    # 900 tick 前：居場所がわからない
    assert agent.kill_module.run(None, sb, mem)["metadata"]["hunt"] == "old"
    agent2, sb2, _ = make_agent(tmp_path, ready=False)
    hunt.install([agent2])
    res = agent2.kill_module.run(None, sb2, mem)
    assert "const KILL = false" in res["code"] and mem.entries[-1][1]["killable"] is False
    write_out({"seq": 1, "result": "witness", "target": "Steve"})
    assert agent2.kill_module.run(None, sb2, mem)["metadata"]["action"] == "hunt"   # CT 中は VLM へ回さない


def test_kill_is_confirmed_then_escapes_away_from_the_body(tmp_path):
    r = sim(tmp_path, me=[0, 0, 0], players={"Steve": {"pos": [0, 0, 10]}})
    out = r["out"]
    assert out["result"] == "killed" and out["escaped"] is True
    # 現場（z≈9）から 25 以上離れた所のうち、今いる場所から一番近い (30, 0, 0)
    assert out["escape_to"] == [30, 0, 0] and r["goto"] == [30, 0, 0]
    assert abs(out["pos"][2] - 10) < 0.01


def test_hit_without_falling_is_retried_and_gives_up(tmp_path):
    r = sim(tmp_path, me=[0, 0, 0], miss_first=1, players={"Steve": {"pos": [0, 0, 2]}})
    assert r["attack"] == ["Steve", "Steve"] and r["out"]["result"] == "killed"     # 2 発目で倒れた
    assert any("hit but not fallen (1)" in c for c in r["console"])
    r = sim(tmp_path, me=[0, 0, 0], fall=False, players={"Steve": {"pos": [0, 0, 2]}})
    assert r["out"]["result"] == "missed" and len(r["attack"]) == 3
