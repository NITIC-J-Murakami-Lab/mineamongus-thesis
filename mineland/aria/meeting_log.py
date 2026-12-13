"""会議の発言と投票を、試合のスクリプトの側で必ず残す（--meeting aria でも brain でも同じ形）。

各エージェントの meeting_module・vote_module を包み、返ってきた発言（metadata["said"]）と
投票先（metadata["voted_for"]）を書き出す。会議サーバーの記録（system/brain/meetings_master.md）は
サーバーにつながったときしか残らないので、こちらを正本にする。

    <history_root>/system/meetings.jsonl   1発言・1票ごとに1行（分析用）
    <history_root>/system/meetings.md      会議ごとの表（人が読む）
    main.log / <名前>.log                  "[MeetingLog] 会議N Steve: …" の1行

エージェントには見せない（system の下に置く）。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, List, Optional

_lock = threading.Lock()


class MeetingLog:
    def __init__(self, root: Path, tick_fn: Callable[[], Any], meeting_fn: Callable[[], Any]):
        self.dir = Path(root) / "system"
        self.tick_fn = tick_fn
        self.meeting_fn = meeting_fn
        self.rows: List[dict] = []

    def add(self, kind: str, who: str, text: str, source: str) -> dict:
        try:
            tick = self.tick_fn()
        except Exception:
            tick = None
        try:
            meeting = self.meeting_fn()
        except Exception:
            meeting = None
        rec = {"tick": tick, "meeting": meeting, "kind": kind, "who": who, "text": text, "source": source}
        with _lock:
            self.rows.append(rec)
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "meetings.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            (self.dir / "meetings.md").write_text(render_md(self.rows), encoding="utf-8")
        label = "発言" if kind == "speak" else "投票"
        print(f"[MeetingLog] 会議{meeting if meeting is not None else '?'} {label} {who}: {text}（{source}）")
        return rec


def render_md(rows: List[dict]) -> str:
    out = ["# 会議の発言と投票", ""]
    cur = object()
    n = 0
    for r in rows:
        if r.get("meeting") != cur:
            cur, n = r.get("meeting"), 0
            out += ["", f"## 会議{cur if cur is not None else '?'}", "",
                    "| 順番 | tick | 種類 | 人 | 内容 | 誰が作ったか |", "|---|---|---|---|---|---|"]
        n += 1
        text = str(r.get("text", "")).replace("|", "｜").replace("\n", " ")
        kind = "発言" if r.get("kind") == "speak" else "投票"
        out.append(f"| {n} | {r.get('tick')} | {kind} | {r.get('who')} | {text} | {r.get('source')} |")
    return "\n".join(out).replace("\n\n\n", "\n\n") + "\n"


class _Wrap:
    """モジュールを包んで、run() の返り値の metadata を書き出す。ほかの属性はそのまま元のモジュールへ"""

    def __init__(self, inner: Any, log: MeetingLog, who: str, kind: str):
        self._inner, self._log, self._who, self._kind = inner, log, who, kind

    def run(self, *a, **k):
        res = self._inner.run(*a, **k)
        try:
            meta = (res or {}).get("metadata") or {}
            source = "brain" if meta.get("brain") else "aria"
            if self._kind == "speak" and meta.get("said"):
                self._log.add("speak", self._who, str(meta["said"]), source)
            elif self._kind == "vote" and meta.get("voted_for"):
                self._log.add("vote", self._who, str(meta["voted_for"]), source)
        except Exception as e:  # noqa: BLE001  記録の失敗で会議を止めない
            print(f"[MeetingLog] 書き出しに失敗した（{type(e).__name__}: {e}）")
        return res

    def __getattr__(self, name):
        return getattr(self._inner, name)


def install(agents: list, root: Path, tick_fn: Callable[[], Any], meeting_fn: Callable[[], Any],
            bridge: Any = None) -> MeetingLog:
    """会議サーバーの差し替え（install_brain）の後に呼ぶ。bridge（BrainBridge）を渡すと、会議モジュールを通らない
    自由発言（--floor free）の発言も残す（source は brain-free）"""
    log = MeetingLog(root, tick_fn, meeting_fn)
    if bridge is not None and hasattr(bridge, "on_speech"):
        bridge.on_speech = lambda who, text: log.add("speak", who, text, "brain-free")
    for a in agents:
        who = getattr(a, "bot_name", "?")
        if getattr(a, "meeting_module", None) is not None and not isinstance(a.meeting_module, _Wrap):
            a.meeting_module = _Wrap(a.meeting_module, log, who, "speak")
        if getattr(a, "vote_module", None) is not None and not isinstance(a.vote_module, _Wrap):
            a.vote_module = _Wrap(a.vote_module, log, who, "vote")
    return log


def meeting_no_from(recording_env: Any) -> Optional[int]:
    """記録係が数えている会議の番号（全員の中で一番大きいもの）"""
    recs = getattr(recording_env, "recorders", None) or {}
    nos = [getattr(r, "_meeting_no", 0) for r in recs.values()]
    return max(nos) if nos else None
