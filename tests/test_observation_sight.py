"""observation_utils.js の見え方を、環境変数で公式と直した版に切り替えられるか（node で動かす）"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
JS = Path(__file__).resolve().parents[1] / "mineland" / "sim" / "mineflayer" / "observation_utils.js"

HARNESS = r"""
const Module = require('module');
class Vec3 { constructor(x,y,z){this.x=x;this.y=y;this.z=z}
  offset(a,b,c){return new Vec3(this.x+a,this.y+b,this.z+c)}
  distanceTo(o){return Math.hypot(this.x-o.x,this.y-o.y,this.z-o.z)} }
const orig = Module._load;
Module._load = function(req, ...rest) {
  if (req === 'prismarine-viewer-colalab') return {viewer: {}};
  if (req === './viewer_manager' || req.endsWith('viewer_manager')) return {};
  if (req === 'vec3') return {Vec3};
  return orig.call(this, req, ...rest);
};
const OU = require(process.argv[1]);
const bot = {
  username: 'Me',
  entity: {position: new Vec3(0, 64, 0), yaw: 0},     // mineflayer：yaw 0 は北（-z）を向く
  world: {raycast: () => null},
  entities: {
    1: {type: 'player', username: 'North', name: 'player', position: new Vec3(0, 64, -6), metadata: []},
    2: {type: 'player', username: 'South', name: 'player', position: new Vec3(0, 64, 6), metadata: []},
    3: {type: 'object', name: 'armor_stand', position: new Vec3(0, 62.5, 2), metadata: []},   // 南 2 ブロックの死体
    4: {type: 'object', name: 'armor_stand', position: new Vec3(0, 62.5, -2), metadata: []},  // 北 2 ブロックの死体
  },
};
const out = {};
for (const e of OU.getTargetEntities(bot)) out[e.name === 'armor_stand' ? (e.position.z > 0 ? 'corpseS' : 'corpseN') : e.name] = [e.in_sight, e.sight];
process.stdout.write(JSON.stringify(out));
"""


def sight(official, near):
    env = dict(os.environ, MINEAMONGUS_OFFICIAL_SIGHT="1" if official else "0",
               MINEAMONGUS_NEAR_CORPSE="1" if near else "0")
    r = subprocess.run([NODE, "-e", HARNESS, str(JS)], capture_output=True, text=True, env=env, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


needs_node = pytest.mark.skipif(NODE is None, reason="node がない")


@needs_node
def test_fixed_sees_the_way_it_faces():
    out = sight(official=False, near=False)
    assert out["North"][0] is True and out["South"] == [False, "fov"]
    assert out["corpseS"] == [False, "fov"] and out["corpseN"][0] is True


@needs_node
def test_official_has_north_and_south_swapped():
    out = sight(official=True, near=False)
    assert out["North"] == [False, "fov"] and out["South"][0] is True     # 公式の不具合のまま


@needs_node
def test_near_corpse_is_seen_behind_in_both_versions():
    assert sight(official=False, near=True)["corpseS"][0] is True     # 直した向き：南が背中側
    assert sight(official=True, near=False)["corpseN"] == [False, "fov"]   # 公式の向き：北が背中側
    assert sight(official=True, near=True)["corpseN"][0] is True
