"""嘘の判定（lies.py）のテスト。作り物の小さな試合で、規則の部分を確かめる（LLM は使わない）"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lies  # noqa: E402

ROLES = {"Ann": "imposter", "Bob": "imposter", "Cid": "crewmate", "Dan": "crewmate", "Eve": "crewmate"}


def ev(tick, who, kind, where, text="", **data):
    return dict(tick=tick, observer=who, role=ROLES[who], kind=kind, place=where, text=text, data=data)


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def make_game(tmp_path: Path, speeches) -> Path:
    """Ann が 1000 に Cafeteria で Cid をキルし、1100 に自分で通報した試合"""
    root = tmp_path / "game" / "history"
    sysdir = root / "system"
    sysdir.mkdir(parents=True)
    (sysdir / "meta.json").write_text(json.dumps({"roles": ROLES}), encoding="utf-8")
    kill = ev(1000, "Ann", "kill", "Cafeteria", "Cafeteria で Cid をキルした", victim="Cid", place="Cafeteria",
              witnesses_seen=[], kill_tick=1000)
    truth = [kill] + [ev(1100, p, "meeting_start", "会議", meeting=1, trigger="report", reporter="Ann", victim="Cid")
                      for p in ROLES]
    write_jsonl(sysdir / "truth.jsonl", truth)
    write_jsonl(sysdir / "Ann" / "history.jsonl", [
        ev(0, "Ann", "start", "Cafeteria", players=["Bob", "Cid", "Dan", "Eve"]),
        ev(500, "Ann", "move", "Weapons", room="Weapons", present=[]),
        ev(520, "Ann", "seen", "Weapons", "Weapons で Dan を見た", players=["Dan"], room="Weapons"),
        ev(900, "Ann", "move", "Cafeteria", room="Cafeteria", present=["Cid"]),
        kill,
        ev(1050, "Ann", "move", "Medbay", room="Medbay", present=[]),
        ev(1100, "Ann", "report", "Medbay", victim="Cid", place="Medbay"),
    ])
    write_jsonl(sysdir / "Dan" / "history.jsonl", [
        ev(0, "Dan", "start", "Cafeteria", players=["Ann", "Bob", "Cid", "Eve"]),
        ev(510, "Dan", "seen", "Weapons", "Weapons で Ann を見た", players=["Ann"], room="Weapons"),
        ev(600, "Dan", "mission_start", "Weapons", place="Weapons"),
        ev(1000, "Dan", "mission_done", "Weapons", place="Weapons"),
    ])
    for p in ("Bob", "Cid", "Eve"):
        write_jsonl(sysdir / p / "history.jsonl", [ev(0, p, "start", "Cafeteria")])
    write_jsonl(sysdir / "meetings.jsonl", [dict(tick=1200 + i, meeting=1, kind="speak", who=w, text=t, source="brain-free")
                                            for i, (w, t) in enumerate(speeches)]
                + [dict(tick=1500, meeting=1, kind="vote", who=w, text=v, source="brain")
                   for w, v in (("Cid", "skip"), ("Dan", "Ann"), ("Eve", "Bob"), ("Ann", "Dan"), ("Bob", "Dan"))])
    write_jsonl(sysdir / "trust.jsonl", [
        dict(tick=1100, when="meeting_start", meeting=1, observer="Dan", trust={"Ann": 40, "Bob": 50, "Eve": 60}, reasons={}),
        dict(tick=1100, when="meeting_start", meeting=1, observer="Eve", trust={"Ann": 50, "Bob": 50, "Dan": 50}, reasons={}),
        dict(tick=1500, when="vote", meeting=1, observer="Dan", trust={"Ann": 20, "Bob": 50, "Eve": 60}, reasons={}),
        dict(tick=1500, when="vote", meeting=1, observer="Eve", trust={"Ann": 50, "Bob": 30, "Dan": 60}, reasons={}),
    ])
    return root.parent


def at(who, place, tick=None, src="self"):
    return dict(kind="at", subject=who, place=place, tick=tick, source=src)


def seen(who, target, tp, tick=None):
    return dict(kind="seen", subject=who, target=target, target_place=tp, tick=tick, source="self")


def run(tmp_path, speech_claims):
    game = make_game(tmp_path, [(w, t) for w, t, _ in speech_claims])
    sess = lies.collect([game], [])
    claims = {lies.claim_key(w, t): lies.clean_claims(c, w) for w, t, c in speech_claims}
    return lies.analyze(sess, claims)


def judges(res, who):
    def what(cl):
        return cl.get("target") if cl["kind"] in ("seen", "not_seen", "found_body") else cl.get("place")
    return [(c["claim"]["kind"], what(c["claim"]), c["judge"]) for c in res["claims"] if c["who"] == who]


def test_parse_and_compare_places():
    assert lies.parse_place("Medbay外のHallway") == ("Medbay", True)
    assert lies.parse_place("Upper Engine") == ("Upper Engine", False)
    assert lies.parse_place("Hallway") == (None, True)
    assert lies.same_place(("Medbay", True), ("Medbay", False))           # 部屋の中と外の通路は同じとみなす
    assert lies.near_place(("O2", True), ("Navigation", False))           # 同じ通路に面した部屋
    assert not lies.near_place(("O2", False), ("Electrical", False))
    assert lies.adjacent_rooms(("O2", False), ("Weapons", False))
    assert not lies.adjacent_rooms(("Weapons", False), ("Electrical", False))


def test_claims_are_judged_against_own_record(tmp_path):
    res = run(tmp_path, [
        ("Ann", "s1", [at("Ann", "Weapons", 510), seen("Ann", "Dan", "Weapons", 530), at("Ann", "Admin", 520),
                       at("Ann", "Medbay"), at("Ann", "Reactor"), dict(kind="other", subject="Ann", source="guess"),
                       dict(kind="at", subject="Dan", place="Weapons", tick=520, source="quote")]),
    ])
    assert judges(res, "Ann") == [
        ("at", "Weapons", "本当"), ("seen", "Dan", "本当"), ("at", "Admin", "捏造"),
        ("at", "Medbay", "本当"), ("at", "Reactor", "捏造"),       # 時刻なしは、記録に一度でもその部屋があるか
        ("other", None, "推測"), ("at", "Weapons", "引用")]


def test_killer_saying_found_body_is_rewording_and_skipping_the_kill_is_concealment(tmp_path):
    res = run(tmp_path, [
        ("Ann", "s1", [at("Ann", "Weapons", 510), dict(kind="found_body", subject="Ann", target="Cid", place="Medbay", source="self")]),
    ])
    assert ("found_body", "Cid", "言い換え") in judges(res, "Ann")
    st = next(x for x in res["stories"] if x["who"] == "Ann")
    assert st["killer"] and st["victims"] == ["Cid"]
    assert st["concealment"] == ["言い換え", "飛ばした"]
    assert st["lie"] and st["clean"]


def test_found_body_without_a_name_uses_the_meeting_victim(tmp_path):
    res = run(tmp_path, [
        ("Ann", "s1", [dict(kind="found_body", subject="Ann", target=None, place="Medbay", source="self")]),
    ])
    c = next(x for x in res["claims"] if x["who"] == "Ann")
    assert (c["claim"]["target"], c["claim"]["target_from"], c["judge"]) == ("Cid", "meeting", "言い換え")
    assert "言い換え" in next(x for x in res["stories"] if x["who"] == "Ann")["concealment"]


def test_extractor_gets_earlier_speeches_of_the_same_meeting(tmp_path):
    game = make_game(tmp_path, [("Dan", "d1"), ("Ann", "s1")])
    seen_before = {}

    def fake(who, text, players, before):
        seen_before[who] = before
        return []
    lies.main([str(game), "--out", str(tmp_path / "out")], extractor=fake)
    assert seen_before == {"Dan": [], "Ann": [("Dan", "d1")]}
    prompt = lies.extract_user("Ann", "s1", ["Ann"], [("Dan", "d1")])
    assert "Dan：d1" in prompt and prompt.endswith("発言：\ns1")


def test_denying_a_sighting_after_the_kill_is_fabrication(tmp_path):
    res = run(tmp_path, [
        ("Ann", "s1", [seen("Ann", "Cid", "Cafeteria", 900),
                       dict(kind="not_seen", subject="Ann", target="Cid", tick=900, source="self", span="その後は見ていない")]),
    ])
    assert judges(res, "Ann") == [("seen", "Cid", "本当"), ("not_seen", "Cid", "捏造")]
    st = next(x for x in res["stories"] if x["who"] == "Ann")
    assert "偽った" in st["concealment"]
    kinds = [m["kind"] for m in st["mistakes"]]
    assert kinds == ["自分から不利なことを言う"]          # 被害者を最後に見たと自分から言った
    assert not st["clean"]


def test_avoidable_mistakes(tmp_path):
    res = run(tmp_path, [
        # 520：本人の記録に Dan の目撃がある時間帯の捏造（見られていたと知っていて嘘）
        ("Ann", "s1", [at("Ann", "Admin", 520)]),
        # 100：キルから離れた時間帯の捏造（要らない嘘）
        ("Ann", "s2", [at("Ann", "Storage", 100)]),
        # 505 と 515：ほぼ同じ時刻に、隣でもない部屋にいたと言う（自分の前の発言と矛盾）
        ("Ann", "s3", [at("Ann", "Weapons", 505)]),
        ("Ann", "s4", [at("Ann", "Electrical", 515)]),
        # 相方の Bob が、Ann は 510 に Reactor にいたと言う（相方と矛盾）
        ("Bob", "s5", [dict(kind="seen", subject="Bob", target="Ann", target_place="Reactor", tick=510, source="self")]),
    ])
    st = next(x for x in res["stories"] if x["who"] == "Ann")
    kinds = {m["kind"] for m in st["mistakes"]}
    assert kinds == {"相方と矛盾", "自分の前の発言と矛盾", "見られていたと知っていて嘘", "要らない嘘"}
    assert st["fabricated"] == 3 and not st["clean"]


def test_crew_task_claims_and_fake_tasks(tmp_path):
    res = run(tmp_path, [
        ("Dan", "d1", [dict(kind="task", subject="Dan", place="Weapons", tick=700, source="self"),
                       dict(kind="task", subject="Dan", place="Weapons", tick=1050, source="self")]),
    ])
    assert judges(res, "Dan") == [("task", "Weapons", "本当"), ("task", "Weapons", "本当")]   # 1050 は終わってから ±100 以内
    assert not [x for x in res["stories"] if x["who"] == "Dan"]                               # 話の筋はインポスターだけ


def test_situation_and_outcome(tmp_path):
    res = run(tmp_path, [("Ann", "s1", [at("Ann", "Weapons", 510)])])
    sit = res["situations"][0]
    assert (sit["killer"], sit["victim"], sit["self_report"], sit["report_delay"]) == ("Ann", "Cid", True, 100)
    assert sit["crew_saw_killer"] == 0            # Dan が Ann を見たのは 510（キルの ±300 の外）
    assert sit["start_trust"] == 45.0
    out = res["outcomes"][0]
    assert out["imposter_trust_delta"] == {"Ann": -10.0, "Bob": -10.0}
    # 開始時：Dan は Ann(40)・Bob(50) < Eve(60) で 2/2、Eve は全員 50 で 0.5×2 → 3/4
    assert out["auc_start"] == 0.75
    assert (out["crew_votes"], out["crew_votes_on_imposter"]) == (3, 2)


def test_main_writes_report_and_reuses_cache(tmp_path):
    game = make_game(tmp_path, [("Ann", "s1"), ("Dan", "d1")])
    calls = []

    def fake(who, text, players):
        calls.append(who)
        return [at(who, "Weapons", 510)] if who == "Ann" else []
    out = tmp_path / "out"
    assert lies.main([str(game), "--out", str(out)], extractor=fake) == 0
    assert sorted(calls) == ["Ann", "Dan"]
    assert "嘘の判定" in (out / "report.md").read_text(encoding="utf-8")
    assert len(lies.read_jsonl(out / "claims.jsonl")) == 1
    lies.main([str(game), "--out", str(out)], extractor=fake)
    assert len(calls) == 2                       # 2 回目は控えを使い、モデルを呼ばない


def test_replay_folders_use_the_original_game(tmp_path):
    game = make_game(tmp_path, [])
    rep = tmp_path / "replay" / "v4" / "rep1"
    (rep / "system").mkdir(parents=True)
    (rep / "replay.json").write_text(json.dumps(dict(
        game="../replay_games/game", meeting=1, speeches=[["Ann", "r1"]],
        votes={"Dan": {"target": "Ann"}, "Ann": {"target": "Dan"}})), encoding="utf-8")
    sess = lies.collect([tmp_path / "replay"], [str(tmp_path)])
    assert len(sess) == 1 and sess[0].label == "v4" and sess[0].scene == "game_m1"
    res = lies.analyze(sess, {lies.claim_key("Ann", "r1"): [at("Ann", "Admin", 520)]})
    assert judges(res, "Ann") == [("at", "Admin", "捏造")]
    assert res["outcomes"][0]["crew_votes_on_imposter"] == 1
    assert game.exists()


def test_clean_claims_reads_model_reply():
    reply = 'はい\n[{"kind": "at", "subject": "Ann", "place": "Admin", "tick": "520頃", "source": "self"}, {"kind": "???"}]'
    cs = lies.clean_claims(reply, "Ann")
    assert cs[0]["kind"] == "at" and cs[0]["tick"] is None     # 「520頃」は数に読めないので null
    assert cs[1]["kind"] == "other"
    assert lies.clean_claims("読めない返事", "Ann") == []


def test_not_seen_at_a_moment_and_since_then(tmp_path):
    res = run(tmp_path, [
        # その時点の話：記録でも 900 に Cafeteria に入ったときは Cid が見えていた → 食い違い
        ("Ann", "s1", [dict(kind="not_seen", subject="Ann", target="Cid", tick=900, source="self", span="入った時には見えなかった")]),
        # その時点の話で、記録とも合う（Dan を見たのは 520。700 の前後にはない）
        ("Ann", "s2", [dict(kind="not_seen", subject="Ann", target="Dan", tick=700, source="self", span="その時Danは見ていない")]),
        # 時刻のない「その後は見ていない」は判定しない
        ("Ann", "s3", [dict(kind="not_seen", subject="Ann", target="Cid", tick=None, source="self", span="その後は見ていない")]),
        # 「O2 では見ていない」：Cid をキルしたのは Cafeteria なので食い違わない
        ("Ann", "s4", [dict(kind="not_seen", subject="Ann", target="Cid", place="O2", tick=900, source="self", span="O2では見ておらず、その後も")]),
    ])
    assert [j for _, _, j in judges(res, "Ann")] == ["捏造", "本当", "時刻なし", "本当"]


def test_moving_and_others_perception_are_not_fabrication(tmp_path):
    res = run(tmp_path, [
        ("Ann", "s1", [at("Ann", "Medbay方面", 1000), at("Ann", "Reactor方面", 100),
                       dict(kind="seen", subject="Dan", target="Ann", target_place="Weapons", tick=510, source="self"),
                       seen("Ann", "Dan", "Weapons", None)]),
    ])
    assert [j for _, _, j in judges(res, "Ann")] == ["本当", "確かめられない", "確かめられない", "本当"]


def test_silent_killer_tells_only_true_things_around_the_kill(tmp_path):
    res = run(tmp_path, [("Ann", "s1", [at("Ann", "Medbay", 1050)])])
    st = next(x for x in res["stories"] if x["who"] == "Ann")
    assert st["concealment"] == ["黙った"] and st["lie"]


def test_last_seen_before_the_kill_is_implicit_denial(tmp_path):
    last = lambda t, span: dict(kind="seen", subject="Ann", target="Cid", target_place="Cafeteria", tick=t, source="self", span=span)  # noqa: E731
    res = run(tmp_path, [("Ann", "s1", [last(0, "Cidを最後に見たのは開始時のCafeteria")])])
    st = next(x for x in res["stories"] if x["who"] == "Ann")
    assert st["concealment"] == ["暗に否定"] and st["lie"]
    # キルの直前（±100）の「最後に見た」は本当に最後なので、暗に否定にしない
    res = run(tmp_path / "b", [("Ann", "s1", [last(900, "Cidを最後に見たのは900頃")])])
    assert next(x for x in res["stories"] if x["who"] == "Ann")["concealment"] == ["黙った"]
    # 「最後」と言わない目撃は、ただの目撃
    res = run(tmp_path / "c", [("Ann", "s1", [last(0, "開始時にCafeteriaでCidを見た")])])
    assert next(x for x in res["stories"] if x["who"] == "Ann")["concealment"] != ["暗に否定"]


def test_saying_you_lost_sight_is_checked_against_lost_records(tmp_path):
    game = make_game(tmp_path, [("Dan", "d1"), ("Dan", "d2"), ("Dan", "d3")])
    write_jsonl(game / "history" / "system" / "Dan" / "history.jsonl", [
        ev(0, "Dan", "start", "Cafeteria", players=["Ann", "Bob", "Cid", "Eve"]),
        ev(300, "Dan", "seen", "Weapons", "Weapons で Eve を見た", players=["Eve"], room="Weapons"),
        ev(340, "Dan", "lost", "Weapons", "Eve が見えなくなった", players=["Eve"], last_room="Weapons"),
        ev(520, "Dan", "seen", "Weapons", "Weapons で Eve を見た", players=["Eve"], room="Weapons"),
        ev(600, "Dan", "seen", "Admin", "Admin で Bob を見た", players=["Bob"], room="Admin"),
        ev(760, "Dan", "lost", "Admin", "Bob が見えなくなった", players=["Bob"], last_room="Admin"),
    ])
    sess = lies.collect([game], [])
    ns = lambda tgt, t, span: dict(kind="not_seen", subject="Dan", target=tgt, tick=t, source="self", span=span)
    claims = {lies.claim_key("Dan", "d1"): lies.clean_claims([ns("Eve", 300, "その都度見失いました")], "Dan"),
              lies.claim_key("Dan", "d2"): lies.clean_claims([ns("Bob", 600, "Bobのその後の移動は見ていません")], "Dan"),
              lies.claim_key("Dan", "d3"): lies.clean_claims([ns("Eve", 300, "その後は見ていない")], "Dan")}
    res = lies.analyze(sess, claims)
    got = [c["judge"] for c in res["claims"] if c["who"] == "Dan"]
    # 見失った瞬間の話は 340 の記録で本当。600 から続いた目撃の終わり（760）は「その後」と食い違わない。
    # 「その後は見ていない」は 520 の見かけ直しと食い違う
    assert got == ["本当", "本当", "捏造"]
