"""人間がまざって遊ぶ（mineland/aria/human_play.py）のテスト"""

import gzip
import json
import struct

from mineland.aria import batch, human_play as hp
from test_batch import make_game

CHARS = [
    {"name": "James", "role": "imposter", "color": "Red", "teammate": "Olivia"},
    {"name": "Steve", "role": "crewmate", "color": "Blue"},
    {"name": "Jason", "role": "crewmate", "color": "Green"},
    {"name": "Olivia", "role": "imposter", "color": "Pink", "teammate": "James"},
]


def test_check_name():
    names = [c["name"] for c in CHARS]
    assert hp.check_name("nayu_2", "Steve", names) is None
    assert "使えない" in hp.check_name("ab", "Steve", names)
    assert "使えない" in hp.check_name("bad name", "Steve", names)
    assert "ボットの名前" in hp.check_name("James", "Steve", names)
    assert "いない" in hp.check_name("nayu_2", "Bob", names)


def test_force_role_swaps_with_someone():
    out = hp.force_role(CHARS, "Steve", "imposter", seed=1)
    roles = {c["name"]: c["role"] for c in out}
    assert roles["Steve"] == "imposter" and sum(r == "imposter" for r in roles.values()) == 2
    imps = [c for c in out if c["role"] == "imposter"]
    assert {c["teammate"] for c in imps} == {c["name"] for c in imps}       # 相棒を付け直す
    assert all("teammate" not in c for c in out if c["role"] == "crewmate")
    assert hp.force_role(CHARS, "Steve", "crewmate") == CHARS               # もうクルーなら変えない
    assert hp.force_role(CHARS, "Steve", "imposter", seed=1) == out         # seed で同じ結果


def test_swap_names():
    out = hp.swap_characters(hp.force_role(CHARS, "Steve", "imposter", seed=1), "Steve", "nayu_2")
    assert [c["name"] for c in out] == ["James", "nayu_2", "Jason", "Olivia"]
    mate = next(c for c in out if c["role"] == "imposter" and c["name"] != "nayu_2")
    assert mate["teammate"] == "nayu_2"
    assert hp.swap_keys({"Steve": 2, "James": 1}, "Steve", "nayu_2") == {"nayu_2": 2, "James": 1}
    assert hp.swap_text("Steve と Steven と xSteve と Steve.", "Steve", "nayu_2") == "nayu_2 と Steven と xSteve と nayu_2."


def test_patch_and_restore_datapack(tmp_path):
    f = tmp_path / "functions"
    (f / "missions").mkdir(parents=True)
    (f / "start.mcfunction").write_text("tp Steve 1 2 3\nscoreboard players set Steve player_id 2\n")
    (f / "assign.mcfunction").write_text("tag James add Imposter\ntag Steve add crew\n")
    (f / "tick.mcfunction").write_text("execute as @a run say hi\n")
    (f / "missions" / "give5.mcfunction.orig").write_text("give Steve x\n")
    changed = hp.patch_datapack(f, "Steve", "nayu_2")
    assert changed == ["assign.mcfunction", "start.mcfunction"]
    assert (f / "start.mcfunction").read_text() == "tp nayu_2 1 2 3\nscoreboard players set nayu_2 player_id 2\n"
    assert (f / "missions" / "give5.mcfunction.orig").read_text() == "give Steve x\n"   # 控えには触らない
    # ほかの書き換え（役職のくじなど）は元の名前で済ませてから差し替えるので、次の試合の始めに戻す
    info = hp.restore_datapack(f)
    assert info["name"] == "nayu_2" and not (f / hp.MARKER).exists()
    assert (f / "start.mcfunction").read_text() == "tp Steve 1 2 3\nscoreboard players set Steve player_id 2\n"
    assert (f / "assign.mcfunction").read_text() == "tag James add Imposter\ntag Steve add crew\n"
    assert hp.restore_datapack(f) is None
    # 2 回続けて差し替えても、前の差し替えを戻してからやる
    hp.patch_datapack(f, "Steve", "aaa")
    hp.patch_datapack(f, "Steve", "bbb")
    assert "bbb" in (f / "start.mcfunction").read_text() and "aaa" not in (f / "start.mcfunction").read_text()


def test_intro_and_tellraw():
    chars = hp.swap_characters(hp.force_role(CHARS, "Steve", "imposter", seed=1), "Steve", "nayu_2")
    lines = hp.intro_lines("nayu_2", "Steve", chars, [3, 7], {3: "Reactor 1,2,3", 7: None}, fake=True)
    assert lines[0].startswith("あなたは nayu_2（Blue・Steve の枠）。役職は【インポスター】")
    assert "相方のインポスターは" in lines[1]
    assert "偽タスク（やるふり用）：3 番（Reactor 1,2,3）、7 番" in lines
    cmds = hp.tellraw_commands("nayu_2", lines)
    assert cmds[1].startswith("tellraw nayu_2 {") and json.loads(cmds[1].split(" ", 2)[2])["text"] == lines[0]
    crew = hp.intro_lines("Jason", "Jason", chars, [1], {})
    assert "【クルー】" in crew[0] and any(x.startswith("あなたのタスク：1 番") for x in crew)


def test_human_games_are_excluded(tmp_path):
    make_game(tmp_path / "g")
    p = tmp_path / "g" / "history" / "system" / "result.json"
    res = json.loads(p.read_text())
    res["human"] = {"name": "nayu_2", "slot": "Steve", "role": "crewmate"}
    p.write_text(json.dumps(res))
    r = batch.game_row(tmp_path / "g")
    assert r["human"] is True and r["excluded"] == "人間がまざった試合"


def _pack(tmp_path):
    f = tmp_path / "functions"
    (f / "missions").mkdir(parents=True)
    (f / "start.mcfunction").write_text("tp Steve 1 2 3\n")
    (f / "tick.mcfunction").write_text("function mypack:loop\n")
    (f / "cancel_mission.mcfunction").write_text("say Mission cancelled by @s (moved during mission)\n")
    (f / "imposter_win.mcfunction").write_text("say Imposter Win!\n")
    (f / "missions" / "finish_notice3.mcfunction").write_text(
        "tellraw @s {\"text\":\"Mission 3 Completed!\"}\nsay Mission 3 Completed by @s\n"
        "scoreboard objectives setdisplay list mission3\nscoreboard players set @s mission3 1\n")
    return f


def test_hide_leaks_keeps_the_text_bots_read():
    out = hp.hide_leaks("say Mission 3 Completed by @s\nscoreboard objectives setdisplay list mission3\n"
                        "say Imposter Win!\n", "nayu_2")
    lines = out.splitlines()
    assert lines[0].startswith("tellraw @a[name=!nayu_2] ")
    parts = json.loads(lines[0].split(" ", 2)[2])
    # ボットが受け取る文字列は say と同じ「[名前] Mission 3 Completed by 名前」
    text = "".join("Bob" if "selector" in p else p["text"] for p in parts)
    assert text == "[Bob] Mission 3 Completed by Bob"
    assert lines[1] == f"scoreboard objectives setdisplay {hp.LIST_SLOT} mission3"
    assert lines[2] == "say Imposter Win!"            # 誰かを明かさない say はそのまま
    # 中継に使っている色とぶつからない
    assert hp.HUD_COLOR not in ("dark_purple", "dark_aqua", "dark_green")
    assert hp.LIST_SLOT.rsplit(".", 1)[1] not in ("dark_purple", "dark_aqua", "dark_green", hp.HUD_COLOR)


def test_hud_functions_crew_and_imposter():
    crew = hp.hud_functions("nayu_2", "crewmate", [3, 12], {3: "Reactor", 12: "Upper Engine"})
    setup, hud = crew[hp.SETUP_FN].splitlines(), crew[hp.HUD_FN].splitlines()
    assert f"scoreboard objectives setdisplay sidebar.team.{hp.HUD_COLOR} {hp.HUD_OBJ}" in setup
    assert f"team join {hp.HUD_TEAM} nayu_2" in setup and f"team modify {hp.BOT_TEAM} nametagVisibility never" in setup
    assert f"scoreboard players set □12番:Upper_Engine {hp.HUD_OBJ} 12" in setup     # 空白は使えない
    assert f"bossbar set {hp.BAR} max 2" in setup and f"bossbar set {hp.BAR} players nayu_2" in setup
    assert any("if score nayu_2 mission3 matches 1.. run scoreboard players set ✔3番:Reactor" in x for x in hud)
    assert any(x.startswith(f"execute store result bossbar {hp.BAR} value") for x in hud)
    assert all(len(x.split()[3]) <= 40 for x in setup if x.startswith("scoreboard players set "))
    imp = hp.hud_functions("nayu_2", "imposter", [5], {5: None}, teammate="Olivia")
    assert "bossbar" not in imp[hp.SETUP_FN] + imp[hp.HUD_FN]                      # インポスターはバーを出さない
    assert f"scoreboard players set ・5番 {hp.HUD_OBJ} 5" in imp[hp.SETUP_FN]
    assert f"scoreboard players set 相方:Olivia {hp.HUD_OBJ} 0" in imp[hp.SETUP_FN]
    assert "偽装用タスク" in imp[hp.SETUP_FN]


def test_patch_hud_and_restore(tmp_path):
    f = _pack(tmp_path)
    before = {p: p.read_text() for p in f.rglob("*.mcfunction")}
    hp.patch_datapack(f, "Steve", "nayu_2")
    out = hp.patch_hud(f, "nayu_2", "crewmate", [3], {3: "Reactor"})
    assert out == {"say": 2, "list": 1, "tick": 1, "map": 0}
    assert (f / "tick.mcfunction").read_text().endswith(f"function mypack:{hp.HUD_FN}\n")
    assert (f / f"{hp.HUD_FN}.mcfunction").exists() and (f / f"{hp.SETUP_FN}.mcfunction").exists()
    notice = (f / "missions" / "finish_notice3.mcfunction").read_text()
    assert "say " not in notice and "tellraw @a[name=!nayu_2]" in notice and "setdisplay list" not in notice
    assert (f / "start.mcfunction").read_text() == "tp nayu_2 1 2 3\n"
    assert (f / "imposter_win.mcfunction").read_text() == "say Imposter Win!\n"
    # 次の試合の始めに全部戻る（作った関数・控えも消える）
    info = hp.restore_datapack(f)
    assert info["name"] == "nayu_2"
    assert {p: p.read_text() for p in f.rglob("*.mcfunction")} == before
    assert not list(f.rglob("*" + hp.BAK)) and not (f / hp.MARKER).exists()


def test_restore_old_marker_without_backups(tmp_path):
    # 控えを残さなかった前の版の印（VM に残っているもの）も戻せる
    f = _pack(tmp_path)
    (f / "start.mcfunction").write_text("tp nayu_2 1 2 3\n")
    (f / hp.MARKER).write_text(json.dumps({"slot": "Steve", "name": "nayu_2", "files": ["start.mcfunction"]}))
    assert hp.restore_datapack(f)["name"] == "nayu_2"
    assert (f / "start.mcfunction").read_text() == "tp Steve 1 2 3\n"


def _read_nbt(raw: bytes):
    """テスト用の小さな NBT の読み手（地図に使う型だけ）"""
    b, i = gzip.decompress(raw), 0

    def take(n):
        nonlocal i
        i += n
        return b[i - n:i]

    def name():
        return take(struct.unpack(">H", take(2))[0]).decode()

    def payload(t):
        if t == 1:
            return take(1)[0]
        if t == 3:
            return struct.unpack(">i", take(4))[0]
        if t == 7:
            return take(struct.unpack(">i", take(4))[0])
        if t == 8:
            return name()
        if t == 9:
            et, n = take(1)[0], struct.unpack(">i", take(4))[0]
            return [payload(et) for _ in range(n)]
        if t == 10:
            d = {}
            while True:
                tt = take(1)[0]
                if tt == 0:
                    return d
                k = name()
                d[k] = payload(tt)
        raise AssertionError(t)

    assert take(1)[0] == 10
    name()
    return payload(10)


def test_map_dat_is_a_valid_empty_map():
    root = _read_nbt(hp.map_dat(103, 75))
    assert root["DataVersion"] == hp.MAP_DATA_VERSION
    d = root["data"]
    assert (d["xCenter"], d["zCenter"], d["scale"], d["locked"]) == (103, 75, 0, 0)
    assert d["dimension"] == "minecraft:overworld" and d["trackingPosition"] == 1
    assert len(d["colors"]) == 128 * 128 and d["banners"] == [] and d["frames"] == []


def test_map_covers_every_task_spot():
    # 公式のタスクの場所（James.txt の座標）は x 81〜127・z 35〜125。1 枚（中心 -64〜+63）に、まわり 8 ブロックの余裕で入る
    cx, cz = hp.MAP_CENTER
    assert cx - 64 <= 81 - 8 and 127 + 8 <= cx + 63 and cz - 64 <= 35 - 8 and 125 + 8 <= cz + 63


def test_room_rules_match_pos_to_room():
    from mineland.aria.recorder.rooms import pos_to_room
    for xi in range(7000, 14000, 37):
        for zi in range(1000, 13000, 41):
            x, z = xi / 100, zi / 100
            assert hp.room_of_scaled(xi, zi) == pos_to_room(x, z), (x, z)
    _, _, room = hp.map_room_lines("nayu_2")
    assert room.count("run title nayu_2 actionbar") == len(hp.ROOM_RULES) + 1
    assert "data get entity nayu_2 Pos[0] 100" in room


def test_map_item_and_swap_back():
    item = hp.map_item({3: (104.5, 118.2)})
    assert item.startswith(f"minecraft:filled_map{{map:{hp.MAP_ID},Decorations:[")
    assert f'{{id:"t3",type:{hp.RED_X}b,x:104.5d,z:118.2d' in item
    setup, hud, _ = hp.map_room_lines("nayu_2", {3: (104.5, 118.2)})
    assert f"item replace entity nayu_2 weapon.offhand with {item}" in setup
    # F で持ち替えた：印を付けてから、ホットバーへ左手のものを戻し、左手に地図を戻す（この順）
    i = hud.index('execute as nayu_2 if data entity @s Inventory[{Slot:4b,id:"minecraft:filled_map"}] run tag @s add mau_sw')
    assert hud[i + 1] == "execute as @a[name=nayu_2,tag=mau_sw] run item replace entity @s hotbar.4 from entity @s weapon.offhand"
    assert hud[i + 2].endswith(f"weapon.offhand with {item}") and hud[i + 3] == "tag nayu_2 remove mau_sw"
    assert any(x.startswith("execute as nayu_2 unless data entity @s Inventory[{Slot:-106b}]") for x in hud)


def test_patch_hud_puts_the_map_into_the_world_and_restore_removes_it(tmp_path):
    world = tmp_path / "amongus_2im"
    f = world / "datapacks" / "my_pack" / "data" / "mypack" / "functions"
    (f / "missions").mkdir(parents=True)
    (world / "level.dat").write_bytes(b"x")
    (f / "tick.mcfunction").write_text("function mypack:loop\n")
    hp.patch_datapack(f, "Steve", "nayu_2")
    out = hp.patch_hud(f, "nayu_2", "crewmate", [3], {3: "Reactor"}, spots={3: (104.5, 118.2)})
    dat = world / "data" / f"map_{hp.MAP_ID}.dat"
    assert out["map"] == 1 and dat.exists() and (f / f"{hp.ROOM_FN}.mcfunction").exists()
    hp.restore_datapack(f)
    assert not dat.exists() and not (f / f"{hp.ROOM_FN}.mcfunction").exists()
    assert (f / "tick.mcfunction").read_text() == "function mypack:loop\n"
