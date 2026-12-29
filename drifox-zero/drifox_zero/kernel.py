"""插件组件重载分派。扩展类型由发布者登记，无应用部署时只支持服务。"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter_ns
from typing import Any, Callable, Dict, Set

from drifox_zero.distribution import bundled

logger = logging.getLogger(__name__)

_COMPONENTS = {
    key: priority
    for info in bundled().values()
    for key, priority in info["system_services"].get("components", {}).items()
}
_COMPONENTS.setdefault("services", 0)
COMPONENT_ORDER = tuple(sorted(_COMPONENTS, key=_COMPONENTS.__getitem__))
KNOWN_COMPONENTS = set(COMPONENT_ORDER)
ROOT_FILE_COMPONENTS = {
    ".drifox-plugin": "__manifest__",
    **{
        key: component
        for info in bundled().values()
        for key, component in info["system_services"].get("root_files", {}).items()
    },
}


def plugin_inactive(plugin: Any) -> bool:
    """比较两次发现的实际可用性，停用和兼容性拦截在清理时具有相同语义。"""
    return getattr(plugin, "load_blocked", False) is True or getattr(plugin, "disabled_by_user", False) is True


def validate_component(name: str) -> bool:
    """校验组件名是否在册（未知组件返回 False，调用方跳过重载）"""
    return name in KNOWN_COMPONENTS


@dataclass
class ReloadContext:
    """一次组件重载的上下文（reloader 的唯一入参）

    plugin: PluginInfo | None — 重载后插件信息；插件被删除时为 None
    （reloader 据此走清理分支而非重载分支）
    """

    plugin_name: str
    plugin: Any
    component: str
    is_new_plugin: bool
    # 仅回传错误类别，避免宿主持有插件异常、堆栈及其参数。
    error: str = ""
    # 只有由文件监听触发的局部更新携带源码路径。空元组表示按组件完整加载。
    source_paths: tuple[Path, ...] = ()
    # 仅单组件文件编辑可请求增量执行，显式重载始终重新运行所有入口。
    incremental: bool = False
    # 结构化诊断只保留插件内相对位置、类别，不保留异常、正文、环境或绝对路径。
    diagnostic: dict[str, Any] | None = None


def reload_error_location(plugin, error: BaseException) -> dict:
    """提取可供编辑器定位的插件内文件，拒绝外部路径和虚拟代码位置。"""
    try:
        directory = Path(plugin.path).resolve()
    except (AttributeError, OSError, TypeError, ValueError, RuntimeError):
        return {}

    def locate(filename, line, column=None):
        if not isinstance(filename, str) or not filename or filename.startswith("<") or type(line) is not int or line < 1:
            return {}
        try:
            path = Path(filename)
            # 相对 co_filename 的解释取决于加载器，不能把未知位置假定为插件内。
            if not path.is_absolute():
                return {}
            relative = path.resolve().relative_to(directory).as_posix()
        except (OSError, ValueError, RuntimeError):
            return {}
        if relative == ".":
            return {}
        result = {"file": relative, "line": line}
        if type(column) is int and column > 0:
            result["column"] = column
        return result

    if isinstance(error, SyntaxError):
        return locate(error.filename, error.lineno, error.offset)
    # 保留最内层实际属于该插件的栈帧。其它插件或宿主异常不泄漏路径。
    traceback = error.__traceback__
    found = {}
    while traceback is not None:
        if location := locate(traceback.tb_frame.f_code.co_filename, traceback.tb_lineno):
            found = location
        traceback = traceback.tb_next
    return found


class ComponentReloaderRegistry:
    """支持按组件注册、替换和分派回调。"""

    def __init__(self) -> None:
        self._reloaders: Dict[str, Callable[[ReloadContext], Any]] = {}
        self._lock = threading.Lock()

    def register(self, component: str, reloader: Callable[[ReloadContext], Any]) -> None:
        """注册组件 reloader（重复注册覆盖 — 支持插件替换内置 reloader）"""
        with self._lock:
            if component in self._reloaders:
                logger.warning(f"[kernel] reloader 覆盖注册: {component}")
            self._reloaders[component] = reloader

    def reload(self, ctx: ReloadContext) -> Any:
        """按组件名分派重载；未注册返回 False（调用方记入 result 跳过）"""
        ctx.error = ""
        ctx.diagnostic = None
        with self._lock:
            reloader = self._reloaders.get(ctx.component)
        if reloader is None:
            ctx.error = "未注册组件加载器"
            ctx.diagnostic = {"reason": "unregistered"}
            return False
        from drifox_zero.capabilities.metrics import record

        start = perf_counter_ns()
        state = "ok"
        try:
            result = reloader(ctx)
            if result is False or result is None:
                state = "error"
                if ctx.diagnostic is None:
                    ctx.diagnostic = {"reason": "loader_rejected"}
            return result
        except (Exception, SystemExit) as e:
            ctx.error = type(e).__name__
            state = "error"
            ctx.diagnostic = {
                "reason": "syntax" if isinstance(e, SyntaxError) else "exception",
                **reload_error_location(ctx.plugin, e),
            }
            logger.error(f"[kernel] reloader '{ctx.component}' 执行失败 ({ctx.plugin_name}): {e}")
            return False
        finally:
            record(ctx.plugin_name, f"reload.{ctx.component}", perf_counter_ns() - start, state)

    def known_components(self) -> Set[str]:
        with self._lock:
            return set(self._reloaders.keys())


_registry: ComponentReloaderRegistry | None = None
_registry_lock = threading.Lock()


def get_reloader_registry() -> ComponentReloaderRegistry:
    """进程级的组件分派器"""
    global _registry
    if _registry is not None:
        return _registry
    with _registry_lock:
        if _registry is None:
            _registry = ComponentReloaderRegistry()
        return _registry
