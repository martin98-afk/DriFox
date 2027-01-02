# -*- coding: utf-8 -*-
"""``caps_for`` —— 插件在任意位置取能力的统一入口。

插件从运行上下文或清单取得权限。后台线程没有显式窗口时，优先使用调用方绑定的
窗口，找不到则按入口规则回退到活跃窗口。
授权仍严格按 manifest 声明裁剪（``resolve_declared``），本函数不提供任何
绕过声明的后门。
"""

from __future__ import annotations

import pathlib
import sys
import weakref
from typing import Any, FrozenSet, Optional

from loguru import logger

# 插件名 → 该插件当前绑定的窗口（浮动卡 ctx 建立时登记）。
# 多窗口同一插件各开一张卡时记最后一个：卡片的 host 本就是"它显示所在窗口"，
# 后台线程取的是最近一次交互过的窗口，与 window.current 的活跃窗口语义一致。
_plugin_hosts: dict[str, Any] = {}
_observed_hosts: weakref.WeakSet = weakref.WeakSet()

# 调用方文件路径 → 解析结果缓存（文件名 / 插件名 / surface）。
# ★ 不能用 inspect.stack()：它会为每一帧做 findsource → getmodule → realpath，
# 每帧都是真实文件系统调用（实测深栈单次 40ms+，Qt 事件派发链里点一次卡片
# 触发 _caps() 时吃到 2s）。sys._getframe 只取帧对象，零 I/O。
_CALLER_CACHE: dict[str, tuple[str, str]] = {}
_CALLER_CACHE_MAX = 512


def _cache_caller(filename: str, plugin: str, surface: str) -> tuple[str, str]:
    """写入调用方解析缓存（超限整体清空，条目本身无状态，清空代价可忽略）。"""
    if len(_CALLER_CACHE) >= _CALLER_CACHE_MAX:
        _CALLER_CACHE.clear()
    _CALLER_CACHE[filename] = (plugin, surface)
    return plugin, surface


def _caller_info(skip: int) -> tuple[str, str]:
    """调用方 (插件名, surface)；解析不出返回 ("", "ui")。

    一次取帧、一次解析，同时供 _caller_plugin / caps_for 使用——两者原本
    各调一次 inspect.stack()，同一次 caps_for 就要走两遍完整栈扫描。
    """
    import sys

    try:
        filename = sys._getframe(skip).f_code.co_filename
    except ValueError, AttributeError:
        return "", "ui"
    hit = _CALLER_CACHE.get(filename)
    if hit is not None:
        return hit

    parts = pathlib.PurePath(filename).parts
    plugin = ""
    surface = "ui"
    if "plugins" in parts:
        idx = parts.index("plugins") + 1
        # 只有插件目录中的文件才是插件调用者。宿主 drifox-zero/drifox_zero 与测试根
        # tests/plugins 下的直接模块不代表插件，显式传名仍用于宿主代办。
        if idx + 1 < len(parts) and (idx < 2 or parts[idx - 2] not in ("app", "tests")):
            plugin = parts[idx]
            # plugins/<name>/tools/ 或 hooks/ → tool surface。
            # hook 跑在引擎事件上下文，无窗口，host 语义与 tool 池（host=None）
            # 一致，tool-only 能力（mcp.call 等）由此在 hook 内可用。
            # 代价：ui-only 能力（ui.notify 等）在 hook 内拿不到，需显式传 surface="ui"。
            rest = parts[idx + 1 :]
            if "tools" in rest or "hooks" in rest:
                surface = "tool"
    return _cache_caller(filename, plugin, surface)


def _caller_plugin(skip: int = 1) -> str:
    """调用方的插件名（``plugins/<name>/...`` 的 ``<name>``）。

    推断不出返回空串（池记审计时显示为 ``(builtin)``）。
    ``skip`` 的基准是**本函数自身的帧**（0 = 本函数），与旧 inspect.stack 语义一致。
    """
    return _caller_info(max(0, skip) + 1)[0]


def host_alive(host: Any) -> bool:
    """host 是否仍可用（None / 已销毁 wrapper 均视为失效）。

    能力池在建池时把 host 固化进闭包：窗口销毁后 Python 引用仍在而 C++ 对象
    已删，调用任何 Qt 成员都抛 RuntimeError("wrapped C/C++ object ... has been
    deleted")，能力面表现为静默返回空值（实证：标题生成拿不到模型配置，
    回退成首条消息前 15 字 "/plugin-creator"）。

    ⚠️ 必须先 sip.isdeleted 再 getattr：PyQt5 对已删对象访问**任意**属性
    （含不存在的 Python 属性）都抛 RuntimeError，getattr 的默认值兜不住。
    """
    if host is None:
        return False
    from ..dependencies import dispatch

    if not dispatch.alive(host):
        return False
    try:
        return not bool(getattr(host, "_is_destroyed", False))
    except Exception:
        return False


def note_host(plugin: str, host: Any) -> None:
    """登记某插件当前绑定的窗口（供无 ctx 的后台调用点解析 host）。

    [P2-1] 防御性直连：host 若是 QObject，销毁时主动注销本登记，避免
    ``_plugin_hosts`` 长期攥着已删 wrapper（能力面静默返回空值）。
    测试假窗（SimpleNamespace 等）无 ``destroyed`` 信号，静默跳过；
    同插件多窗覆盖登记时，旧窗口销毁只清「仍是它」的登记，不误删新窗口。
    """
    if plugin and host is not None:
        if _plugin_hosts.get(plugin) is host:
            return
        _plugin_hosts[plugin] = host
        try:
            # 一个窗口只连接一次。PyQt 的 Python 槽即使断连也可能留下内部
            # destroyed 观察者，切插件或反复切会话时不能按回调次数重复连接。
            if host in _observed_hosts:
                return
            ref = weakref.ref(host)

            def on_destroyed(*_):
                window = ref()
                for name, bound in tuple(_plugin_hosts.items()):
                    if bound is window:
                        forget_host(name, window)

            from ..dependencies import dispatch

            dispatch.watch_destroyed(host, on_destroyed)
            _observed_hosts.add(host)
        except AttributeError, TypeError, RuntimeError:
            pass


def forget_host(plugin: str, host: Any = None) -> None:
    """注销绑定。host 给出且与登记的不一致时不清（防误删别窗口的登记）。"""
    if host is None or _plugin_hosts.get(plugin or "") is host:
        _plugin_hosts.pop(plugin or "", None)


def release_window_bindings(window, keys):
    """窗口销毁只释放当时仍属于该作用域的绑定，不把整个登记表交给表现层。"""
    scopes = frozenset(keys)
    for plugin, bound in tuple(_plugin_hosts.items()):
        if bound is window or str(getattr(bound, "_window_id", None) or "") in scopes:
            forget_host(plugin, bound)


def reset_hosts() -> None:
    """测试用：清空全部绑定。"""
    _plugin_hosts.clear()


def active_main_widget() -> Any:
    """旧 UI 扩展当前绑定的视图。后台调用没有活动视图。"""
    from ..dependencies import active_view

    try:
        return active_view() if active_view else None
    except Exception:
        return None


def _resolve_host(plugin: str, surface: str) -> Any:
    """工具优先使用当前执行器，无调用上下文时才解析插件绑定或活跃窗口。

    绑定窗口可能已销毁（卡片所在窗口关闭后登记未清），失效即清登记并回落
    活跃窗口；否则固化的僵死引用会让该插件全部 host 相关能力静默失败。
    """
    if surface == "tool":
        # 后台工具也会经 SDK 取能力，应与 tool_ctx 注入的池绑定同一执行器。
        from ..dependencies import invocations

        executor = invocations.get_active_tool_context().get("tool_resources")
        if executor is not None:
            return executor
    host = _plugin_hosts.get(plugin)
    if host is not None:
        if host_alive(host):
            return host
        forget_host(plugin, host)
    return active_main_widget()


def _registry():
    from drifox_zero.capabilities.registry import CapabilityRegistry

    return CapabilityRegistry.get_instance()


def _early_ui_grants(plugin: str, namespace: dict) -> dict:
    """窗口可先于整库扫描装配。只认正在执行的随包 UI 自己的清单，绝不借用同名副本。"""
    from drifox_zero.capabilities.catalog import expand

    from ..managers.plugin_manager import PluginManager, _load_manifest_file

    manager = PluginManager.get_instance()
    if manager.is_initialized() or manager.get_plugin(plugin) is not None:
        return {}
    origin = namespace.get("__file__")
    if not origin or not plugin or pathlib.PurePath(plugin).name != plugin or plugin in (".", ".."):
        return {}
    if "ui" not in pathlib.PurePath(origin).parts:
        return {}
    directory = manager._SYSTEM_PLUGIN_DIR.resolve() / plugin
    if not pathlib.Path(origin).resolve().is_relative_to(directory / "ui") or directory.is_symlink():
        return {}
    path = manager._manifest_file_for(directory)
    if path is None or path.resolve() != path:
        return {"declared": frozenset()}
    parsed = _load_manifest_file(path)
    if parsed is None:
        return {"declared": frozenset()}
    manifest, _ = parsed
    if not manifest or manifest.get("name") != plugin:
        return {"declared": frozenset()}
    if "capabilities" not in manifest and (manifest.get("api_version") or 1) < 2:
        return {}
    ids = manifest.get("capabilities")
    return {"declared": expand(ids) if isinstance(ids, list) else frozenset()}


def _pool_for_caller(plugin: str, surface: str, namespace: dict, host: Any = None):
    """以最初调用 SDK 的模块为准，转接接口也不能丢失运行时入口的作用域。"""
    from drifox_zero.capabilities.bootstrap import ensure_registered

    reg = _registry()
    ensure_registered(surface)
    if host is None:
        host = _resolve_host(plugin, surface)
    scope = namespace.get("__drifox_runtime_scope__")
    if scope is not None:
        pool = reg.runtime_pool(scope, plugin, surface, host)
    elif "__drifox_tool_scope__" in namespace and surface != "tool":
        pool = reg.cross_surface_pool(plugin, "tool", surface, host)
    elif "__drifox_webview_imports__" in namespace and surface != "ui":
        pool = reg.cross_surface_pool(plugin, "ui", surface, host)
    else:
        grants = _early_ui_grants(plugin, namespace) if surface == "ui" and plugin else {}
        pool = reg.build_pool(surface=surface, host=host, plugin=plugin, **grants)
    # 解析宿主可能重入重载。不得把重载期间创建的新池交给旧回调。
    _loaded_caller(namespace)
    return pool


def _loaded_caller(namespace: dict) -> tuple[str, str] | None:
    """优先识别加载器持有的对象。旧回调与新回调可能有完全相同的文件名和模块名。"""
    runtime = namespace.get("__drifox_runtime_scope__")
    if runtime is not None:
        if runtime.closed:
            raise PermissionError("运行时组件调用方已卸载")
        return runtime.plugin, "ui"
    tool_scope = namespace.get("__drifox_tool_scope__")
    if tool_scope is not None:
        scope = tool_scope()
        if scope is None or scope.closed or _registry().scope_for(scope.plugin, "tool") is not scope:
            raise PermissionError("工具调用方不属于当前加载实例")
        return scope.plugin, "tool"
    ui = namespace.get("__drifox_webview_imports__")
    if ui is not None:
        # 未安装代码不能借用正式同名插件的能力，也不能走未声明清单的兼容授权。
        if getattr(ui, "trial", False):
            raise PermissionError("试用页面尚未安装，不能访问正式宿主能力")
        module = sys.modules.get(namespace.get("__name__", ""))
        if module is None or module.__dict__ is not namespace:
            raise PermissionError("UI 调用方已卸载")
        return ui.ui_path.parent.name, "ui"
    return None


def _caller_target(plugin: str, surface: str) -> tuple[str, str]:
    """补齐未显式传入的 (plugin, surface)：只取一次帧，不重复扫栈。

    取帧深度 3：0=_caller_info / 1=_caller_target / 2=caps_for|pool_for|tool_registry_api /
    3=真实调用方。**不能写 2**——那会拿到本模块自己的文件名，插件名恒为空，
    授权退化成「兼容期全量放行」（声明裁剪静默失效）。
    """
    caller = sys._getframe(2)
    caller_plugin, caller_surface = _loaded_caller(caller.f_globals) or _caller_info(3)
    if caller_plugin:
        import os

        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        info = pm.get_plugin(plugin or caller_plugin)
        active = pm.is_initialized() is True
        explicit_alias = bool(plugin and caller_plugin != plugin)
        if explicit_alias or active:
            filename = caller.f_code.co_filename
            # 目录与清单名不同的插件按已选中的真实来源归属；常规调用不做磁盘查询。
            if info is None and not plugin and active:
                for candidate in pm.list_plugins():
                    if candidate.path.name == caller_plugin and filename.startswith(str(candidate.path) + os.sep):
                        info = candidate
                        plugin = candidate.name
                        break
            root = getattr(info, "path", None)
            if explicit_alias or (root and not filename.startswith(str(root) + os.sep)):
                if not root or not pathlib.Path(filename).resolve().is_relative_to(pathlib.Path(root).resolve()):
                    raise PermissionError(f"插件 {caller_plugin} 无法使用 {plugin or caller_plugin} 的能力清单")
    return plugin or caller_plugin, surface or caller_surface


def caps_for(cap_id: str, plugin: str = "", surface: str = "") -> Any:
    """取某个能力的可调用对象（按调用方 manifest 声明裁剪）。

    Args:
        cap_id: 能力 ID（如 ``window.current``）
        plugin: 插件名；缺省从调用方文件路径推断
        surface: ``ui`` / ``tool``；缺省按调用方目录推断

    Returns:
        能力对象（通常是闭包/函数）；未授权、未注册或异常时返回 ``None``。

    与 ``ctx["capabilities"][cap_id]`` 的差别只在 host 来源：ctx 里的池用
    宿主注入的窗口，这里在无 ctx 时自行解析。权限判定走同一条
    ``resolve_declared``，不会因为走本函数就拿到声明外的能力。
    """
    try:
        plugin, surface = _caller_target(plugin, surface)
        pool = _pool_for_caller(plugin, surface, sys._getframe(1).f_globals)
        if cap_id not in pool:
            # 排障要点：原先只说「未授权或未注册」，两种根因（manifest 声明没生效 /
            # provider 未注册）在日志里无法区分，实测排查要多花一轮。这里带上
            # declared 快照与 catalog 登记状态，一眼定位是哪一侧缺失。
            try:
                from drifox_zero.capabilities import catalog as _catalog

                decl = pool.declared()
                if decl is None:
                    decl_text = "None(兼容期全量放行)"
                else:
                    items = sorted(decl)
                    more = f"…共{len(items)}项" if len(items) > 12 else ""
                    decl_text = f"{items[:12]}{more}"
                spec_text = "已登记" if _catalog.get(cap_id) is not None else "未登记"
            except Exception as e:
                decl_text, spec_text = f"<读取失败: {e}>", "未知"
            logger.debug(
                f"[caps_for] plugin={plugin or '(builtin)'} cap={cap_id} 不可用"
                f"（清单={decl_text}，catalog={spec_text}），返回 None"
            )
            return None
        return pool[cap_id]
    except Exception as e:
        logger.debug(f"[caps_for] 取能力 {cap_id} 失败: {e}")
        return None


def pool_for(plugin: str = "", surface: str = "", host: Any = None, *, active: bool = False) -> Optional[Any]:
    """取整个能力池视图（需要多个能力 / 要判 ``in`` 时用这个）。

    无上下文的 UI 命令可用 active=True 绑定当前窗口。默认按插件名解析（见 :func:`caps_for`）。
    """
    try:
        plugin, surface = _caller_target(plugin, surface)
        if active:
            if host is not None or surface != "ui":
                return None
            host = active_main_widget()
            if host is None:
                return None
        return _pool_for_caller(plugin, surface, sys._getframe(1).f_globals, host)
    except Exception as e:
        logger.debug(f"[pool_for] 建池失败 plugin={plugin}: {e}")
        return None


def capability_help(query: str, *, limit: int = 8) -> list[dict]:
    """只读发布者声明。开发草稿可以查询尚未获准使用的能力。"""
    from drifox_zero.capabilities.metadata import describe, search

    if not isinstance(query, str):
        raise ValueError("请提供能力名或关键词")
    item = describe(query)
    return [item] if item else search(query, limit=limit)


def service_caller() -> str:
    """当前正在执行的插件服务调用方插件名（最内层消费方）；不在服务调用中时返回空串。

    服务实现据此把产生的界面位置（例如布局挂载）归属到调用插件，
    无需插件在调用参数里自报身份，也不依赖调用栈推断。服务调用期间派生的
    后台任务/协程可能继承该上下文，实现内不应长期缓存返回值。
    """
    from drifox_zero.capabilities.pool import current_service_caller

    return current_service_caller()


def session_listener_grants(plugin: str) -> FrozenSet[str]:
    """会话引擎按已注册工具的来源核验监听权限，不代表该插件取池。"""
    declared = _registry().resolve_declared(plugin)
    if not declared:
        return frozenset()
    return frozenset({"session.read", "session.send", "session.interrupt"}).intersection(declared)


def declared_for(plugin: str = "") -> Optional[FrozenSet[str]]:
    """该插件的已解析能力清单（None = 兼容期全量放行）。排查用。"""
    try:
        plugin, _ = _caller_target(plugin, "")
        return _registry().resolve_declared(plugin)
    except Exception:
        return None
