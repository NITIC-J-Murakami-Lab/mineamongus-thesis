"""試合の終わりの片付け（mland.close()）を、時間を区切って行う。

公式の MineLand の close() は、ボット（mineflayer）と Minecraft サーバーを止める。ここで止まってしまうことがあり
（VM で、結果を書いたあと close() から戻らず、プロセスが半日残った）、そのあいだ公式の mineflayer_manager の
出力を読むスレッドが、空の行を読み続けて CPU を使い続けていた。

close_with_timeout() は close() を別のスレッドで動かし、timeout 秒で終わらなければ待つのをやめて、
ボットとサーバーのプロセスを止める。記録係（RecordingEnv）は close() の最初に記録を仕上げてから
公式の close() を呼ぶので、そこで止まっても記録は欠けない。
"""

from __future__ import annotations

import threading
from typing import Any, Callable, List, Optional


def _get(obj: Any, *names: str) -> Any:
    for n in names:
        if obj is None:
            return None
        try:
            obj = getattr(obj, n)
        except Exception:
            return None
    return obj


def sim_processes(env: Any) -> List[Any]:
    """env の後ろにあるボット（mineflayer）と Minecraft サーバーのプロセス（subprocess.Popen）"""
    out = []
    for path in (("sim", "bridge", "mineflayer_manager", "process"), ("sim", "server_manager", "process")):
        p = _get(env, *path)
        if p is not None and hasattr(p, "poll"):
            out.append(p)
    return out


def kill_processes(procs: List[Any]) -> int:
    """まだ動いているプロセスを止める。止めた数を返す"""
    n = 0
    for p in procs:
        try:
            if p.poll() is None:
                p.kill()
                n += 1
        except Exception:
            pass
    return n


def close_with_timeout(env: Any, timeout: float = 60.0, log: Optional[Callable[[str], None]] = None) -> str:
    """env.close() を timeout 秒まで待つ。"closed"・"error"・"timeout" のどれかを返す"""
    say = log or (lambda m: None)
    procs = sim_processes(env)      # close() の途中で属性が消えても止められるように、先に控える
    box: dict = {}

    def run():
        try:
            env.close()
            box["ok"] = True
        except BaseException as e:  # noqa: BLE001  片付けの失敗で試合の終わりを止めない
            box["err"] = e

    t = threading.Thread(target=run, name="mland-close", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        n = kill_processes(procs)
        say(f"[Shutdown] 片付け（mland.close）が {timeout:g} 秒で終わらないので、待たずに終える"
            f"（ボット・サーバーのプロセスを {n} 個止めた）")
        return "timeout"
    if "err" in box:
        kill_processes(procs)
        say(f"[Shutdown] 片付けでエラー（{type(box['err']).__name__}: {box['err']}）")
        return "error"
    kill_processes(procs)          # close() が戻っても残っていれば止める
    return "closed"
