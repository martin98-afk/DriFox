"""桌面唤醒偏好。启动恢复和显式开关均不触发锁屏。"""

import sys

from ..dependencies import base_settings
from . import lock_screen_remote


def apply(enabled: bool):
    if type(enabled) is not bool:
        raise ValueError("无效的唤醒设置")
    manager = lock_screen_remote.get_lock_screen_remote_manager()
    if not enabled:
        manager.disable()
    elif not manager.enable(lock_now=False, keep_display_on=True)["enabled"]:
        if sys.platform == "linux":
            raise RuntimeError("无法保持唤醒，请检查 systemd-inhibit 和登录会话权限。")
        raise RuntimeError("系统未接受保持唤醒请求，请检查电源设置。")


def restore():
    if sys.platform in ("win32", "darwin", "linux"):
        cfg = base_settings()
        item = cfg.lock_screen_remote_enabled
        if item.value is True:
            try:
                apply(True)
            except RuntimeError:
                cfg.set(item, False, save=True)
                raise


def release():
    if sys.platform in ("win32", "darwin", "linux"):
        apply(False)
