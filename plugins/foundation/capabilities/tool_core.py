"""应用基础服务在工具上下文中的能力。"""

from __future__ import annotations

from typing import Any

from loguru import logger


def _backend(host: Any):
    """→ ChatBackend。

    ToolResources 自身持 `_backend`；MainWidget（hook 侧 host）则用 `backend` 属性。
    两种形态都要认，否则 hook 里取不到 backend → session.* 能力全部失效。
    """
    backend = getattr(host, "_backend", None)
    if backend is not None:
        return backend
    candidate = getattr(host, "backend", None)
    return candidate if hasattr(candidate, "get_current_session") else None


def _kv(host: Any):
    """窗口级 KV。

    host 有两种形态：工具 impl 里是 ToolResources（自身带 window_state_*），
    hook 里是 MainWidget（方法在它的 backend.tool_resources 上）。两种都要认，
    否则 hook 侧调 state.kv 会直接 AttributeError → 插件静默跳过。
    """
    target = host
    if not hasattr(target, "window_state_get"):
        backend = _backend(host)
        target = getattr(backend, "tool_resources", None) if backend is not None else None
    if target is None or not hasattr(target, "window_state_get"):
        return None
    return {
        "get": target.window_state_get,
        "set": target.window_state_set,
        "delete": target.window_state_delete,
    }


def _storage_data_dir(host: Any):
    """插件持久化数据根目录（<app_data>）。

    只给根目录不给插件专属目录：CapabilityPool 的 provider 是全局
    共享的，构建时虽知插件名但 _call 不传，per-plugin 隔离没有现成
    机制。插件自拼 plugin_data/<name>/（与 E1 配置契约同目录约定）。
    """
    from ..utils.app_paths import get_app_data_dir

    return get_app_data_dir()


def _secret_read(host: Any, ctx: Any):
    """tool 面凭据读取：与 ui 面同一实现（不依赖窗口）。"""
    from .ui_core import _secret_read as _impl

    return _impl(host, ctx)


def _secret_write(host: Any, ctx: Any):
    from .ui_core import _secret_write as _impl

    return _impl(host, ctx)


def _net_http(host: Any, ctx: Any):
    from .ui_core import _net_http as _impl

    return _impl(host, ctx)


def _task_compute(host: Any, ctx: Any):
    from .ui_core import _task_compute as _impl

    return _impl(host, ctx)


def _task_background(host: Any, ctx: Any):
    from .ui_core import _task_background as _impl

    return _impl(host, ctx)


def _plugin_deps(host: Any, ctx: Any):
    from .ui_core import _plugin_deps as _impl

    return _impl(host, ctx)


def _plugin_config_read(host: Any, ctx: Any):
    """tool 面读配置：工具执行时要拿插件自己的 key（system-web 典型）。"""
    from .ui_core import _plugin_config_read as _impl

    return _impl(host, ctx)


def _plugin_log(host: Any, ctx: Any):
    """插件专属 logger：name 恒为 ``plugin.<插件名>``（与 ui_core 同实现）。

    记录名带 ``plugin.`` 前缀 → 路由进 plugins.log，不再混入 all.log。
    诊断信息用 ``.info()``：打包版 sink 级别是 INFO，``.debug()`` 会被过滤。
    """
    name = ctx.plugin or "(builtin)"
    return logger.bind(plugin=name).patch(lambda r: r.update(name=f"plugin.{name}"))


def _file_history(host: Any):
    return host.versioned_edit


def _log_routes(host: Any):
    from ..infra.logging_setup import LOG_ROUTES

    return lambda: tuple(name.removesuffix(".log") for name, _, _ in LOG_ROUTES)


def register(registry) -> None:
    registry.register("log.routes", _log_routes, surface="tool", owner="foundation")
    registry.register("file.history", _file_history, surface="tool", owner="foundation")
    registry.register("state.kv", _kv, surface="tool", owner="foundation")
    registry.register("plugin.log", _plugin_log, surface="tool", owner="foundation")
    registry.register("storage.data_dir", _storage_data_dir, surface="tool", owner="foundation")
    registry.register("secret.read", _secret_read, surface="tool", owner="foundation")
    registry.register("secret.write", _secret_write, surface="tool", owner="foundation")
    registry.register("net.http", _net_http, surface="tool", owner="foundation")
    registry.register("task.background", _task_background, surface="tool", owner="foundation")
    registry.register("task.compute", _task_compute, surface="tool", owner="foundation")
    registry.register("plugin.deps", _plugin_deps, surface="tool", owner="foundation")
    registry.register("plugin.config.read", _plugin_config_read, surface="tool", owner="foundation")
