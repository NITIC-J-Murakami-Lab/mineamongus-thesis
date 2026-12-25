"""見張り（surveillance）の向きを直す（既定で入る。--official-surveillance で公式のまま）。

公式の SurveillanceModule は「後ろ」（今の向き + π）を見てから「前」（今の向き + 0）を見る。
ところが「前」の向きは、後ろを向いた後の向きから測るので、0 では振り向いたまま、同じ方向を 2 回見ていた
（game3 の Martin は、2 回とも背中側だけを見て「誰もいない」と判断し、元の向きの側は見ていなかった）。
「前」も + π にして、元の向きに戻ってから見るようにする。
"""

from __future__ import annotations

import math
from typing import Any

OFFICIAL_DIRS = [("behind", math.pi), ("forward", 0.0)]
FIXED_DIRS = [("behind", math.pi), ("forward", math.pi)]


def install(module: Any = None, enable: bool = True) -> bool:
    """surveillance_module._SCAN_DIRS を書き換える（中身を入れ替えるので、読み込み済みの参照にも効く）"""
    if module is None:
        from mineland.aria.modules import surveillance_module as module  # 公式実装（Docker の中）
    dirs = getattr(module, "_SCAN_DIRS", None)
    if not isinstance(dirs, list) or [d[0] for d in dirs] != ["behind", "forward"]:
        return False
    dirs[:] = FIXED_DIRS if enable else OFFICIAL_DIRS
    return True
