"""进程基础资源。只有启动入口会安装线程守卫，导入内核不产生 Qt 副作用。"""


def _dispatcher():
    from ..utils.info_bar_guard import post_to_main

    return post_to_main


def _diagnostics(plugin):
    from ..capabilities.execution import snapshot

    return snapshot(plugin)


def _cache_directory():
    from pathlib import Path

    from ..utils.app_paths import get_app_data_dir

    return Path(get_app_data_dir()) / "cache"


def register_system(services):
    if services.surface == "runtime":
        from ..utils.preferences import bind_worker, open_owner

        services.provide("preference_owner", open_owner)
        services.provide("bind_preferences", bind_worker)
        services.provide("cache_directory", _cache_directory)
        services.provide("dispatcher", _dispatcher)
        services.provide("diagnostics", _diagnostics)
        from .api import register as register_api

        register_api(services)
        return

    if services.surface == "ui":
        from ..capabilities.ui_core import register
    elif services.surface == "tool":
        from ..capabilities.tool_core import register
    else:
        return

    register(services)
