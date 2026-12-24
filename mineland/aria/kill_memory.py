"""探索中のインポスターに「自分がしたキル」を見せる（--condition parity / full で入る。--no-kill-memory で外す。②）。

公式の Aria は、成功したキルを memory の "kill" の欄に書くが、その欄はどの判断にも渡らない（planner に渡るのは見送ったキルだけ）。
死亡者の一覧には名前しか出ないので、探索中のインポスターは、死んだ人を自分がキルしたのかがわからない。parity の試合（21 キル）では、
キルの後の計画の理由で自分のキルに触れたのは 168 回中 1 回だった。人間は自分のしたことを覚えているので、事実だけを見せる。

  - 相手・部屋・何秒前か・死体が通報されたか（誰に、何回目の会議で）。会議の後も、試合の終わりまで見せる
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
        if r.get("kind") in ("kill", "kill_shared", "meeting_start"):
            out.append(r)
    return out


def kills_text(rows: Sequence[dict], tick: int, me: str = "") -> Optional[str]:
    meetings = [r for r in rows if r["kind"] == "meeting_start"]
    lines = []
    for r in rows:
        d = r.get("data") or {}
        if r["kind"] not in ("kill", "kill_shared") or not d.get("victim"):
            continue
        t, victim = int(r.get("tick", 0)), d["victim"]
        after = [m for m in meetings if int(m.get("tick", 0)) >= t]
        found = next((m["data"] for m in after if (m.get("data") or {}).get("victim") == victim), None)
        if found:
            by = "you" if found.get("reporter") == me else (found.get("reporter") or "someone")
            state = f"body reported by {by} (meeting {found.get('meeting', '?')})"
        elif after:
            state = "a meeting was held since, but this body was not the one reported"
        else:
            state = "body not reported yet"
        verb = "attacked together with your teammate" if r["kind"] == "kill_shared" else "killed"
        lines.append(f"  You {verb}: {victim}, in {_place(d.get('place') or r.get('place'))}, "
                     f"{max(0, tick - t) // TICKS_PER_SEC} s ago; {state}")
    return "\n".join([HEAD] + lines) if lines else None


def _purpose(a, k) -> Optional[str]:
    return a[0] if a else k.get("module_name")


def _wrap(name: str, sb: Any, path: Path) -> bool:
    orig = getattr(sb, "summarize_for_context", None)
    if not callable(orig) or getattr(orig, "_kill_memory", False):
        return False
    warned = []

    def summarize_for_context(*a, **k):
        text = orig(*a, **k)
        if _purpose(a, k) not in PURPOSES or not isinstance(text, str):
            return text
        try:
            line = kills_text(read_rows(path), int(getattr(sb, "tick", 0) or 0), name)
        except Exception as e:  # noqa: BLE001  見せられなくても試合は止めない
            if not warned:
                warned.append(True)
                print(f"[KillMemory] {name}: 自分のキルを見せられなかった（{type(e).__name__}: {e}）")
            return text
        return f"{text}\n{line}" if line else text

    summarize_for_context.__dict__.update(getattr(orig, "__dict__", {}))   # ほかの部品の印（_human_view など）を引き継ぐ
    summarize_for_context._kill_memory = True  # type: ignore[attr-defined]
    sb.summarize_for_context = summarize_for_context
    return True


def install(agents: Sequence[Any], history_dir: Any) -> List[str]:
    """インポスターだけに取り付ける"""
    done = []
    for a in agents:
        sb, name = getattr(a, "state_builder", None), getattr(a, "bot_name", "?")
        if getattr(a, "role", None) == "imposter" and sb is not None \
                and _wrap(name, sb, Path(history_dir) / "system" / name / "history.jsonl"):
            done.append(name)
    return done
