"""探索中のインポスターに「自分がしたキル」を見せる（--condition parity / full で入る。--no-kill-memory で外す。②）。

公式の Aria は、成功したキルを memory の "kill" の欄に書くが、その欄はどの判断にも渡らない（planner に渡るのは見送ったキルだけ）。
死亡者の一覧には名前しか出ないので、探索中のインポスターは、死んだ人を自分がキルしたのかがわからない。parity の試合（21 キル）では、
キルの後の計画の理由で自分のキルに触れたのは 168 回中 1 回だった。人間は自分のしたことを覚えているので、事実だけを見せる。

  - 相手・部屋・何秒前か・死体が通報されたか（誰に、何回目の会議で）。会議の後も、試合の終わりまで見せる
  - 死体が見えているときは、それが自分のキルのものか（誰の死体か）を見せる。12/25 の試合で、Noah が Michael のキルした死体を
    「自分がキルした James」と思い込んだため。相方のキルのものなら「自分のではない」とだけ書く（誰の死体かは書かない）
  - どう動くべきかは書かない（「現場から離れろ」は kill_site.py の ③）
  - 元は記録係の本人の記録（system/<名前>/history.jsonl）。会議の AI が読む history.log と同じ中身になる
  - 見せるのは、計画・移動・タスク・通報・会議の前後の振り返り。会議の発言と投票には足さない（会議サーバーが history.log を渡している）
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, List, Optional, Sequence

PURPOSES = ("planning", "move", "mission", "report", "reflection")
TICKS_PER_SEC = 20
HEAD = "[YOUR KILLS] (what you did yourself; only you know this)"
_OUTSIDE = re.compile(r"^(.+?) の外の Hallway$")


def _place(place: Optional[str]) -> str:
    m = _OUTSIDE.match(place or "")
    return f"the Hallway near {m.group(1)}" if m else (place or "an unknown place")


def read_rows(path: Path) -> List[dict]:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return []
    out = []
    for line in data[: data.rfind(b"\n") + 1].decode("utf-8", errors="replace").splitlines():   # 書きかけの行は読まない
        if '"kill' not in line and '"meeting_start"' not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("kind") in ("kill", "kill_shared", "kill_near", "kill_witness", "meeting_start"):
            out.append(r)
    return out


def body_state(rows: Sequence[dict], t: int, victim: Optional[str], me: str = "") -> str:
    """tick t に死んだ victim の死体が、そのあと通報されたか"""
    after = [m for m in rows if m["kind"] == "meeting_start" and int(m.get("tick", 0)) >= t]
    found = next((m["data"] for m in after if (m.get("data") or {}).get("victim") == victim), None)
    if found:
        by = "you" if found.get("reporter") == me else (found.get("reporter") or "someone")
        return f"body reported by {by} (meeting {found.get('meeting', '?')})"
    if after:
        return "a meeting was held since, but this body was not the one reported"
    return "body not reported yet"


def _maybe_seen(rows: Sequence[dict], kill: dict) -> str:
    """見られたかもしれない相手（記録係が、本人の観測から決めたもの）"""
    d = kill.get("data") or {}
    parts = [f"{x['name']} was in your view " + ("at that moment" if not x.get("ago") else
             f"about {max(1, round(x['ago'] / TICKS_PER_SEC))} s before it") for x in d.get("maybe_seen_by") or []]
    parts += [f"{(r.get('data') or {}).get('player')} came into your view about "
              f"{max(1, round((r['data'].get('after') or 0) / TICKS_PER_SEC))} s after it"
              for r in rows if r["kind"] == "kill_near" and (r.get("data") or {}).get("victim") == d.get("victim")]
    return "; " + ", ".join(parts) + " (may have seen it)" if parts else ""


def kills_text(rows: Sequence[dict], tick: int, me: str = "") -> Optional[str]:
    lines = []
    for r in rows:
        d = r.get("data") or {}
        if r["kind"] not in ("kill", "kill_shared") or not d.get("victim"):
            continue
        t, victim = int(r.get("tick", 0)), d["victim"]
        state = body_state(rows, t, victim, me) + _maybe_seen(rows, r)
        verb = "attacked together with your teammate" if r["kind"] == "kill_shared" else "killed"
        lines.append(f"  You {verb}: {victim}, in {_place(d.get('place') or r.get('place'))}, "
                     f"{max(0, tick - t) // TICKS_PER_SEC} s ago; {state}")
    return "\n".join([HEAD] + lines) if lines else None


def _purpose(a, k) -> Optional[str]:
    return a[0] if a else k.get("module_name")


def bodies_text(name: str, state: Any, owner: Any) -> Optional[str]:
    """いま見えている死体が、自分のキルのものか"""
    me, lines = getattr(state, "own_position", None), []
    for c in getattr(state, "visible_corpses", None) or []:
        o = owner(name, c.position)
        if o is None or me is None:
            continue
        d = max(1, round(((c.position[0] - me[0]) ** 2 + (c.position[2] - me[2]) ** 2) ** 0.5))
        lines.append(f"  The body about {d} block(s) away: " + (f"{o[1]}, whom you killed" if o[0] else "not one of your kills"))
    return "\n".join(["[BODIES IN YOUR VIEW]"] + lines) if lines else None


def _wrap(name: str, sb: Any, path: Path, owner: Any = None) -> bool:
    orig = getattr(sb, "summarize_for_context", None)
    if not callable(orig) or getattr(orig, "_kill_memory", False):
        return False
    warned = []
    now: dict = {}
    update = getattr(sb, "update", None)
    if owner is not None and callable(update):
        def update_seen(game_state, *a, **k):
            now["state"] = game_state
            return update(game_state, *a, **k)
        update_seen.__dict__.update(getattr(update, "__dict__", {}))
        sb.update = update_seen

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        if _purpose(a, k) not in PURPOSES or not isinstance(text, str):
            return text
        try:
            line = kills_text(read_rows(path), int(getattr(sb, "tick", 0) or 0), name)
            seen = bodies_text(name, now["state"], owner) if "state" in now else None
        except Exception as e:  # noqa: BLE001  見せられなくても試合は止めない
            if not warned:
                warned.append(True)
                print(f"[KillMemory] {name}: 自分のキルを見せられなかった（{type(e).__name__}: {e}）")
            return text
        return "\n".join(x for x in (text, line, seen) if x)

    summarize_for_context.__dict__.update(getattr(orig, "__dict__", {}))   # ほかの部品の印（_human_view など）を引き継ぐ
    summarize_for_context._kill_memory = True  # type: ignore[attr-defined]
    sb.summarize_for_context = summarize_for_context
    return True


def install(agents: Sequence[Any], history_dir: Any, owner: Any = None) -> List[str]:
    """インポスターだけに取り付ける。owner は RecordingEnv.body_owner（死体が自分のキルのものか）"""
    done = []
    for a in agents:
        sb, name = getattr(a, "state_builder", None), getattr(a, "bot_name", "?")
        if getattr(a, "role", None) == "imposter" and sb is not None \
                and _wrap(name, sb, Path(history_dir) / "system" / name / "history.jsonl", owner):
            done.append(name)
    return done
