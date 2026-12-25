"""実験の条件（--condition）：公式からの変更を、①不具合の修正・②条件をそろえる・③戦略の追加の 3 つに分け、
組を名前 1 つで選ぶ。

    official  公式のまま                      比較の基準（O）
    fixed     ① 不具合の修正だけ              不具合が試合をどう歪めていたか（F）
    parity    ① + ② 人間と同じ条件            本筋（FP）。既定
    full      ① + ② + ③ 戦略の追加            おまけ・人間との対戦用（FPS）

④ 進め方・設定（--meeting・--floor・--realtime・--crew-tasks・--mission-ticks・--kill-cooldown など）は条件に含めず、
どの条件でも同じにしておく。

コマンドではっきり付けたオプションは、条件の値より優先する（そのときは起動時に知らせる）。

条件で切り替えられないもの：observation_utils.js（Docker に置いたファイル）の直し（向きの南北の逆転・死体を狙う高さ・
近くの死体は向きを問わない）は、どの条件でも入る。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CONDITIONS = ("official", "fixed", "parity", "full")
DEFAULT = "parity"


@dataclass(frozen=True)
class Item:
    dest: str                     # args の属性
    flags: Tuple[str, ...]        # この値を決めるコマンドのオプション（付いていたら条件より優先）
    values: Tuple[Any, ...]       # official, fixed, parity, full の順
    group: str                    # ① ② ③
    what: str


ITEMS: Tuple[Item, ...] = (
    # ① 不具合の修正
    Item("official_task_bugs", ("--official-task-bugs",), (True, False, False, False), "①",
         "データパックのタスク（キルで全員のタスクが止まる・3/4 番が始まらない）"),
    Item("official_report", ("--official-report",), (True, False, False, False), "①",
         "通報の JS（死体の真上まで歩けず右クリックしない）"),
    Item("official_surveillance", ("--official-surveillance",), (True, False, False, False), "①",
         "見張りの向き（後ろを 2 回見て前を見ない）"),
    Item("official_attack_ready", ("--official-attack-ready",), (True, False, False, False), "①",
         "アタック可能の表示（CT 1200 のころの数字）"),
    Item("official_fake_task", ("--official-fake-task",), (True, False, False, False), "①",
         "タスクのふり（偽タスクの座標が渡っていない）"),
    Item("official_sight", ("--official-sight",), (True, False, False, False), "①",
         "見え方の判定（observation_utils.js：向きの南北が逆・死体を狙う高さ・raycast の例外で見える扱い）"),
    Item("official_flee", ("--official-flee",), (True, False, False, False), "①",
         "キルの後に逃げると決めても、2 ステップ後に同じ死体の通報を聞かれて打ち消される（10% のはずの自己通報が半分以上になる）"),
    # ② 条件をそろえる
    Item("human_view", ("--human-view",), (False, False, True, True), "②",
         "人間と同じ見え方（見えている人と死体だけ・JS の bot も）"),
    Item("no_glance", ("--no-glance",), (True, True, False, False), "②",
         "立ち止まっている間の見回し"),
    Item("no_near_corpse", ("--no-near-corpse",), (True, True, False, False), "②",
         "通報できる距離（4 ブロック）の死体は向きを問わず見える（人間は立ち止まると見回す）"),
    Item("official_fake_list", ("--official-fake-list",), (True, True, False, False), "②",
         "インポスターの偽タスク（20 か所全部 → クルーと同じ数を配る。本家の Among Us と同じ）"),
    Item("official_progress", ("--official-progress",), (True, True, False, False), "②",
         "インポスターに見せるタスクの進み具合（正確な数 → 大まかな段階）"),
    Item("no_map_hint", ("--no-map-hint",), (True, True, False, False), "②",
         "探索中のマップの説明（部屋の座標・つながり。人間はマップが見え、会議では map.md を渡している）"),
    Item("no_room_memory", ("--no-room-memory",), (True, True, False, False), "②",
         "探索中に自分が最近いた部屋（直近 5 部屋と出てからの秒。人間は自分の足取りを覚えている）"),
    Item("no_kill_memory", ("--no-kill-memory",), (True, True, False, False), "②",
         "インポスターに、探索中も自分のしたキルを見せる（相手・部屋・何秒前・通報されたか。人間は自分のしたことを覚えている）"),
    Item("no_kill_witness", ("--no-kill-witness",), (True, True, False, False), "②",
         "キルを目の前で見たクルーに、誰が殺したかを知らせて通報するかを考えさせる。犯人には、見えていたクルーを「見られたかもしれない」と記録"),
    Item("official_emergency", ("--official-emergency",), (True, True, False, False), "②",
         "緊急会議を開く判断（自分の信頼度・前の会議・自分の記録も見る。信頼度が大きく下がったときも考える。1 人 1 回まで）"),
    Item("kill_style", ("--kill-style",), ("vlm", "vlm", "hunt", "hunt"), "②",
         "キルを 1 つの JS で（追って振り向き、目撃者がいなければキル。決まりは公式と同じで、考え直さずに続けて動く）"),
    # ③ 戦略の追加
    Item("no_shadow", ("--no-shadow",), (True, True, True, False), "③",
         "目撃者がいたら距離をあけて尾行し、一人になったらキル"),
    Item("kill_escape", ("--no-kill-escape",), (False, False, False, True), "③",
         "キルの後に現場から逃げ、しばらく近づかない"),
    Item("official_kill_flow", ("--official-kill-flow",), (True, True, True, False), "③",
         "尾行の後に探索へ変えない"),
    Item("official_explore", ("--official-explore",), (True, True, True, False), "③",
         "インポスターの巡回（タスクの場所を候補に見せる）"),
    Item("no_follow_watch", ("--no-follow-watch",), (True, True, True, False), "③",
         "一緒にいた人の記録（同行）を LLM に見せ、history.log に残す"),
)


def _given(flags: Sequence[str], argv: Sequence[str]) -> bool:
    return any(a == f or a.startswith(f + "=") for a in argv for f in flags)


def apply(args: Any, condition: str, argv: Sequence[str]) -> List[Dict[str, Any]]:
    """args を条件の値にする（argv ではっきり付けたものは残す）。1 項目 1 行の表を返す"""
    if condition not in CONDITIONS:
        raise ValueError(f"--condition は {', '.join(CONDITIONS)} のどれか（{condition}）")
    k = CONDITIONS.index(condition)
    rows = []
    for it in ITEMS:
        want = it.values[k]
        given = _given(it.flags, argv)
        if not given:
            setattr(args, it.dest, want)
        rows.append({"dest": it.dest, "group": it.group, "what": it.what, "value": getattr(args, it.dest),
                     "condition_value": want, "overridden": given and getattr(args, it.dest) != want})
    return rows


def on(row: Dict[str, Any]) -> bool:
    """その変更が入っているか（official_* / no_* は値が False のとき入る）"""
    d, v = row["dest"], row["value"]
    if d == "kill_style":
        return v == "hunt"
    if d.startswith("official_") or d.startswith("no_"):
        return not v
    return bool(v)


def render(condition: str, rows: List[Dict[str, Any]]) -> str:
    lines = [f"[Condition] 実験の条件：{condition}（①不具合の修正・②条件をそろえる・③戦略の追加）"]
    for r in rows:
        mark = "入" if on(r) else "－"
        note = "  ← コマンドのオプションで条件と違う値にした" if r["overridden"] else ""
        lines.append(f"[Condition]   {r['group']} {mark} {r['what']}{note}")
    return "\n".join(lines)


def save(path: Path, condition: str, rows: List[Dict[str, Any]], argv: Optional[Sequence[str]] = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"condition": condition, "items": [dict(r, on=on(r)) for r in rows]}
    if argv is not None:
        data["argv"] = list(argv)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
