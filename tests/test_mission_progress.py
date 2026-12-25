"""インポスターに見せるタスクの進み具合（mineland/aria/mission_progress.py）のテスト"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import mission_progress as mp  # noqa: E402


def crew(status):
    sb = NS(role="crewmate", mission_status=status)
    sb.pending_missions = lambda: [k for k, v in status.items() if v is not None and v != 1]
    return sb


def official_text(remaining, crew_n=6, per=3, exact=True):
    """公式の base.py が作る行（1 人 3 個の決め打ち）"""
    total = crew_n * per
    done = max(0, total - remaining)
    lines = ["Your position: (1, 65, 2)"]
    if exact:
        lines.append(f"Team total mission progress: {done}/{total} (all {crew_n} crewmates × {per} each)")
        if remaining <= 2:
            lines.append(f"Warning: only {remaining} missions left until crew wins.")
    else:
        lines.append("Crew mission progress: early stage")
    lines.append("Nearby crewmates: Noah")
    return "\n".join(lines)


def test_game7_bug_is_fixed():
    # game7：クルー 6 人 × 5 個、6 個終わって残り 24。公式は 0/18 と見せていた
    sb = NS(_global_mission_remaining=24, _global_initial_crew=6)
    text = official_text(24)
    assert "0/18" in text
    out = mp.rewrite(text, sb, per_crew=5, exact=True)
    assert out.split("\n") == ["Your position: (1, 65, 2)",
                               "Team total mission progress: 6/30 (all 6 crewmates × 5 each)",
                               "Nearby crewmates: Noah"]


def test_bucket_by_default():
    sb = NS(_global_mission_remaining=24, _global_initial_crew=6)
    out = mp.rewrite(official_text(24), sb, per_crew=5, exact=False)
    assert "Crew mission progress: early stage" in out and "Team total" not in out
    sb._global_mission_remaining = 8                         # 22/30
    out = mp.rewrite(official_text(8, exact=False), sb, per_crew=5, exact=False)
    assert out.split("\n")[1:3] == ["Crew mission progress: late stage", "Warning: crew is close to winning."]
    assert out.count("Crew mission progress") == 1


def test_near_win_warning_and_official_warning_removed():
    sb = NS(_global_mission_remaining=2, _global_initial_crew=6)
    out = mp.rewrite(official_text(2), sb, per_crew=5, exact=True)
    assert out.count("Warning: only 2 missions left until crew wins.") == 1
    assert "28/30" in out


def test_no_progress_injected_leaves_text():
    assert mp.rewrite("a\nb", NS(), 5, False) == "a\nb"
    sb = NS(_global_mission_remaining=3, _global_initial_crew=6)
    assert mp.rewrite("a\nb", sb, 5, False) == "a\nb"


def test_remaining_counts_missing_assignment_per_person():
    builders = [crew({"mission1": 0, "mission2": 1, "mission3": 0}), crew({}), NS(role="imposter", mission_status={})]
    assert mp.remaining_of(builders, per_crew=5) == 2 + 5


def test_install_imposters_only():
    def builder(role):
        sb = NS(role=role, _global_mission_remaining=24, _global_initial_crew=6)
        sb.summarize_for_context = lambda: official_text(24)
        sb.summarize_for_context._kill_site = True
        return sb
    imp = NS(role="imposter", bot_name="Olivia", state_builder=builder("imposter"))
    cm = NS(role="crewmate", bot_name="Noah", state_builder=builder("crewmate"))
    assert mp.install([imp, cm], per_crew=5, exact=True) == ["Olivia"]
    assert "6/30" in imp.state_builder.summarize_for_context()
    assert imp.state_builder.summarize_for_context._kill_site is True
    assert "0/18" in cm.state_builder.summarize_for_context()
    assert mp.install([imp], per_crew=5) == []                # 二重に付けない
