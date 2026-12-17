"""人間が 1 人まざって遊ぶ（--human-name・--human-slot。実験には使わない）。

人間は Minecraft Java 版 1.19 で、VM のサーバー（<VM の IP>:25565。online-mode=false）に自分のアカウント名で入る。
8 人のうち 1 つの枠（--human-slot、既定 Steve）を、その名前に差し替える。色・スロット・最初の立ち位置・投票の番号は
その枠のまま。ボットはほかの 7 人だけ立てる。

名前を差し替える所:
  1. 試合のスクリプトの CHARACTERS・PLAYER_ID_MAP・タスクの割り当て（キーの名前）・personal message の中の名前
  2. データパックの関数（start・assign・meeting_vote_setup など、枠の名前を書いてあるもの全部）。
     ほかの書き換え（役職・タスク・時間）を元の名前で済ませたあとに、名前だけを単語ごとに置き換える。
     どのファイルを変えたかを .human_swap.json に残し、次の試合の始めに必ず元の名前に戻す（restore_datapack）。
     *.orig（ほかの書き換えの控え）には触らない

    python scripts/amongus_2_imposter_6_crewmates_Aria.py ... --human-name <アカウント名> --human-role crewmate
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")   # Minecraft のアカウント名
MARKER = ".human_swap.json"
ROLE_JA = {"crewmate": "クルー", "imposter": "インポスター"}


def check_name(name: str, slot: str, names: Sequence[str]) -> Optional[str]:
    """名前が使えなければ理由を返す"""
    if not NAME_RE.match(name or ""):
        return f"{name!r} は Minecraft の名前として使えない（英数字と _ の 3〜16 文字）"
    if slot not in names:
        return f"--human-slot {slot!r} はプレイヤーにいない（{', '.join(names)}）"
    if name in names and name != slot:
        return f"{name} はボットの名前と同じなので使えない"
    return None


def force_role(characters: Sequence[Mapping], slot: str, role: str, seed: Optional[int] = None) -> List[Dict]:
    """slot の役職を role にする（くじの結果と違えば、反対の役職の誰か 1 人と入れ替える。相棒も付け直す）"""
    chars = [dict(c) for c in characters]
    me = next(c for c in chars if c["name"] == slot)
    if role not in ("crewmate", "imposter") or me["role"] == role:
        return chars
    rng = random.Random(seed)
    other = rng.choice(sorted((c for c in chars if c["role"] == role), key=lambda c: c["name"]))
    me["role"], other["role"] = other["role"], me["role"]
    imps = [c["name"] for c in chars if c["role"] == "imposter"]
    for c in chars:
        c.pop("teammate", None)
        if c["role"] == "imposter":
            mates = [n for n in imps if n != c["name"]]
            if mates:
                c["teammate"] = mates[0]
    return chars


def _word(slot: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(slot)}(?![A-Za-z0-9_])")


def swap_text(text: Optional[str], slot: str, name: str) -> Optional[str]:
    return _word(slot).sub(name, text) if text else text


def swap_characters(characters: Sequence[Mapping], slot: str, name: str) -> List[Dict]:
    out = []
    for c in characters:
        d = dict(c)
        if d["name"] == slot:
            d["name"] = name
        if d.get("teammate") == slot:
            d["teammate"] = name
        out.append(d)
    return out


def swap_keys(d: Optional[Mapping], slot: str, name: str):
    if d is None:
        return None
    return {(name if k == slot else k): v for k, v in d.items()}


# ──────────────────────────────────────────────
# データパック
# ──────────────────────────────────────────────
def _files(functions_dir: Path) -> Iterable[Path]:
    return sorted(p for p in Path(functions_dir).rglob("*.mcfunction") if p.is_file())


def restore_datapack(functions_dir) -> Optional[Dict]:
    """前の試合で人間の名前に変えたところを、元の枠の名前に戻す。戻したら {"slot", "name", "files"} を返す"""
    functions_dir = Path(functions_dir)
    marker = functions_dir / MARKER
    if not marker.exists():
        return None
    info = json.loads(marker.read_text(encoding="utf-8"))
    pat = _word(info["name"])
    for rel in info.get("files", []):
        p = functions_dir / rel
        if p.exists():
            p.write_text(pat.sub(info["slot"], p.read_text(encoding="utf-8")), encoding="utf-8")
    marker.unlink()
    return info


def patch_datapack(functions_dir, slot: str, name: str) -> List[str]:
    """枠の名前を人間の名前に変える。変えたファイル（functions_dir からの相対パス）を返す"""
    functions_dir = Path(functions_dir)
    restore_datapack(functions_dir)
    pat, changed = _word(slot), []
    for p in _files(functions_dir):
        text = p.read_text(encoding="utf-8")
        new = pat.sub(name, text)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed.append(str(p.relative_to(functions_dir)))
    (functions_dir / MARKER).write_text(json.dumps({"slot": slot, "name": name, "files": changed}, ensure_ascii=False),
                                        encoding="utf-8")
    return changed


# ──────────────────────────────────────────────
# 人間への知らせ
# ──────────────────────────────────────────────
def intro_lines(name: str, slot: str, characters: Sequence[Mapping], tasks: Optional[Sequence[int]] = None,
                locations: Optional[Mapping] = None, fake: bool = False) -> List[str]:
    """試合の始めに人間に見せる文（ゲームの中と端末の両方に出す）"""
    me = next(c for c in characters if c["name"] == name)
    lines = [f"あなたは {name}（{me.get('color', '')}・{slot} の枠）。役職は【{ROLE_JA.get(me['role'], me['role'])}】"]
    if me["role"] == "imposter" and me.get("teammate"):
        lines.append(f"相方のインポスターは {me['teammate']}。クルーを減らすか、時間切れまで逃げ切れば勝ち")
    elif me["role"] == "crewmate":
        lines.append("タスクを全部終えるか、インポスター 2 人を追放すれば勝ち")
    if tasks:
        where = []
        for t in tasks:
            loc = (locations or {}).get(int(t)) if locations else None
            where.append(f"{t} 番" + (f"（{loc}）" if loc else ""))
        head = "偽タスク（やるふり用）" if fake else "あなたのタスク"
        lines.append(f"{head}：" + "、".join(where))
        lines.append("タスクは、その場所のボタンを押して、終わるまでその場で動かずに待つ")
    lines.append("会議ではチャット（T キー）で話す。投票はホットバーのアイテムを選んで右クリック")
    return lines


def tellraw_commands(name: str, lines: Sequence[str]) -> List[str]:
    """人間だけに見えるメッセージ（tellraw）のサーバーコマンド"""
    out = [f"tellraw {name} " + json.dumps({"text": "──── MineAmongUs ────", "color": "gold"}, ensure_ascii=False)]
    for i, line in enumerate(lines):
        out.append(f"tellraw {name} " + json.dumps({"text": line, "color": "yellow" if i == 0 else "white"},
                                                  ensure_ascii=False))
    return out
