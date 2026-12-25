"""インポスターの探索の記録（mineland/aria/recorder/imposter_stats.py）のテスト"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria.recorder import imposter_stats as st  # noqa: E402


def test_ready_time_sightings_and_latencies(tmp_path):
    sysd = tmp_path / "system"
    (sysd / "James").mkdir(parents=True)
    truth = [{"tick": 0, "observer": "James", "role": "imposter", "kind": "start"},
             {"tick": 0, "observer": "Olivia", "role": "imposter", "kind": "start"},
             {"tick": 0, "observer": "Steve", "role": "crewmate", "kind": "start"},
             {"tick": 160, "observer": "James", "role": "imposter", "kind": "kill"}]
    (sysd / "truth.jsonl").write_text("\n".join(json.dumps(d) for d in truth), encoding="utf-8")
    rows = [{"tick": 0, "phase": 0, "attack_ready": False, "visible": [], "mode": "MISSION"},
            {"tick": 40, "phase": 0, "attack_ready": True, "visible": ["Olivia"], "mode": "EXPLORE"},
            {"tick": 80, "phase": 0, "attack_ready": True, "visible": [], "mode": "EXPLORE"},
            {"tick": 120, "phase": 0, "attack_ready": True, "visible": ["Steve"], "mode": "KILL"},
            {"tick": 160, "phase": 0, "attack_ready": True, "visible": ["Steve"], "mode": "KILL"},
            {"tick": 170, "phase": 0, "attack_ready": False, "visible": [], "mode": "EXPLORE"}]
    (sysd / "James" / "track.jsonl").write_text("\n".join(json.dumps(d) for d in rows), encoding="utf-8")
    (sysd / "patrol.jsonl").write_text(json.dumps({"who": "James", "chosen": "patrol1"}) + "\n"
                                       + json.dumps({"who": "James", "chosen": None}), encoding="utf-8")
    res = st.analyze(tmp_path)
    j = res["James"]
    # 観測から次の観測までを、その観測の状態で数える：40〜170 の 130 tick。相棒（Olivia）は数えない
    assert j["ready"] == 130 and j["crew_seen"] == round(50 / 130, 3)
    assert j["modes"]["KILL"] == round(50 / 130, 3)
    assert j["kills"] == 1 and j["to_kill"] == [120] and j["to_sight"] == [80]
    assert (j["patrol"], j["move_decisions"]) == (1, 2)
    assert "| James | 130 | 38% |" in st.render(res)
