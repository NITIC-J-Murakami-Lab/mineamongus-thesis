"""実験の条件（mineland/aria/conditions.py）のテスト"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import conditions as cd  # noqa: E402


def fresh():
    # スクリプトの argparse の既定値
    return NS(official_task_bugs=False, official_report=False, official_sight=False, no_near_corpse=False, official_surveillance=False, official_attack_ready=False,
              official_fake_task=False, official_fake_list=False, human_view=False, no_glance=False, official_progress=False, no_map_hint=False, no_room_memory=False, no_kill_memory=False, no_kill_witness=False, official_flee=False, kill_style="hunt",
              no_shadow=False, kill_escape=True, official_kill_flow=False, official_explore=False,
              no_follow_watch=False)


def groups_on(rows):
    return {g: [r["dest"] for r in rows if r["group"] == g and cd.on(r)] for g in "①②③"}


@pytest.mark.parametrize("cond,want", [
    ("official", (0, 0, 0)), ("fixed", (7, 0, 0)), ("parity", (7, 11, 0)), ("full", (7, 11, 5))])
def test_each_condition_turns_on_its_groups(cond, want):
    a = fresh()
    rows = cd.apply(a, cond, [])
    g = groups_on(rows)
    assert (len(g["①"]), len(g["②"]), len(g["③"])) == want
    assert not any(r["overridden"] for r in rows)


def test_parity_values():
    a = fresh()
    cd.apply(a, "parity", [])
    assert a.human_view is True and a.kill_style == "hunt" and a.no_shadow is True and a.kill_escape is False and a.no_follow_watch is True
    assert a.official_report is False and a.no_glance is False and a.official_progress is False and a.no_map_hint is False and a.no_room_memory is False


def test_explicit_flags_win_and_are_reported():
    a = fresh()
    a.human_view = True                                    # コマンドに --human-view があった
    rows = cd.apply(a, "official", ["--model", "x", "--human-view", "--kill-style=hunt"])
    assert a.human_view is True and a.official_report is True
    over = [r["dest"] for r in rows if r["overridden"]]
    assert over == ["human_view", "kill_style"]
    text = cd.render("official", rows)
    assert text.count("← コマンドのオプションで条件と違う値にした") == 2


def test_explicit_flag_with_same_value_is_not_overridden():
    a = fresh()
    a.human_view = True
    rows = cd.apply(a, "parity", ["--human-view"])
    assert not any(r["overridden"] for r in rows)


def test_unknown_condition():
    with pytest.raises(ValueError):
        cd.apply(fresh(), "paper", [])


def test_save(tmp_path):
    a = fresh()
    rows = cd.apply(a, "full", [])
    cd.save(tmp_path / "system" / "condition.json", "full", rows, ["--condition", "full"])
    data = json.loads((tmp_path / "system" / "condition.json").read_text(encoding="utf-8"))
    assert data["condition"] == "full" and data["argv"] == ["--condition", "full"]
    assert all(it["on"] for it in data["items"])
