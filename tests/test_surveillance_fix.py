"""見張りの向き（mineland/aria/surveillance_fix.py）のテスト"""

import math
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mineland.aria import surveillance_fix as sf  # noqa: E402


def test_forward_turns_back_to_the_original_direction():
    dirs = [("behind", math.pi), ("forward", 0.0)]
    mod = NS(_SCAN_DIRS=dirs)
    assert sf.install(mod) is True
    assert mod._SCAN_DIRS is dirs                                   # 同じ list の中身を入れ替える
    assert sum(off for _, off in dirs) % (2 * math.pi) == 0         # 2 回回ると元の向き
    assert sf.install(mod, enable=False) and dirs[1] == ("forward", 0.0)
    assert sf.install(NS(_SCAN_DIRS=[("left", 1.0)])) is False      # 形が違えば触らない
