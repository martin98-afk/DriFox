"""独立插件引擎。导入包本身不会发现插件、初始化注册表或修改 sys.path。"""

from typing import TYPE_CHECKING

from .distribution import configure

if TYPE_CHECKING:
    from .async_lifecycle import AsyncFork, UpdateSupersededError
    from .context import Context, Fork, Service
    from .manager import PluginManager

__all__ = ["AsyncFork", "Context", "Fork", "PluginManager", "Service", "UpdateSupersededError", "configure"]


def __getattr__(name):
    if name in {"AsyncFork", "UpdateSupersededError"}:
        from . import async_lifecycle

        return getattr(async_lifecycle, name)
    if name in {"Context", "Service", "Fork"}:
        from . import context

        return getattr(context, name)
    if name == "PluginManager":
        from .manager import PluginManager

        return PluginManager
    raise AttributeError(name)
