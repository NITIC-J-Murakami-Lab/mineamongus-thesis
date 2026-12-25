import os
import re
from pathlib import Path

import pytest

from mineland.aria import roles, crew_tasks

CHARACTERS = [
    {"name": "James",   "role": "imposter", "color": "Red",        "teammate": "Olivia"},
    {"name": "Steve",   "role": "crewmate", "color": "Blue"},
    {"name": "Jason",   "role": "crewmate", "color": "Green"},
    {"name": "Michael", "role": "crewmate", "color": "Yellow"},
    {"name": "Olivia",  "role": "imposter", "color": "Pink",       "teammate": "James"},
    {"name": "Noah",    "role": "crewmate", "color": "White"},
    {"name": "Ethan",   "role": "crewmate", "color": "Light Blue"},
    {"name": "Martin",  "role": "crewmate", "color": "Black"},
]

PM_DIR = Path("/home/user/junseokim0103/lies-we-can-see/scripts/personal_messages/amongus_2_imposter_6_crewmates")
needs_pm = pytest.mark.skipif(not PM_DIR.exists(), reason="公式の personal message がない")


def load(name):
    p = PM_DIR / f"{name}.txt"
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


def with_roles(imps):
    out = []
    for c in CHARACTERS:
        d = {k: v for k, v in c.items() if k != "teammate"}
        d["role"] = "imposter" if c["name"] in imps else "crewmate"
        if c["name"] in imps:
            d["teammate"] = [n for n in imps if n != c["name"]][0]
        out.append(d)
    return out


def test_draw_keeps_names_colors_and_order():
    got = roles.draw(CHARACTERS, seed=1)
    assert [c["name"] for c in got] == [c["name"] for c in CHARACTERS]
    assert [c["color"] for c in got] == [c["color"] for c in CHARACTERS]
    imps = roles.imposters(got)
    assert len(imps) == 2
    for c in got:
        if c["role"] == "imposter":
            assert c["teammate"] in imps and c["teammate"] != c["name"]
        else:
            assert "teammate" not in c


def test_draw_same_seed_same_roles_and_varies():
    assert roles.draw(CHARACTERS, seed=5) == roles.draw(CHARACTERS, seed=5)
    seen = {tuple(roles.imposters(roles.draw(CHARACTERS, seed=s))) for s in range(200)}
    assert len(seen) > 20                       # 28 通りのほとんどが出る
    names = {n for pair in seen for n in pair}
    assert names == {c["name"] for c in CHARACTERS}


@needs_pm
def test_official_roles_keep_official_messages():
    msgs = roles.personal_messages(CHARACTERS, load)
    for c in CHARACTERS:
        assert msgs[c["name"]] == load(c["name"])


@needs_pm
def test_imposter_message_for_new_imposters():
    chars = with_roles(["Steve", "Olivia"])
    msgs = roles.personal_messages(chars, load)
    s = msgs["Steve"]
    assert s.startswith("[Assigned Role]\nImposter")
    assert "- Your name is Steve" in s and "- Your color is Blue" in s
    assert "Your teammate imposter is Olivia." in s
    assert "(James, Jason, Michael, Noah, Ethan, Martin) are Crewmates" in s
    assert "James" not in s.replace("(James, Jason", "")      # 型の名前が残っていない
    o = msgs["Olivia"]
    assert "Your teammate imposter is Steve." in o and "- Your name is Olivia" in o and "Pink" in o
    assert "Do NOT reveal that Steve is also an imposter" in o
    assert "All mission locations:" in o                      # 偽タスクの欄は fake_task が書き換える


@needs_pm
def test_crew_message_for_former_imposter_and_tasks():
    chars = with_roles(["Steve", "Noah"])
    msgs = roles.personal_messages(chars, load)
    j = msgs["James"]
    assert j.startswith("[Assigned Role]\nCrewmate")
    assert "- Your name is James" in j and "- Your color is Red" in j and "Steve" not in j
    assert msgs["Jason"] == load("Jason")                     # クルーのままの人は公式のファイル
    official = roles.official_missions(load, [c["name"] for c in CHARACTERS])
    assert official["Steve"] == [1, 9, 17] and "James" not in official
    tasks = roles.official_tasks(chars, official)
    assert set(tasks) == {"James", "Jason", "Michael", "Olivia", "Ethan", "Martin"}
    assert tasks["Jason"] == official["Jason"]
    assert sorted(map(tuple, tasks.values())) == sorted(
        tuple(official[n]) for n in ["Steve", "Jason", "Michael", "Noah", "Ethan", "Martin"])
    locs = __import__("mineland.aria.fake_task", fromlist=["x"]).parse_locations(load("James"))
    jm = crew_tasks.personal_message(j, tasks["James"], locs)
    assert f"- Your missions are: {', '.join(map(str, tasks['James']))}" in jm


def test_patch_assign(tmp_path):
    f = tmp_path / "assign.mcfunction"
    body = ("# header\nscoreboard players set @a role 0\n# 임포스터 2명 고정 배정 (James + Olivia)\n\n"
            "tag James add Imposter\ntag Olivia add Imposter\n"
            "execute as @a[tag=Imposter] run scoreboard players set @s atk_cd 600\n")
    f.write_text(body, encoding="utf-8")
    hits = roles.patch_assign(f, with_roles(["Noah", "Steve"]))
    assert hits == {"imposter": 2, "crew_by_name": 0}
    text = f.read_text(encoding="utf-8")
    assert "tag Steve add Imposter\ntag Noah add Imposter\n" in text
    assert "atk_cd 600" in text
    assert (tmp_path / "assign.mcfunction.orig").read_text(encoding="utf-8") == body
    roles.patch_assign(f, CHARACTERS)                           # --fixed-roles で元に戻る
    assert f.read_text(encoding="utf-8") == body


def test_patch_assign_warns_on_crew_by_name(tmp_path):
    f = tmp_path / "assign.mcfunction"
    f.write_text("tag James add Imposter\ntag Olivia add Imposter\ntag Steve add crew\n", encoding="utf-8")
    assert roles.patch_assign(f, CHARACTERS)["crew_by_name"] == 1
