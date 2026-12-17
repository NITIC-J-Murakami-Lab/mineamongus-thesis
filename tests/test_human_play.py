"""人間がまざって遊ぶ（mineland/aria/human_play.py）のテスト"""

import json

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
