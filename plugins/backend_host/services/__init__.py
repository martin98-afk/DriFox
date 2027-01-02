"""分发入口只负责启动和停止执行进程。"""

from contextlib import contextmanager


def _context(host):
    scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")
    return {"_window_id": str(scope)} if scope else None


def _worker(sock):
    from drifox_zero.process_pool import ProcessPool
    from ..writer_lifetime import WriterLifetime
    from ..dependencies import bind_preferences, dispatch, paths, plugin_host, preference_owner, resources

    node = ProcessPool(sock, post=dispatch.post, describe=_context, worker=True)
    host = None
    writer = None
    started = False

    def start():
        nonlocal host, writer, started
        try:
            # 先登记写入者、串行化迁移，随后才能装配服务。迁移可能替换目标目录。
            writer = WriterLifetime(paths.get_app_data_dir())
            writer.start(resources.migrate_app_data_if_needed)
        except Exception:
            node.channel.close()
            raise
        bind_preferences(preference_owner)
        host = plugin_host()
        host.start_runtime()
        started = True

    try:
        node.join(start)
        dispatch.wait_for(node.stopped.is_set)
    finally:
        flush = None
        try:
            node.close()
            if host is not None:
                host.stop()
            if started:
                from ..dependencies import session_records

                flush = lambda mark: session_records.SessionStore.mark_clean_shutdown(write_marker=mark)
        finally:
            if writer is not None:
                # 退出时先收尾，再决定本进程是否为最后一个成功结束的写入者。
                writer.finish(flush)


def _entries(pool):
    pool["interaction.entry.register"]("backend", _worker)


_desktop_scope = None


def _activate_desktop():
    from drifox_zero.process_pool import start_process
    from ..dependencies import dispatch

    if _desktop_scope is None:
        raise RuntimeError("桌面执行进程启动作用域不可用")
    if _desktop_scope["hub"] is None:
        from ..desktop_ipc import DesktopCallAudit, DesktopInbox

        inbox = DesktopInbox(dispatch.post)
        _desktop_scope["inbox"] = inbox
        hub = _desktop_scope["hub"] = start_process(
            entry="main.py", flag="--backend-worker", post=inbox.post, describe=_context,
            parallel=not _desktop_scope["migrating"],
        )
        hub.channel.owner_call_observer = DesktopCallAudit()


def _stop_desktop():
    if _desktop_scope is not None and (hub := _desktop_scope["hub"]) is not None:
        _desktop_scope["hub"] = None
        try:
            hub.close()
        finally:
            _desktop_scope.pop("inbox").close()


@contextmanager
def _desktop():
    import sys
    from pathlib import Path

    from ..dependencies import bind_desktop, paths

    global _desktop_scope
    if _desktop_scope is not None:
        raise RuntimeError("桌面执行进程作用域已建立")
    # 连接建立前就禁止本地打开数据库，启动失败或断线也不能改变进程职责。
    bind_desktop()
    legacy = getattr(sys, "_MEIPASS", None)
    source = Path(legacy).parent / ".drifox" if legacy else None
    target = paths.get_app_data_dir()
    migrating = bool(
        source and any((source / name).exists() for name in ("app.config", "sessions.db"))
        and not any((target / name).exists() for name in ("app.config", "sessions.db"))
    )
    _desktop_scope = {"hub": None, "migrating": migrating}
    try:
        # 旧版首次迁移必须早于读取设置。常规启动先做 Qt 单实例检查，
        # 被拒绝的重复启动不会派生执行进程。
        if migrating:
            _activate_desktop()
        yield
    finally:
        try:
            _stop_desktop()
        finally:
            _desktop_scope = None


def _serve(**options):
    from ..serve import run

    return run(**options)


def register_system(services):
    if services.surface == "runtime":
        from .api import register as register_api

        register_api(services, start=_activate_desktop, stop=_stop_desktop)
        services.provide("register_entries", _entries)
        services.provide("desktop", _desktop)
        services.provide("activate_desktop", _activate_desktop)
        services.provide("stop_desktop", _stop_desktop)
        services.provide("serve", _serve)
