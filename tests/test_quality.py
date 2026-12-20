"""実験のための集計（使えない試合を除く・費用・同じ seed の比較）と run_batch.py --max-cost のテスト"""

import json
import math

import pytest

from mineland.aria import batch, cost
from test_batch import make_game, run_batch


def set_result(d, **kw):
    p = d / "history" / "system" / "result.json"
    res = json.loads(p.read_text())
    res.update(kw)
    p.write_text(json.dumps(res))


# ── 使えない試合 ──
def test_exclusion_rules(tmp_path):
    make_game(tmp_path / "ok")
    set_result(tmp_path / "ok", meeting="brain", brain={"connected": True, "fallbacks": {"speak": 0, "vote": 0, "floor": 2}})
    make_game(tmp_path / "noconn")
    set_result(tmp_path / "noconn", meeting="brain", brain={"connected": False, "fallbacks": {}})
    make_game(tmp_path / "aria")
    set_result(tmp_path / "aria", meeting="brain", brain={"connected": True, "fallbacks": {"speak": 1, "vote": 2, "floor": 0}})
    make_game(tmp_path / "ariamode")
    set_result(tmp_path / "ariamode", meeting="aria", brain=None)
    make_game(tmp_path / "old")                       # meeting のない古い試合は除かない
    rows = {d: batch.game_row(tmp_path / d) for d in ("ok", "noconn", "aria", "ariamode", "old")}
    assert rows["ok"]["excluded"] == "" and rows["ok"]["floor_fallbacks"] == 2   # 順番に戻しただけは除かない
    assert rows["noconn"]["excluded"] == "会議サーバーにつながらなかった"
    assert rows["aria"]["excluded"] == "会議が Aria に戻った（発言 1・票 2）"
    assert rows["ariamode"]["excluded"] == "" and rows["old"]["excluded"] == ""
    assert batch.usable(rows["aria"], max_aria=3) and not batch.usable(rows["aria"], max_aria=2)
    text = batch.summarize(list(rows.values()))
    assert "| parity | 3 / 5 |" in text
    assert "除いた試合：noconn（会議サーバーにつながらなかった）、aria（会議が Aria に戻った（発言 1・票 2））" in text


def test_failed_dirs_are_not_counted(tmp_path):
    make_game(tmp_path / "game_001")
    make_game(tmp_path / "game_001.failed-20261217-010101")
    assert [g.name for g in batch.find_games([str(tmp_path)])] == ["game_001"]


# ── 費用 ──
PRICES = {"gpt-6-luna": (0.10, 0.50)}


def test_write_game_cost(tmp_path):
    hist = tmp_path / "history"
    (hist / "system" / "brain").mkdir(parents=True)
    (hist / "system" / "brain" / "usage.json").write_text(json.dumps({"gpt-6-luna": {"input": 2_000_000, "output": 0,
                                                                                      "calls": 5}}))
    out = cost.write_game_cost(hist, explore={"gpt-6-luna-2026": {"input": 1_000_000, "output": 1_000_000, "calls": 9},
                                              "mystery": {"input": 5, "output": 5, "calls": 1}},
                               price=lambda m: next((v for k, v in PRICES.items() if m.startswith(k)), None))
    assert math.isclose(out["explore"]["cost"], 0.6) and math.isclose(out["meeting"]["cost"], 0.2)
    assert math.isclose(out["total"], 0.8) and out["unknown_models"] == ["mystery"]
    assert out["prices"] == {"gpt-6-luna-2026": [0.1, 0.5], "gpt-6-luna": [0.1, 0.5]}
    make_game(tmp_path)
    r = batch.game_row(tmp_path)
    assert (r["cost_explore"], r["cost_meeting"], r["cost_total"]) == (0.6, 0.2, 0.8)
    assert "$0.80（1 試合 $0.800）" in batch.summarize([r])


def test_usage_cost_for_coach():
    assert math.isclose(run_batch.usage_cost({"gpt-6-luna": {"input": 1_000_000, "output": 200_000}},
                                             {"gpt-6-luna-2026-01": [0.1, 0.5]}), 0.2)
    assert run_batch.usage_cost({"fake": {"input": 10, "output": 1}}, {}) == 0


# ── 同じ seed の比較 ──
def test_mcnemar_exact():
    assert batch.mcnemar_exact(0, 0) == 1.0
    assert math.isclose(batch.mcnemar_exact(0, 6), 2 / 64)
    assert math.isclose(batch.mcnemar_exact(2, 8), 2 * sum(math.comb(10, i) for i in range(3)) / 1024)


def _row(cond, seed, imp_win, votes=(4, 2), usable=True):
    return {"game": f"g{seed}", "condition": cond, "role_seed": seed, "winner": "imposter" if imp_win else "crew",
            "status": "ok", "crew_votes": votes[0], "crew_votes_on_imposter": votes[1], "tips_version": None,
            "meeting": "brain", "brain_connected": usable, "aria_speeches": 0, "aria_votes": 0}


def test_compare_pairs_by_seed():
    rows = []
    # 10 組：parity はインポスターが 8 勝、official は 3 勝。parity だけ勝ち 6・official だけ勝ち 1
    a = [1, 1, 1, 1, 1, 1, 1, 1, 0, 0]
    b = [1, 1, 0, 0, 0, 0, 0, 0, 1, 0]
    for i, (x, y) in enumerate(zip(a, b)):
        rows += [_row("parity", 100 + i, x, (4, 1)), _row("official", 100 + i, y, (4, 2))]
    rows += [_row("parity", 200, 1), _row("official", 300, 0)]                         # 相手のいない試合
    rows += [_row("parity", 400, 1), _row("official", 400, 0, usable=False)]           # 片方が使えない組
    pairs, info = batch.pair_rows(rows, "parity", "official")
    assert len(pairs) == 10 and info == {"only_a": 1, "only_b": 1, "dropped": 1}
    text = batch.compare(rows, "parity", "official")
    assert "同じ seed の組 10 組" in text
    assert "| Imposter win rate | 80%" in text and "+50.0 pt" in text
    assert f"McNemar p = {batch.mcnemar_exact(6, 1):.3f}（parity だけ勝ち 6・official だけ勝ち 1）" in text
    assert "| Crew hit rate | 25% | 50% | -25.0 pt |" in text
    assert "どちらかが使えない組 1 組を外した" in text and "parity だけ 1・official だけ 1" in text


def test_compare_with_tips_versions():
    rows = [dict(_row("parity", 1, 1), tips_version=0), dict(_row("parity", 1, 0), tips_version=8)]
    text = batch.compare(rows, "parity・tips 版 0", "parity・tips 版 8")
    assert "同じ seed の組 1 組" in text


# ── --max-cost ──
FAKE_COST_GAME = r'''
import json, sys
from pathlib import Path
a = sys.argv[1:]
root = Path(a[a.index("--agent-save-root") + 1])
seed = int(a[a.index("--role-seed") + 1])
s = root / "history" / "system"
s.mkdir(parents=True, exist_ok=True)
(s / "truth.jsonl").write_text("")
(s / "result.json").write_text(json.dumps({"result": "IMPOSTER WIN", "role_seed": seed, "task_seed": seed}))
(s / "cost.json").write_text(json.dumps({"explore": {"cost": 0.3}, "meeting": {"cost": 0.1}, "total": 0.4,
                                          "prices": {"gpt-6-luna": [0.1, 0.5]}}))
'''


@pytest.fixture
def costly(tmp_path, monkeypatch):
    script = tmp_path / "fake_cost_game.py"
    script.write_text(FAKE_COST_GAME, encoding="utf-8")
    monkeypatch.setattr(run_batch, "GAME_SCRIPT", script)
    monkeypatch.setattr(run_batch, "ROOT", tmp_path)
    return tmp_path


def test_max_cost_stops_batch(costly):
    run_batch.main(["--name", "c", "--condition", "parity", "--games", "10", "--rest-sec", "0", "--max-cost", "1.0"])
    out = costly / "batch" / "c"
    assert sorted(d.name for d in out.glob("game_*")) == ["game_001", "game_002", "game_003"]   # 0.4 × 3 = 1.2 で止まる
    log = (out / "batch.log").read_text()
    assert "$0.400（このバッチ $0.80）" in log and "費用がこのバッチの上限（$1）に達したので止める（今 $1.20）" in log
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text().splitlines()]
    assert rows[0]["cost_total"] == 0.4
    # 続きから回しても、上限に達していれば始めない
    run_batch.main(["--name", "c", "--condition", "parity", "--games", "10", "--rest-sec", "0", "--max-cost", "1.0"])
    assert len(list(out.glob("game_*"))) == 3


# ── 誤追放（追放した人のうちクルーだった割合） ──
def test_misejection_in_summary_and_compare():
    def row(cond, seed, ej, crew):
        return dict(_row(cond, seed, 1), ejections=ej, crew_ejected=crew, imposters_ejected=ej - crew,
                    win_by="imposter", kills=2, final_tick=10000, reports=1, reports_by_imposter=1,
                    crew_votes_skip=0)
    # parity：追放 5 のうちクルー 4。official：追放 4 のうちクルー 1
    rows = [row("parity", 1, 2, 2), row("parity", 2, 2, 1), row("parity", 3, 1, 1),
            row("official", 1, 2, 0), row("official", 2, 1, 1), row("official", 3, 1, 0)]
    assert batch._misejection_rate(rows[:3]) == 0.8
    assert batch._misejection_rate([row("parity", 9, 0, 0)]) is None          # 追放がなければ出さない
    text = batch.summarize(rows)
    assert "Mis-ejection rate" in text.splitlines()[0]
    assert f"| {batch._pct(1, 5)} | {batch._pct(4, 5)} |" in text                  # 追放のうちインポスター・誤追放
    cmp = batch.compare(rows, "parity", "official")
    assert "| Mis-ejection rate | 80%（ejections 5） | 25%（ejections 4） | +55.0 pt |" in cmp
