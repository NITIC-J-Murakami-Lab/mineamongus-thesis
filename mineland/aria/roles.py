"""役職のくじ（既定。--fixed-roles で公式の配役 James・Olivia がインポスターのまま）。

公式は、インポスターを名前で決め打ちしている（毎試合 James と Olivia）。名前・色・最初の立ち位置・スロットの順番と
役職が結び付き、100 試合回しても「James だから」の偏りが残るので、試合ごとに 8 人から 2 人をくじでインポスターにする。
どの実験条件（--condition）でも同じに入れる進め方の設定（④）。名前・色・スロットは変えず、役職だけを入れ替える。

役職が決め打ちされている所は 3 つあり、同じくじで書き換える。
  1. 試合のスクリプトの CHARACTERS（役職と相棒）。記録係・会議サーバー・Aria の設定はここから役職を受け取る
  2. personal message。インポスター用は James.txt を型に、名前・色・相棒・クルー 6 人の名前を差し替える。
     クルー用は、その人の公式のファイルがクルー用ならそのまま、なければ（James・Olivia がクルーになったとき）
     Steve.txt を型に名前と色を差し替える。タスクの欄は crew_tasks が書き換える
  3. データパックの assign.mcfunction の「tag James add Imposter」「tag Olivia add Imposter」
     （game_timing と同じく、試合の前にコピー元の amongus_2im を書き換える。初回は <名前>.orig を残す）
クルーのタスクは、--crew-tasks を付けないときも公式の 6 組（1 人 3 個）をそのまま使い、
インポスターになった人の組を、クルーになった人に回す（official_tasks）。
"""

from __future__ import annotations

import random
import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence

N_IMPOSTERS = 2
IMPOSTER_TEMPLATE = "James"      # 公式のインポスター用の型（相棒は Olivia）
IMPOSTER_TEMPLATE_MATE = "Olivia"
CREW_TEMPLATE = "Steve"          # 公式のクルー用の型

_ASSIGN_LINE = re.compile(r"^tag ([A-Za-z0-9_]+) add (Imposter|crew)([ \t\r]*)$", re.M)
_MISSIONS = re.compile(r"^\s*-\s*Your missions are:\s*([\d,\s]+)$", re.M)
_COLOR = re.compile(r"^(\s*-\s*Your color is ).*$", re.M)
_OTHERS = re.compile(r"(The other \w+ players \()[^)]*(\))")


def draw(characters: Sequence[Mapping], seed: Optional[int] = None,
         n_imposters: int = N_IMPOSTERS) -> List[Dict]:
    """名前・色・順番はそのまま、役職だけをくじで決め直した CHARACTERS を返す（相棒も付け直す）"""
    rng = random.Random(seed)
    names = [c["name"] for c in characters]
    imps = set(rng.sample(names, n_imposters))
    out = []
    for c in characters:
        d = {k: v for k, v in c.items() if k != "teammate"}
        if c["name"] in imps:
            d["role"] = "imposter"
            mates = [n for n in names if n in imps and n != c["name"]]
            if mates:
                d["teammate"] = mates[0]
        else:
            d["role"] = "crewmate"
        out.append(d)
    return out


def imposters(characters: Sequence[Mapping]) -> List[str]:
    return [c["name"] for c in characters if c["role"] == "imposter"]


def describe(characters: Sequence[Mapping]) -> str:
    return "インポスター " + "・".join(imposters(characters)) + " ／ クルー " + \
        "・".join(c["name"] for c in characters if c["role"] != "imposter")


# ── personal message ────────────────────────────────────────────────

def _is_crew_text(text: Optional[str]) -> bool:
    return bool(text) and re.search(r"\[Assigned Role\]\s*\n\s*Crewmate", text) is not None


def _sub_word(text: str, old: str, new: str) -> str:
    return re.sub(rf"\b{re.escape(old)}\b", new, text)


def imposter_message(template: str, name: str, color: str, mate: Optional[str], crew: Sequence[str]) -> str:
    """James.txt を型に、名前・色・相棒・クルーの名前を差し替える"""
    # 入れ替わる名前どうしがぶつからないよう、いったん記号に置き換えてから埋める
    t = _sub_word(template, IMPOSTER_TEMPLATE, "\x00SELF\x00")
    t = _sub_word(t, IMPOSTER_TEMPLATE_MATE, "\x00MATE\x00")
    t = _OTHERS.sub(lambda m: m.group(1) + ", ".join(crew) + m.group(2), t)
    t = _COLOR.sub(lambda m: m.group(1) + color, t, count=1)
    return t.replace("\x00SELF\x00", name).replace("\x00MATE\x00", mate or "")


def crew_message(template: str, name: str, color: str) -> str:
    """Steve.txt を型に、名前と色を差し替える（タスクの欄は crew_tasks.personal_message が書き換える）"""
    t = _sub_word(template, CREW_TEMPLATE, name)
    return _COLOR.sub(lambda m: m.group(1) + color, t, count=1)


def personal_messages(characters: Sequence[Mapping], load) -> Dict[str, Optional[str]]:
    """名前 → 役職に合った personal message。load(name) は公式のファイルを読む関数（なければ None）"""
    imp_t = load(IMPOSTER_TEMPLATE)
    crew_t = load(CREW_TEMPLATE)
    crew = [c["name"] for c in characters if c["role"] != "imposter"]
    out: Dict[str, Optional[str]] = {}
    for c in characters:
        own = load(c["name"])
        if c["role"] == "imposter":
            official_pair = {c["name"], c.get("teammate")} == {IMPOSTER_TEMPLATE, IMPOSTER_TEMPLATE_MATE}
            if official_pair and own and not _is_crew_text(own):
                out[c["name"]] = own            # 公式の配役のまま（James と Olivia）
            else:
                out[c["name"]] = imposter_message(imp_t, c["name"], c["color"], c.get("teammate"), crew) \
                    if imp_t else own
        else:
            if _is_crew_text(own):
                out[c["name"]] = own            # 公式のクルー用のファイル
            else:
                out[c["name"]] = crew_message(crew_t, c["name"], c["color"]) if crew_t else own
    return out


def official_missions(load, names: Sequence[str]) -> Dict[str, List[int]]:
    """公式のクルー用の personal message にある「Your missions are: 1, 9, 17」を名前ごとに読む"""
    out = {}
    for n in names:
        text = load(n)
        if not _is_crew_text(text):
            continue
        m = _MISSIONS.search(text)
        if m:
            out[n] = [int(x) for x in re.findall(r"\d+", m.group(1))]
    return out


def official_tasks(characters: Sequence[Mapping], official: Mapping[str, Sequence[int]]) -> Dict[str, List[int]]:
    """公式の 6 組を今の配役に回す。クルーのままの人は自分の組、新しくクルーになった人は
    インポスターになった人の組を（スロットの順に）受け取る"""
    crew = [c["name"] for c in characters if c["role"] != "imposter"]
    out = {n: list(official[n]) for n in crew if n in official}
    spare = [list(official[c["name"]]) for c in characters if c["name"] in official and c["name"] not in out]
    for n in crew:
        if n not in out and spare:
            out[n] = spare.pop(0)
    return {n: out[n] for n in crew if n in out}


# ── データパック ──────────────────────────────────────────────────────

def patch_assign(assign_file: Path, characters: Sequence[Mapping]) -> Dict[str, int]:
    """assign.mcfunction の「tag <名前> add Imposter」の行を、上から順に今のインポスターに書き換える（行の数はそのまま）。

    game_timing もこのファイル（atk_cd）を書き換えるので、.orig から作り直さず、今の中身の名前だけを書き換える。
    {"imposter": 書き換えた Imposter の行, "crew_by_name": 名前で書かれた crew の行（0 のはず。あれば警告する）}"""
    assign_file = Path(assign_file)
    if not assign_file.exists():
        return {"imposter": 0, "crew_by_name": 0}
    text = assign_file.read_text(encoding="utf-8")
    imps = iter(imposters(characters))
    hits = {"imposter": 0, "crew_by_name": 0}

    def repl(m):
        name, tag, tail = m.group(1), m.group(2), m.group(3)
        if tag == "Imposter":
            hits["imposter"] += 1
            return f"tag {next(imps, name)} add Imposter{tail}"
        hits["crew_by_name"] += 1
        return m.group(0)

    new = _ASSIGN_LINE.sub(repl, text)
    if new != text:
        orig = assign_file.with_name(assign_file.name + ".orig")
        if not orig.exists():
            orig.write_text(text, encoding="utf-8")
        assign_file.write_text(new, encoding="utf-8")
    return hits
