"""キルの流れ（mineland/aria/kill_flow.py）のテスト"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import human_view as hv  # noqa: E402
from mineland.aria import kill_flow as kf  # noqa: E402


def agent(result, role="imposter", sb=None):
    km = NS(_current_target="Michael")
    km.run = lambda *a, **k: result
    return NS(bot_name="James", role=role, kill_module=km, state_builder=sb)


def test_stalk_is_renamed_but_defers_are_not():
    a = agent({"code": "JS", "metadata": {"action": "vlm_stalk", "target": "Michael"}})
    assert kf.install([a]) == ["James"]
    assert a.kill_module.run()["metadata"]["action"] == kf.CONTINUE
    for act in ("vlm_deferred", "kill_defer_far_target", "scan_behind"):
        b = agent({"code": "", "metadata": {"action": act}})
        kf.install([b])
        assert b.kill_module.run()["metadata"]["action"] == act
    c = agent(None)
    kf.install([c])
    assert c.kill_module.run() is None
    kf.install([a])                                            # 2回呼んでも二重に包まない
    assert a.kill_module.run()["metadata"]["action"] == kf.CONTINUE


def test_crewmates_untouched():
    a = agent({"metadata": {"action": "vlm_stalk"}}, role="crewmate")
    run = a.kill_module.run
    assert kf.install([a]) == [] and a.kill_module.run is run


def test_lost_target_under_human_view_keeps_official_explore():
    hv._cfg = hv.HumanViewConfig()
    sb = NS(tick=2000, own_position=(83.0, 0.0, 59.0), bot_name="James", teammate=None, _current_visible=[],
            players={"Michael": NS(name="Michael", position=(82.0, 0.0, 60.0), last_seen_tick=1950, is_dead=False)})
    sb.summarize_for_context = lambda *a, **k: ""
    hv._wrap_summary(sb)                                       # --human-view が入っている印
    a = agent({"metadata": {"action": "vlm_stalk"}}, sb=sb)   # target は km._current_target
    kf.install([a])
    assert a.kill_module.run()["metadata"]["action"] == "vlm_stalk"   # 最後に見た場所にいない
    sb.own_position = (110.0, 0.0, 80.0)                       # まだ着いていない（最近見た）
    assert a.kill_module.run()["metadata"]["action"] == kf.CONTINUE
