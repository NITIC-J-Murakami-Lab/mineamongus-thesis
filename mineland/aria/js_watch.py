"""行動の JS が 30 秒で打ち切られるとき、誰の・どのモードの・何の JS かをログに出す（調べるためだけ。試合は変えない）。

公式の bot_manager.js（runCodeByOrder）は、行動の JS を 30 秒で打ち切る（Promise.race）。打ち切ると pathfinder の目標を消し、
操作を止める。ただし出るログは `catched after eval Error: Code execution timeout after 30 seconds` だけで、どの JS かが分からない
（game4 で 27 回、game5 で 19 回）。

また bot_manager は、行動を中断する（interruptBotByOrder）と、その JS の中の `bot` を undefined にする。中断された JS の
打ち切りは、ログは出るが何もしない（害がない）。一方、中断されずに新しい JS が送られたとき（runCodeByOrder は前の JS を
止めない）は、古い JS の打ち切りが、新しい JS の pathfinder の目標を消してしまう。

そこで、行動の JS をいちばん外側で包み、WARN_MS たっても終わっていなければ [JSTimeout] を出す。
  running     いちばん新しい JS がまだ動いている → 30 秒で打ち切られ、目標が消される
  superseded  新しい JS が送られたのに、止められずに残っている → 打ち切りのとき新しい JS の目標を消す（害がある）
  aborted     中断済み（bot が undefined） → 打ち切りのログは出るが害はない
ほかに、そのときのモード・JS の関数名・位置・pathfinder が動いているか・目標・経った秒数を出す。
集計：grep '\\[JSTimeout\\]' main.log
"""

from __future__ import annotations

import json
import re
from typing import Any, List, Sequence

WARN_MS = 29000
_MARK = "// [js_watch]"
_FN = re.compile(r"async\s+function\s+(\w+)")


def label_of(code: str) -> str:
    m = _FN.search(code)
    if m:
        return m.group(1)
    for line in code.splitlines():
        line = line.strip()
        if line and not line.startswith("//") and line not in ("{", "}"):
            return line[:60]
    return "?"


def wrap(code: str, mode: str = "", warn_ms: int = WARN_MS) -> str:
    if not isinstance(code, str) or not code.strip() or _MARK in code:
        return code
    info = json.dumps(f"mode={mode or '?'} js={label_of(code)}", ensure_ascii=False)
    return (
        f"{_MARK}\n"
        "const __jwBot = bot, __jwMe = bot.username, __jwT0 = Date.now();\n"
        "__jwBot.__jsSeq = (__jwBot.__jsSeq || 0) + 1;\n"
        "const __jwSeq = __jwBot.__jsSeq;\n"
        "const __jwTimer = setTimeout(() => {\n"
        "  try {\n"
        "    const b = __jwBot, e = b.entity;\n"
        "    const state = (typeof bot === 'undefined' || !bot) ? 'aborted'\n"
        "      : (b.__jsSeq !== __jwSeq ? 'superseded' : 'running');\n"
        "    const pf = b.pathfinder;\n"
        "    const goal = pf && pf.goal ? (pf.goal.constructor.name + ['x', 'y', 'z'].filter(k => typeof pf.goal[k] === 'number')\n"
        "      .map(k => ' ' + k + '=' + pf.goal[k].toFixed(1)).join('')) : 'none';\n"
        "    console.log('[JSTimeout] ' + __jwMe + ': ' + state + ' ' + " + info + " + ' t='\n"
        "      + ((Date.now() - __jwT0) / 1000).toFixed(0) + 's pos=' + (e ? e.position.x.toFixed(1) + ',' + e.position.y.toFixed(1)\n"
        "      + ',' + e.position.z.toFixed(1) : '?') + ' moving=' + !!(pf && pf.isMoving && pf.isMoving()) + ' goal=' + goal\n"
        "      + ' newer=' + (b.__jsSeq - __jwSeq));\n"
        "  } catch (err) {}\n"
        f"}}, {int(warn_ms)});\n"
        "try {\n"
        f"{code}\n"
        "} finally { clearTimeout(__jwTimer); }\n"
    )


def _wrap_run(agent: Any) -> bool:
    orig = getattr(agent, "run", None)
    if not callable(orig) or getattr(orig, "_js_watch", False):
        return False

    def run(*a, **k):
        action = orig(*a, **k)
        code = getattr(action, "code", None)
        if isinstance(code, str) and code.strip():
            try:
                action.code = wrap(code, str(getattr(agent, "_last_mode", "") or ""))
            except Exception:
                pass
        return action

    run._js_watch = True  # type: ignore[attr-defined]
    for mark in ("_human_view", "_crew_watch", "_kill_site"):    # 下の包みの印を引き継ぐ
        if getattr(orig, mark, False):
            setattr(run, mark, True)
    agent.run = run
    return True


def install(agents: Sequence[Any]) -> List[str]:
    """全員の agent.run のいちばん外側に付ける（ほかの包みを全部付けた後に呼ぶ）"""
    return [getattr(a, "bot_name", "?") for a in agents if _wrap_run(a)]
