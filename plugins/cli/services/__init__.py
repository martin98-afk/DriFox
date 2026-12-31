"""命令行入口。"""


def _launch():
    from ..entry import main

    return main()


def _register_entries(pool):
    pool["interaction.entry.register"]("cli", _launch)


def register_system(services):
    if services.surface == "runtime":
        services.provide("register_entries", _register_entries)
