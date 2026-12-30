"""仅在一轮差异探测内复用注册快照，不缓存跨轮或重载后的结果。"""

from collections.abc import Callable, Iterable, Set
from functools import cache

PROBED = ("providers", "services", "tools", "ui")


def find_missing(plugins: Iterable, disabled: Set[str], registered: Callable) -> dict[str, list[str]]:
    missing = {}
    for plugin in plugins:
        if plugin.load_blocked or plugin.disabled_by_user:
            continue
        name = plugin.name
        components = plugin.components or {}
        absent = [
            key
            for key in PROBED
            if components.get(key) and f"{name}:{key}" not in disabled and registered(name, key) is False
        ]
        if absent:
            missing[name] = absent
    return missing


def make_probe(sources, single, on_error):
    """批量组件每轮读取一次。服务和界面的单项查询保留各自的就绪判断。"""

    @cache
    def snapshot(key):
        try:
            return sources(key)
        except Exception as exc:
            on_error(key, exc)
            return None

    def registered(name, key):
        if key in ("tools", "providers"):
            names = snapshot(key)
            return None if names is None else name in names
        try:
            return single(name, key)
        except Exception as exc:
            on_error(f"{name}/{key}", exc)
            return None

    return registered
