"""由已发现的插件组合公开契约。导入 SDK 不加载发布者实现。"""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING, Any, overload

from drifox_zero import distribution
from drifox_zero.live import LiveObject as LiveObject

if TYPE_CHECKING:
    from drifox_zero.application import _Link


@cache
def _index_exports():
    # 只有配置完分发根后才允许缓存，避免一次 IDE 探测永久锁定空目录。
    distribution.root()
    symbols = {}
    stable = set()
    for owner, info in distribution.bundled().items():
        exports = info["system_services"]
        for name, binding in exports.get("sdk", {}).items():
            group, member = binding.split(".")
            if name in symbols or not name.isidentifier() or not member.isidentifier() or member.startswith("_"):
                raise ValueError(f"{owner} 声明的 SDK 符号无效或重复 {name}")
            symbols[name] = (f"service.{owner}:{group}", member)
        stable.update(exports.get("stable", ()))
    return symbols, stable, sorted([*symbols, "LiveObject"])


def _exports():
    try:
        distribution.root()
    except RuntimeError:
        return {}, set(), ["LiveObject"]
    return _index_exports()


def sdk_stability(name: str) -> str:
    if name == "LiveObject":
        return "provisional"
    symbols, stable, _ = _exports()
    if name not in symbols:
        return "unknown"
    return "stable" if name in stable else "provisional"


def __getattr__(name: str) -> Any:
    """符号类型由发布它的服务决定，不能由内部导出清单的容器类型推断。"""
    if name.startswith("__") and name != "__all__":
        raise AttributeError(name)
    symbols, stable, public = _exports()
    if name == "__all__":
        return public
    if name == "_SYMBOLS":
        return symbols
    if name == "_STABLE":
        return stable
    if name not in symbols:
        raise AttributeError(name)
    from drifox_zero.application import service

    cid, symbol = symbols[name]
    return service(cid)(symbol)


def __dir__():
    return _exports()[2]


@overload
def use(cid: str) -> _Link: ...


@overload
def use(cid: str, second: str, /, *others: str) -> tuple[_Link, ...]: ...


def use(cid: str, *additional: str) -> _Link | tuple[_Link, ...]:
    """绑定清单声明的运行时接口。多个 ID 按传入顺序返回各自的句柄，仅本次共用来源校验。"""
    import sys
    from pathlib import Path

    caller = sys._getframe(1)
    source = Path(caller.f_code.co_filename).resolve()
    if source != Path(caller.f_globals.get("__file__", "")).resolve():
        raise PermissionError("插件来源不匹配")
    try:
        parts = source.relative_to((distribution.root() / "plugins").resolve()).parts
    except ValueError:
        raise PermissionError("运行时接口仅开放给分发目录中获授权的插件") from None
    from drifox_zero.application import _grants, _Link, _ScopedLink
    from drifox_zero.capabilities.registry import CapabilityRegistry

    if len(parts) < 2 or not cid.startswith("service."):
        raise PermissionError(f"未声明运行时服务 {cid}")
    name = parts[0]
    grants = _grants(name)
    ids = (cid, *additional)
    for service_id in ids:
        if not service_id.startswith("service.") or service_id not in grants:
            raise PermissionError(f"未声明运行时服务 {service_id}")
    namespace = caller.f_globals
    module = None
    if "__drifox_runtime_scope__" in namespace:
        scope = namespace["__drifox_runtime_scope__"]
    elif "__drifox_tool_scope__" in namespace:
        scope = namespace["__drifox_tool_scope__"]()
    elif "__drifox_service_origin__" in namespace:
        owner, surface = namespace["__drifox_service_origin__"]
        if owner != name:
            raise PermissionError("未安装组件或组件身份不符")
        module = sys.modules.get(namespace.get("__name__", ""))
        if module is None or vars(module) is not namespace:
            raise PermissionError("服务调用模块已卸载")
        scope = CapabilityRegistry.get_instance().scope_for(name, surface)
    else:
        return tuple(_Link(key, name) for key in ids) if additional else _Link(cid, name)
    if additional:
        return tuple(_ScopedLink(key, name, scope, module=module) for key in ids)
    return _ScopedLink(cid, name, scope, module=module)
