# -*- coding: utf-8 -*-
"""工具注册表访问门面（插件经能力池取，不直连 plugins.tool_runtime.toolkit.registry）。

实现放在主程序侧的 capabilities 包里，插件从 sdk 拿到的是同一个函数。
"""

from __future__ import annotations

from typing import Any, Optional


def normalize_tool_name(name: str) -> str:
    """将插件收到的工具名归一化为注册表中的原生名称。"""
    from .toolkit import tool_name_mapper as tool_names

    return tool_names.ToolNameMapper.to_native(name)


class RegistryProxy:
    """registry 实例的惰性只读代理（缺方法时该键返回 None）。

    测试常用 ``monkeypatch.setattr(模块, "ToolRegistry", Fake)`` 注入替身，
    而替身往往只实现 list/get。一次性读全部属性会 AttributeError，所以改成
    属性访问时才取，并由调用方按"能力不存在"降级。
    """

    __slots__ = ("_reg", "_kind")

    _READ_ATTRS = (
        "names",
        "version",
        "list",
        "schemas",
        "get",
        "has",
        "group_map",
        "is_no_prune",
        "is_no_offload",
        "get_danger",
        "is_protected",
    )
    _INJECT_ATTRS = ("register_schema_filter", "unregister_schema_filter", "apply_schema_filters")
    _ALIAS = {"groups": "group_map", "is_danger": "get_danger"}

    def __init__(self, reg: Any, kind: str = "read") -> None:
        self._reg = reg
        self._kind = kind

    def _attrs(self):
        return self._INJECT_ATTRS if self._kind == "inject" else self._READ_ATTRS

    def __contains__(self, key: str) -> bool:
        return self._ALIAS.get(key, key) in self._attrs()

    def __getitem__(self, key: str):
        name = self._ALIAS.get(key, key)
        if name not in self._attrs():
            return None
        return getattr(self._reg, name, None)


def tool_registry_api(
    kind: str = "read", registry: Any = None, module_globals: Optional[dict] = None
):
    """取工具注册表只读面 / 注入面。

    Args:
        kind: "read"（查询）或 "inject"（schema 过滤器注册）
        registry: 显式传入的 registry 实例（测试注入用）
        module_globals: 调用方模块的 globals()，用于识别测试注入的同名符号

    Returns:
        RegistryProxy / 能力池返回的 dict；都不可用时 None。

    优先序：显式 registry > 模块内 ToolRegistry 符号 > 能力池。
    """
    cap = "tool.inject" if kind == "inject" else "tool.read"

    if registry is None and module_globals:
        reg_cls = module_globals.get("ToolRegistry")
        if reg_cls is not None:
            try:
                registry = reg_cls.get_instance()
            except Exception:
                registry = None
    if registry is not None:
        return RegistryProxy(registry, kind)

    import sys

    from .dependencies import extensions_capabilities

    # 在 SDK 边界解析真实调用文件。等进入 caps_for 再取帧只会看见宿主的本文件，
    # 未传 globals() 的插件会误用内置权限，传入其它模块的 globals() 还会串用清单。
    try:
        namespace = sys._getframe(1).f_globals
        # UI 登记的过滤器随 UI 卸载。运行时组件有单独作用域，保留其工具查询接口。
        surface = "ui" if kind == "inject" and "__drifox_webview_imports__" in namespace else "tool"
        caller, _ = extensions_capabilities.caller_target("", surface)
        pool = extensions_capabilities.pool_for_caller(caller or _caller_plugin(module_globals), surface, namespace)
        api = pool[cap] if cap in pool else None
    except PermissionError:
        return None
    return api() if api is not None else None


def _caller_plugin(module_globals: Optional[dict]) -> str:
    """从调用方模块的 __file__ 推断插件名（用于审计归因）。

    推断不出返回空串（日志显示为 (builtin)）。
    """
    if not module_globals:
        return ""
    try:
        from pathlib import PurePath

        path = module_globals.get("__file__")
        if not path:
            return ""
        # 用 PurePath 而非 Path().resolve()：这里只做「路径里有几个目录段」的
        # 解析，不需要解符号链接/规范化。resolve → os.path.realpath 在 Windows 上
        # 要对每一级目录做一次 stat/打开（实测 0.6ms/次），而本函数被 tier 的
        # _skip() 按「每条 tool 消息」调用，长会话下累积成主线程 500ms+ 阻塞。
        # PurePath 纯字符串切分（0.003ms），两侧都不含盘符符号链接语义差异。
        parts = PurePath(path).parts
        if "plugins" in parts:
            return parts[parts.index("plugins") + 1]
    except Exception:
        pass
    return ""
