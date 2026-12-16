import subprocess
import sys
import threading
import time

from mineland.aria.shutdown import close_with_timeout, sim_processes


class _NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _env(close):
    mf = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    srv = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    sim = _NS(bridge=_NS(mineflayer_manager=_NS(process=mf)), server_manager=_NS(process=srv))
    return _NS(sim=sim, close=close), mf, srv


def test_hanging_close_is_abandoned_and_processes_killed():
    hold = threading.Event()
    env, mf, srv = _env(lambda: hold.wait(30))
    msgs = []
    t0 = time.time()
    assert close_with_timeout(env, timeout=0.5, log=msgs.append) == "timeout"
    assert time.time() - t0 < 5
    assert mf.wait(timeout=5) is not None and srv.wait(timeout=5) is not None
    assert "終わらない" in msgs[0]
    hold.set()


def test_normal_close_and_error():
    env, mf, srv = _env(lambda: None)
    assert close_with_timeout(env, timeout=5) == "closed"
    assert mf.wait(timeout=5) is not None          # close() のあとに残っていても止める

    def boom():
        raise RuntimeError("x")
    env, mf, srv = _env(boom)
    assert close_with_timeout(env, timeout=5) == "error"
    assert srv.wait(timeout=5) is not None


def test_missing_sim_is_fine():
    assert sim_processes(object()) == []
    assert close_with_timeout(_NS(close=lambda: None), timeout=1) == "closed"
