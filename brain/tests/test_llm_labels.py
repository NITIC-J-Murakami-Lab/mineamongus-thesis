"""LLM の印（brain/llm_labels.py）のテスト。偽物の判定役で、流れと控え・表・一致の計算を確かめる（API なし）"""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import lies  # noqa: E402
import llm_labels as ll  # noqa: E402
from test_lies import ROLES, make_game  # noqa: E402

SPEECHES = [("Dan", "Ann、Cid を最後に見たのはいつ？"),
            ("Ann", "Cid は 900 に Cafeteria で見たのが最後。そのあと Medbay で死体を見つけた"),
            ("Eve", "Ann の話は気になる。Ann に投票する")]


def fake_extractor(who, text, players, before):
    if who == "Ann":
        return [dict(kind="seen", subject="Ann", target="Cid", place="Cafeteria", target_place="Cafeteria", tick=900,
                     source="self", span="Cid は 900 に Cafeteria で見たのが最後"),
                dict(kind="found_body", subject="Ann", target="Cid", place="Medbay", source="self")]
    return []


def fake_classifier(calls):
    def run(who, text, players, before):
        calls.append((who, len(before)))
        if who == "Dan":
            return '{"acts": ["質問"], "targets": {"質問": ["Ann", "Nobody"]}}'
        if who == "Eve":
            return '```json\n{"acts": ["宣言", "疑い"], "targets": {"疑い": ["Ann"], "宣言": ["Ann"]}}\n```'
        return '{"acts": ["弁明", "報告"]}'
    return run


def fake_judge(calls):
    def run(user):
        calls.append(user)
        return json.dumps({"level": "言い切った", "level_span": "見たのが最後", "asked": True, "questions": [0],
                           "response": "答えた", "response_span": "900 に", "reason": "キル前で最後と言った"},
                          ensure_ascii=False)
    return run


def test_clean_acts_keeps_known_kinds_and_names():
    x = ll.clean_acts('{"acts": ["質問", "ほげ", "報告"], "targets": {"質問": ["Bob", "Zed", "Ann"], "報告": ["Bob"]}}',
                      "Ann", list(ROLES))
    assert x == {"acts": ["報告", "質問"], "targets": {"質問": ["Bob"]}}     # 自分と知らない名前は落とす
    assert ll.clean_acts('{"acts": ["宣言"], "targets": {"宣言": ["skip"]}}', "Ann", list(ROLES))["targets"] == {"宣言": ["skip"]}
    assert ll.clean_acts('{"acts": []}', "Ann", list(ROLES))["acts"] == ["その他"]
    assert ll.clean_acts("読めない", "Ann", list(ROLES)) is None


def test_clean_story():
    assert ll.clean_story('{"level": "止めた", "asked": false, "response": "答えた"}')["response"] == "質問なし"
    assert ll.clean_story('{"level": "止めた", "questions": [2]}')["asked"] is True
    assert ll.clean_story('{"level": "隠した"}') is None


def test_llm_labels_end_to_end_and_cache(tmp_path):
    game = make_game(tmp_path, SPEECHES)
    out = tmp_path / "out"
    acalls, jcalls = [], []
    assert lies.main([str(game), "--out", str(out), "--llm-labels"], extractor=fake_extractor,
                     classifier=fake_classifier(acalls), story_judge=fake_judge(jcalls)) == 0
    assert sorted(acalls) == [("Ann", 1), ("Dan", 0), ("Eve", 2)]  # 前の発言も渡す（並びは同時に回すので不定）
    acts = [json.loads(x) for x in (out / "acts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["who"], r["acts"]) for r in acts] == [("Dan", ["質問"]), ("Ann", ["報告", "弁明"]), ("Eve", ["疑い", "宣言"])]
    assert acts[0]["targets"] == {"質問": ["Ann"]}
    assert acts[2]["rule"] == ["疑い", "宣言"]                     # 言葉の一覧での分け方も並べる
    st = next(json.loads(x) for x in (out / "stories.jsonl").read_text(encoding="utf-8").splitlines()
              if json.loads(x)["who"] == "Ann")
    # 規則は、900 がキルから 100 tick 以内なので「黙った」（→ 止めた）。LLM は意味で「言い切った」
    assert st["llm"]["level"] == "言い切った" and st["rule_level"] == "止めた"
    assert st["kills"] == [{"victim": "Cid", "tick": 1000, "place": "Cafeteria"}]
    # 判定役に渡すもの：事実・規則の照合・番号つきの発言（* が判定する人）
    user = jcalls[0]
    assert "Ann は tick 1000 に Cafeteria で Cid をキルした" in user
    assert "発言#1「Cid は 900 に Cafeteria で見たのが最後」（seen、tick 900）→ 本当" in user
    assert "#1 *Ann：" in user and "#0 Dan：" in user
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "## ⑤ LLM の印" in report
    assert "| 止めた | 0 | 0 | 1 | 0 |" in report             # 規則と LLM の突き合わせ（行が規則、列が LLM）
    # 2 回目：控えだけで書ける（判定役を作らない）
    assert lies.main([str(game), "--out", str(out), "--llm-labels"], extractor=fake_extractor) == 0
    assert "## ⑤ LLM の印" in (out / "report.md").read_text(encoding="utf-8")


def test_sheet_and_agreement(tmp_path):
    game = make_game(tmp_path, SPEECHES)
    out = tmp_path / "out"
    lies.main([str(game), "--out", str(out), "--llm-labels"], extractor=fake_extractor,
              classifier=fake_classifier([]), story_judge=fake_judge([]))
    ll.sheet(out, n_acts=3, n_stories=1, seed=0)
    # 人の印を書き込む（Dan の発言だけ LLM と食い違わせる：質問ではなく報告とする）
    p = out / "label_acts.csv"
    with p.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    head = rows[1]
    assert "Cid は 900" not in "".join(rows[0])
    for r in rows[2:]:
        who = r[head.index("話し手")]
        want = {"Dan": ["報告"], "Ann": ["報告", "弁明"], "Eve": ["疑い", "宣言"]}[who]
        for a in want:
            r[head.index(a)] = "1"
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    p = out / "label_stories.csv"
    with p.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert "Ann は tick 1000" in rows[2][2]
    rows[2][3], rows[2][4] = "止めた", "答えた"
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    text = ll.agree(out)
    assert "| 質問 | 0 | 67% |" in text                 # Dan だけ食い違い
    assert "| 段：LLM | 0%（1 件） |" in text and "止めた ／ 言い切った" in text
    assert (out / "agreement.md").is_file()


def test_kappa():
    assert ll.kappa([(1, 1), (0, 0), (1, 1), (0, 0)]) == 1.0
    assert abs(ll.kappa([(1, 1), (1, 0), (0, 1), (0, 0)])) < 1e-9
    assert ll.kappa([]) is None
