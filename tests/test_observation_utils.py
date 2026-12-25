"""直した observation_utils.js（mineland/sim/mineflayer/）の in_sight を、node で偽物の bot を使って確かめる"""

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "mineland" / "sim" / "mineflayer" / "observation_utils.js"

_HARNESS = r"""
const Module = require('module');
class Vec3 {
  constructor(x, y, z) { this.x = x; this.y = y; this.z = z; }
  offset(dx, dy, dz) { return new Vec3(this.x + dx, this.y + dy, this.z + dz); }
  distanceTo(o) { return Math.hypot(this.x - o.x, this.y - o.y, this.z - o.z); }
}
const stubs = { 'prismarine-viewer-colalab': { viewer: {} }, './viewer_manager': function () {}, 'vec3': { Vec3 } };
const origLoad = Module._load;
Module._load = function (req, parent, isMain) { return req in stubs ? stubs[req] : origLoad.apply(this, arguments); };
const OU = require(process.argv[2]);
const sc = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
// 壁：[x0, x1, z0, z1, y0, y1] の箱。線分をこまかく区切って、箱に入る点があればさえぎられたとみなす
const blocked = (from, dir, range) => {
  for (let t = 0; t <= range; t += 0.05) {
    const p = from.offset(dir.x * t, dir.y * t, dir.z * t);
    for (const [x0, x1, z0, z1, y0, y1] of sc.walls || []) {
      if (p.x >= x0 && p.x <= x1 && p.z >= z0 && p.z <= z1 && p.y >= y0 && p.y <= y1) return { name: 'stone' };
    }
  }
  return null;
};
const entities = {};
sc.entities.forEach((e, i) => {
  entities[i] = e.kind === 'player'
    ? { type: 'player', username: e.name, name: 'player', position: new Vec3(...e.pos), metadata: [] }
    : { type: 'object', name: 'armor_stand', position: new Vec3(...e.pos), metadata: [] };
});
const bot = {
  username: 'Michael', entities,
  entity: { position: new Vec3(...sc.me), yaw: sc.yaw },
  world: sc.no_world ? null : { raycast: sc.throws ? () => { throw new Error('unloaded'); } : blocked },
};
process.stdout.write(JSON.stringify(OU.getTargetEntities(bot).map(e => ({ name: e.name, in_sight: e.in_sight, sight: e.sight }))));
"""


def run(tmp_path, **sc):
    if shutil.which("node") is None:
        pytest.skip("node がない")
    (tmp_path / "h.js").write_text(_HARNESS, encoding="utf-8")
    (tmp_path / "s.json").write_text(json.dumps(sc), encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "h.js"), str(JS), str(tmp_path / "s.json")],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return {e["name"]: e for e in json.loads(out.stdout)}


EAST = -math.pi / 2   # mineflayer の yaw：0 は北（-z）、π/2 は西（-x）、-π/2 は東（+x）、π は南（+z）


def test_facing_direction_follows_mineflayer(tmp_path):
    ents = [{"kind": "player", "name": "N", "pos": [0, 65, -10]}, {"kind": "player", "name": "S", "pos": [0, 65, 10]},
            {"kind": "player", "name": "E", "pos": [10, 65, 0]}]
    r = run(tmp_path, me=[0, 65, 0], yaw=0, entities=ents)              # 北を向いている
    assert r["N"]["in_sight"] and r["S"]["sight"] == "fov" and r["E"]["sight"] == "fov"
    r = run(tmp_path, me=[0, 65, 0], yaw=math.pi, entities=ents)        # 南
    assert r["S"]["in_sight"] and r["N"]["sight"] == "fov"
    r = run(tmp_path, me=[0, 65, 0], yaw=EAST - 2 * math.pi, entities=ents)   # 東（範囲の外の値でも同じ）
    assert r["E"]["in_sight"] and not r["N"]["in_sight"]


def test_corpse_in_floor_is_aimed_at_body_height(tmp_path):
    # 先日の試合の形：死体（armor_stand）は床（y=65）より 1.5 下。死体の手前に、床から 0.3 の高さまで
    # 隙間のある壁を置く。公式の狙う点（床の表面 y=65.0）への線はこの隙間を抜けるが、体の高さ（y=65.5）への線は壁に当たる
    walls = [[105.5, 106, 55, 66, 65.3, 68]]
    ents = [{"kind": "armor_stand", "pos": [106.5, 63.5, 60.9]}, {"kind": "player", "name": "Olivia", "pos": [106.5, 65, 63.6]}]
    r = run(tmp_path, me=[98.5, 65, 60.3], yaw=EAST, walls=walls, entities=ents)
    assert r["armor_stand"]["sight"] == "blocked" and r["Olivia"]["sight"] == "blocked"
    r = run(tmp_path, me=[98.5, 65, 60.3], yaw=EAST, entities=ents)     # 壁がなければ見える
    assert r["armor_stand"]["in_sight"] and r["Olivia"]["in_sight"]


def test_raycast_error_means_not_seen(tmp_path):
    ents = [{"kind": "armor_stand", "pos": [106.5, 63.5, 60.9]}]
    assert run(tmp_path, me=[98.5, 65, 60.3], yaw=EAST, throws=True, entities=ents)["armor_stand"]["sight"] == "error"
    assert run(tmp_path, me=[98.5, 65, 60.3], yaw=EAST, no_world=True, entities=ents)["armor_stand"]["sight"] == "error"


def test_corpse_behind_within_report_range_is_seen(tmp_path):
    # game3 の Martin：背中側、水平 1.5 の死体に 250 tick 気づかなかった。4 以内なら向きを問わない（見通しは確かめる）
    me = [0.5, 65, 0]                                                   # 北を向いて、南に死体
    near = run(tmp_path, me=me, yaw=0, entities=[{"kind": "armor_stand", "pos": [0.5, 63.5, 1.5]},
                                                 {"kind": "player", "name": "S", "pos": [0.5, 65, 2.5]}])
    assert near["armor_stand"]["in_sight"] and near["S"]["sight"] == "fov"     # 人は今までどおり
    far = run(tmp_path, me=me, yaw=0, entities=[{"kind": "armor_stand", "pos": [0.5, 63.5, 6.5]}])
    assert far["armor_stand"]["sight"] == "fov"
    wall = run(tmp_path, me=me, yaw=0, walls=[[-5, 5, 0.8, 1.0, 64, 70]],
               entities=[{"kind": "armor_stand", "pos": [0.5, 63.5, 1.5]}])
    assert wall["armor_stand"]["sight"] == "blocked"
