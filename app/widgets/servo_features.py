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
    """启动前只允许显式选择。就绪后的绘制还要核验宿主能力。"""
    return os.getenv("DRIFOX_STAGE20") == "1" and scene_rows_enabled()
