"""命令行入口。"""


def _launch():
    from ..entry import main

    return main()


def register_system(services):
    if services.surface == "runtime":
        services.provide("launch", _launch)
