"""独立插件引擎。导入包本身不会发现插件、初始化注册表或修改 sys.path。"""

from .distribution import configure

__all__ = ["Context", "Fork", "PluginManager", "Service", "configure"]


def __getattr__(name):
    if name in {"Context", "Service", "Fork"}:
        from . import context

        return getattr(context, name)
    if name == "PluginManager":
        from .manager import PluginManager

        return PluginManager
    raise AttributeError(name)
