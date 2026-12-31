"""独立插件引擎。导入包本身不会发现插件、初始化注册表或修改 sys.path。"""

from typing import TYPE_CHECKING

from .distribution import configure

if TYPE_CHECKING:
    from .async_lifecycle import AsyncFork, UpdateSupersededError, run, standalone_loop
    from .capabilities.direct import direct
    from .context import Context, Fork, Service
    from .manager import PluginManager
    from .project import ServiceProject

__all__ = [
    "AsyncFork",
    "Context",
    "Fork",
    "PluginManager",
    "Service",
    "ServiceProject",
    "UpdateSupersededError",
    "configure",
    "direct",
    "run",
    "standalone_loop",
]


def __getattr__(name):
    if name == "direct":
        from .capabilities.direct import direct

        return direct
    if name in {"AsyncFork", "UpdateSupersededError", "run", "standalone_loop"}:
        from . import async_lifecycle

        return getattr(async_lifecycle, name)
    if name in {"Context", "Service", "Fork"}:
        from . import context

        return getattr(context, name)
    if name == "PluginManager":
        from .manager import PluginManager

        return PluginManager
    if name == "ServiceProject":
        from .project import ServiceProject

        return ServiceProject
    raise AttributeError(name)
