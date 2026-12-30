"""入口在运行时发布，发现插件时不加载 Qt。"""


def launch(*, preview=False):
    from ..composition import start

    return start(preview=preview)


def register_system(services):
    if services.surface == "runtime":
        services.provide("launch", launch)
