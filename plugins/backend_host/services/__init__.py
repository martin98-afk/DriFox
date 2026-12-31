"""分发入口只负责启动和停止执行进程。"""

from contextlib import contextmanager


def _context(host):
    scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")
    return {"_window_id": str(scope)} if scope else None


def _worker(sock):
    from drifox_zero.process_pool import ProcessPool
    from ..dependencies import bind_preferences, dispatch, plugin_host, preference_owner, resources

    node = ProcessPool(sock, post=dispatch.post, describe=_context, worker=True)
    host = None

    def start():
        nonlocal host
        # 服务装配、迁移和工具扫描都可能触发保存，必须在它们之前接管写入。
        # 旧安装目录可能含未合并的 WAL，必须在主进程加载设置和执行端打开会话库前迁移。
        resources.migrate_app_data_if_needed()
        bind_preferences(preference_owner)
        host = plugin_host()
        host.start_runtime()

    try:
        node.join(start)
        dispatch.wait_for(node.stopped.is_set)
    finally:
        node.close()
        try:
            if host is not None:
                host.stop()
        finally:
            # 对端异常退出时同样收尾，不能依赖桌面最后一次 RPC。
            from ..dependencies import session_records

            session_records.SessionStore.mark_clean_shutdown()


def _entries(pool):
    pool["interaction.entry.register"]("backend", _worker)


@contextmanager
def _desktop():
    import sys
    from pathlib import Path

    from drifox_zero.process_pool import start_process

    from ..dependencies import bind_desktop, dispatch

    # 连接建立前就禁止本地打开数据库，启动失败或断线也不能改变进程职责。
    bind_desktop()
    # 只有需要迁移旧安装数据时，窗口才必须等待迁移和配置绑定完成。
    legacy = getattr(sys, "_MEIPASS", None)
    migrating = bool(legacy and (Path(legacy).parent / ".drifox").is_dir())
    hub = start_process(
        entry="main.py", flag="--backend-worker", post=dispatch.post, describe=_context, parallel=not migrating
    )
    try:
        yield
    finally:
        hub.close()


def _serve(**options):
    from ..serve import run

    return run(**options)


def register_system(services):
    if services.surface == "runtime":
        services.provide("register_entries", _entries)
        services.provide("desktop", _desktop)
        services.provide("serve", _serve)
