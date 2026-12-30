"""只要求两个 Zero 契约，不导入具体的窗口和插件宿主。"""

from drifox_zero.application import optional


def start(*, preview, resolve=optional):
    frontend = resolve("frontend.desktop")
    runtime = resolve("desktop.runtime")
    for role, service in (("frontend.desktop", frontend), ("desktop.runtime", runtime)):
        if not service:
            raise RuntimeError(f"Zero 桌面缺少契约实现 {role}")
    return frontend(runtime=runtime, instance="DrifoxZeroPreview" if preview else "Drifox")
