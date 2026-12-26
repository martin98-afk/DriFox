"""本地聊天绘制能力。外部宿主仍由启动者显式声明实验版本。"""

import os


def history_frames_enabled():
    explicit = os.getenv("DRIFOX_STAGE17")
    if explicit is not None:
        return explicit == "1"
    return not os.getenv("DRIFOX_SERVO_HOST") or os.getenv("DRIFOX_STAGE18") == "1"


def adaptive_canvas_enabled():
    return history_frames_enabled() and os.getenv("DRIFOX_STAGE18") == "1"
