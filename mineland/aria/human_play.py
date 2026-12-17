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

人間の画面（patch_hud。人間にだけ効き、ボットが受け取るものは変えない）:
  - 右のサイドバー：人間だけを金色のチームに入れ、その色の表示欄（sidebar.team.gold）に自分のタスクを出す。
    データパックの sidebar（atk_ready・doing_mission などの全員の状態）は人間の画面では隠れる。
    クルーは終わったタスクに ✔ が付く。インポスターは「偽装用タスク」と相方の名前
  - 上の bossbar：クルーだけ、自分のタスクの進み具合（タスク 2/5）
  - Tab の一覧：ミッションの完了（setdisplay list missionN）を、誰も入っていない灰色のチームの表示欄に移す。
    スコアの変化は今までどおりボットに届く（サーバーは「どこかの表示欄に出ている」スコアの変化を送る）
  - チャット：「[名前] Mission N Completed by 名前」などの say を、同じ文字列の tellraw @a[name=!人間] にする
  - 名前タグ：ボット全員を色なしのチームに入れ、名前タグを出さない
  チームの色は、game_timing・datapack_fixes が中継に使う dark_purple・dark_aqua・dark_green を避ける。
  書き換えたファイルは <名前>.human_bak に控え、次の試合の始めに restore_datapack で戻す（作ったファイルは消す）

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
BAK = ".human_bak"
HUD_TEAM, BOT_TEAM, HUD_COLOR = "mau_human", "mau_bots", "gold"
LIST_SLOT = "sidebar.team.gray"          # Tab の一覧（list）の代わり。誰も入っていない色
HUD_OBJ, DONE_OBJ, BAR = "mau_tasks", "mau_done", "mineamongus:tasks"
HUD_FN, SETUP_FN = "human_hud", "human_setup"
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


def _bak(p: Path) -> Path:
    return p.with_name(p.name + BAK)


def _load_marker(functions_dir: Path) -> Optional[Dict]:
    marker = functions_dir / MARKER
    return json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else None


def _save_marker(functions_dir: Path, info: Mapping) -> None:
    (functions_dir / MARKER).write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")


def _edit(functions_dir: Path, info: Dict, rel: str, new: str) -> bool:
    """ファイルを書き換える。初めて変えるときだけ中身を .human_bak に控え、info["files"] に足す"""
    p = functions_dir / rel
    old = p.read_text(encoding="utf-8")
    if new == old:
        return False
    if rel not in info["files"]:
        _bak(p).write_text(old, encoding="utf-8")
        info["files"].append(rel)
    p.write_text(new, encoding="utf-8")
    return True


def restore_datapack(functions_dir) -> Optional[Dict]:
    """前の試合で人間のために変えたところを元に戻す。戻したら {"slot", "name", "files", ...} を返す"""
    functions_dir = Path(functions_dir)
    info = _load_marker(functions_dir)
    if info is None:
        return None
    pat = _word(info["name"])
    for rel in info.get("files", []):
        p = functions_dir / rel
        bak = _bak(p)
        if bak.exists():
            p.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()
        elif p.exists():      # 控えを残さなかった前の版：名前だけ戻す
            p.write_text(pat.sub(info["slot"], p.read_text(encoding="utf-8")), encoding="utf-8")
    for rel in info.get("created", []):
        p = functions_dir / rel
        if p.exists():
            p.unlink()
    (functions_dir / MARKER).unlink()
    return info


def patch_datapack(functions_dir, slot: str, name: str) -> List[str]:
    """枠の名前を人間の名前に変える。変えたファイル（functions_dir からの相対パス）を返す"""
    functions_dir = Path(functions_dir)
    restore_datapack(functions_dir)
    pat = _word(slot)
    info = {"slot": slot, "name": name, "files": [], "created": []}
    for p in _files(functions_dir):
        rel = str(p.relative_to(functions_dir))
        _edit(functions_dir, info, rel, pat.sub(name, p.read_text(encoding="utf-8")))
    _save_marker(functions_dir, info)
    return list(info["files"])


# ── 人間の画面（サイドバー・bossbar）と、人間にだけ見えてしまう情報を隠す ──
_SAY = re.compile(r"^say (.*@s.*)$", re.M)
_LIST = re.compile(r"^(scoreboard objectives setdisplay) list (mission\d+)([ \t\r]*)$", re.M)


def say_as_tellraw(text: str, name: str) -> str:
    """say <文>（@s を含む）→ 同じ文字列「[@s] 文」を人間以外に送る tellraw"""
    parts: List = [{"text": "["}, {"selector": "@s"}, {"text": "] "}]
    for i, chunk in enumerate(text.split("@s")):
        if i:
            parts.append({"selector": "@s"})
        if chunk:
            parts.append({"text": chunk})
    return f"tellraw @a[name=!{name}] " + json.dumps(parts, ensure_ascii=False)


def hide_leaks(text: str, name: str) -> str:
    text = _SAY.sub(lambda m: say_as_tellraw(m.group(1), name), text)
    return _LIST.sub(lambda m: f"{m.group(1)} {LIST_SLOT} {m.group(2)}{m.group(3)}", text)


def _entry(mark: str, num: int, room: Optional[str]) -> str:
    """サイドバーの 1 行（スコアの名前。空白は使えず 40 文字まで）"""
    label = f"{mark}{num}番" + (f":{room}" if room else "")
    return re.sub(r"\s+", "_", label)[:40]


def hud_functions(name: str, role: str, tasks: Sequence[int], rooms: Optional[Mapping[int, Optional[str]]] = None,
                  teammate: Optional[str] = None) -> Dict[str, str]:
    """human_setup（試合の始めに 1 回）と human_hud（毎 tick）の中身"""
    rooms = rooms or {}
    tasks = [int(t) for t in tasks or []]
    crew = role == "crewmate"
    title = {"text": "あなたのタスク" if crew else "偽装用タスク（やるふり）", "color": "gold", "bold": True}
    setup = [
        f"team add {HUD_TEAM}", f"team modify {HUD_TEAM} color {HUD_COLOR}", f"team join {HUD_TEAM} {name}",
        f"team add {BOT_TEAM}", f"team modify {BOT_TEAM} nametagVisibility never",
        f"team modify {BOT_TEAM} seeFriendlyInvisibles false", f"team join {BOT_TEAM} @a[name=!{name}]",
        f"scoreboard objectives add {HUD_OBJ} dummy " + json.dumps(title, ensure_ascii=False),
        f"scoreboard objectives add {DONE_OBJ} dummy",
        f"scoreboard objectives setdisplay sidebar.{'team.' + HUD_COLOR} {HUD_OBJ}",
    ]
    hud = [
        f"execute if entity @a[name={name},team=!{HUD_TEAM}] run team join {HUD_TEAM} {name}",
        f"team join {BOT_TEAM} @a[name=!{name},team=]",
    ]
    if crew:
        n = len(tasks)
        setup += [f"bossbar add {BAR} " + json.dumps({"text": f"タスク 0/{n}"}, ensure_ascii=False),
                  f"bossbar set {BAR} max {max(n, 1)}", f"bossbar set {BAR} color green",
                  f"bossbar set {BAR} players {name}"]
        hud.append(f"scoreboard players set {name} {DONE_OBJ} 0")
        for t in tasks:
            todo, done, room = _entry("□", t, rooms.get(t)), _entry("✔", t, rooms.get(t)), rooms.get(t)
            setup.append(f"scoreboard players set {todo} {HUD_OBJ} {t}")
            hud += [
                f"execute if score {name} mission{t} matches 1.. if score {todo} {HUD_OBJ} matches"
                f" -2147483648.. run scoreboard players reset {todo} {HUD_OBJ}",
                f"execute if score {name} mission{t} matches 1.. run scoreboard players set {done} {HUD_OBJ} {t}",
                f"execute if score {name} mission{t} matches 1.. run scoreboard players add {name} {DONE_OBJ} 1",
            ]
        bar_name = [{"text": "タスク "}, {"score": {"name": name, "objective": DONE_OBJ}}, {"text": f"/{n}"}]
        hud += [f"execute store result bossbar {BAR} value run scoreboard players get {name} {DONE_OBJ}",
                f"bossbar set {BAR} name " + json.dumps(bar_name, ensure_ascii=False),
                f"bossbar set {BAR} players {name}"]
    else:
        for t in tasks:
            setup.append(f"scoreboard players set {_entry('・', t, rooms.get(t))} {HUD_OBJ} {t}")
        if teammate:
            setup.append(f"scoreboard players set 相方:{teammate} {HUD_OBJ} 0")
    return {SETUP_FN: "\n".join(setup) + "\n", HUD_FN: "\n".join(hud) + "\n"}


def patch_hud(functions_dir, name: str, role: str, tasks: Sequence[int],
              rooms: Optional[Mapping[int, Optional[str]]] = None, teammate: Optional[str] = None) -> Dict[str, int]:
    """patch_datapack のあとに呼ぶ。人間に見えてしまう通知を隠し、人間の画面の関数を足す。数を返す"""
    functions_dir = Path(functions_dir)
    info = _load_marker(functions_dir) or {"slot": name, "name": name, "files": [], "created": []}
    info.setdefault("created", [])
    out = {"say": 0, "list": 0, "tick": 0}
    for p in _files(functions_dir):
        rel = str(p.relative_to(functions_dir))
        text = p.read_text(encoding="utf-8")
        out["say"] += len(_SAY.findall(text))
        out["list"] += len(_LIST.findall(text))
        _edit(functions_dir, info, rel, hide_leaks(text, name))
    tick = functions_dir / "tick.mcfunction"
    if tick.exists():
        text = tick.read_text(encoding="utf-8")
        _edit(functions_dir, info, "tick.mcfunction", text.rstrip("\n") + f"\nfunction mypack:{HUD_FN}\n")
        out["tick"] = 1
    for fn, body in hud_functions(name, role, tasks, rooms, teammate).items():
        rel = f"{fn}.mcfunction"
        (functions_dir / rel).write_text(body, encoding="utf-8")
        if rel not in info["created"]:
            info["created"].append(rel)
    _save_marker(functions_dir, info)
    return out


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
        lines.append("右のサイドバーにいつでも出ている" + ("（終わったら ✔。上のバーが進み具合）" if not fake else ""))
    lines.append("会議ではチャット（T キー）で話す。投票はホットバーのアイテムを選んで右クリック")
    return lines


def tellraw_commands(name: str, lines: Sequence[str]) -> List[str]:
    """人間だけに見えるメッセージ（tellraw）のサーバーコマンド"""
    out = [f"tellraw {name} " + json.dumps({"text": "──── MineAmongUs ────", "color": "gold"}, ensure_ascii=False)]
    for i, line in enumerate(lines):
        out.append(f"tellraw {name} " + json.dumps({"text": line, "color": "yellow" if i == 0 else "white"},
                                                  ensure_ascii=False))
    return out
