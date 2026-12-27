"""由已发现的插件组合公开契约。导入 SDK 不加载发布者实现。"""

from __future__ import annotations

from drifox_zero.distribution import bundled
from drifox_zero.live import LiveObject as LiveObject

_SYMBOLS = {}
_STABLE = set()


def _index_exports():
    for owner, info in bundled().items():
        exports = info["system_services"]
        for name, binding in exports.get("sdk", {}).items():
            group, member = binding.split(".")
            if name in _SYMBOLS or not name.isidentifier() or not member.isidentifier() or member.startswith("_"):
                raise ValueError(f"{owner} 声明的 SDK 符号无效或重复 {name}")
            _SYMBOLS[name] = (f"service.{owner}:{group}", member)
        _STABLE.update(exports.get("stable", ()))


_index_exports()
__all__ = sorted([*_SYMBOLS, "LiveObject"])


def sdk_stability(name: str) -> str:
    if name == "LiveObject":
        return "provisional"
    if name not in _SYMBOLS:
        return "unknown"
    return "stable" if name in _STABLE else "provisional"


def __getattr__(name: str):
    from drifox_zero.application import service

    if name not in _SYMBOLS:
        raise AttributeError(name)
    cid, symbol = _SYMBOLS[name]
    return service(cid)(symbol)


def __dir__():
    return __all__


def use(cid: str):
    """绑定随包插件清单中精确列出的运行时接口，不接收调用方自报的插件名。"""
    import sys
    from pathlib import Path

    from drifox_zero.application import _grants, _Link, _ScopedLink
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.distribution import root

    caller = sys._getframe(1)
    source = Path(caller.f_code.co_filename).resolve()
    if source != Path(caller.f_globals.get("__file__", "")).resolve():
        raise PermissionError("插件来源不匹配")
    try:
        parts = source.relative_to((root() / "plugins").resolve()).parts
    except ValueError:
        raise PermissionError("运行时接口仅开放给分发目录中获授权的插件") from None
    if len(parts) < 2 or not cid.startswith("service.") or cid not in _grants(parts[0]):
        raise PermissionError(f"未声明运行时服务 {cid}")
    name = parts[0]
    namespace = caller.f_globals
    if "__drifox_runtime_scope__" in namespace:
        return _ScopedLink(cid, name, namespace["__drifox_runtime_scope__"])
    if "__drifox_tool_scope__" in namespace:
        return _ScopedLink(cid, name, namespace["__drifox_tool_scope__"]())
    if "__drifox_service_origin__" in namespace:
        owner, surface = namespace["__drifox_service_origin__"]
        if owner != name:
            raise PermissionError("未安装组件或组件身份不符")
        module = sys.modules.get(namespace.get("__name__"))
        if module is None or vars(module) is not namespace:
            raise PermissionError("服务调用模块已卸载")
        scope = CapabilityRegistry.get_instance().scope_for(name, surface)
        return _ScopedLink(cid, name, scope, module=module)
    return _Link(cid, name)
