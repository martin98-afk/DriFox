"""持久化历史、项目和插件数据库。"""


def _store():
    from ..store.session_store import SessionStore

    return SessionStore.get_instance()


def _history():
    from ..utils.history_manager import shared_history

    return shared_history()


def get_session_storage():
    """全局存储门面：返回 StorageRegistry 活跃引擎（非 UI 消费方统一入口）。

    冷启动防御（P3 修正）：get_active 已改为永不抛错（空时降级内置 noop 引擎，
    会话不持久化），无法再靠 except RuntimeError 驱动冷启动重载。故这里前置
    探测：registry 空则幂等触发系统插件扫描再取，确保真实环境拿到 sqlite
    引擎而非 noop（noop 不持久化，会伤用户数据）。
    """
    from ..registries.storage_registry import StorageRegistry

    registry = StorageRegistry.get_instance()
    if not registry.engines:
        try:
            # [PERF 2026-10-24] 只补扫 storages，不再全量 warmup：本函数唯一消费者是
            # 会话存储引擎，全量 warmup 会连带扫 10 类无关组件；且 preheat.py:39 的
            # 进程级预热早于 plugin_host 延迟队列，那里失败时这里必须能独立补齐。
            from ..dependencies import extensions_components

            extensions_components.persistent_loader("storages").scan_roots()
        except Exception as e:
            # 收窄后 warmup 内部日志不再覆盖此处，失败静默会退化成 noop 引擎难排查
            from loguru import logger

            logger.debug(f"[ChatBackend] storages 补扫失败: {e}")
    return registry.get_active()


def register_system(services):
    if services.surface == "runtime":
        from .api import register as register_api

        register_api(services)
        services.provide("store", _store)
        services.provide("active", get_session_storage)
        services.provide("history", _history)
        return

    if services.surface == "ui":
        from ..capabilities import history_core
        from ..capabilities.ui_core import register

        history_core.register(services)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register
    else:
        return

    register(services)
