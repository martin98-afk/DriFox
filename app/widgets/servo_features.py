"""本地聊天绘制能力。外部宿主仍由启动者显式声明实验版本。"""

import os


def history_frames_enabled():
    explicit = os.getenv("DRIFOX_STAGE17")
    if explicit is not None:
        return explicit == "1"
    return not os.getenv("DRIFOX_SERVO_HOST") or os.getenv("DRIFOX_STAGE18") == "1"


def scene_rows_enabled():
    """本机共享聊天默认启用原图调度，外部宿主仍要求显式选择。"""
    if not history_frames_enabled() or os.getenv("DRIFOX_STAGE18", "1") != "1":
        return False
    return os.getenv("DRIFOX_STAGE19", "0" if os.getenv("DRIFOX_SERVO_HOST") else "1") == "1"


def session_rows_enabled():
    """本机默认使用会话原图。外部版本需显式开启，绘制前仍核验就绪通知。"""
    default = "0" if os.getenv("DRIFOX_SERVO_HOST") else "1"
    return scene_rows_enabled() and os.getenv("DRIFOX_STAGE20", default) == "1"
