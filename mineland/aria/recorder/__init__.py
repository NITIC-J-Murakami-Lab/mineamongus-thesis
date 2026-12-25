"""探索中の行動履歴を、エージェントごとのフォルダに追記する仕組み。

    RunHistory     試合フォルダ（agents/<名前>/history.log と system/）への書き出し
    ActionRecorder 観測を前の状態と比べて、日本語の行にする
    RecordingEnv   mland を包み、step() のたびに全員分を記録する

使い方と出力の形は README.md を参照。
"""

from .recorder import ActionRecorder, RecorderConfig
from .store import RunHistory
from .env_wrapper import RecordingEnv

__all__ = ["ActionRecorder", "RecorderConfig", "RunHistory", "RecordingEnv"]
