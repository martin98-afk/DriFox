"""子任务继承发起会话的工具执行环境，不从视图取执行器。"""

from types import SimpleNamespace

from .workspace import executor_for


def child_session(scope_id):
    """适用于桌面、命令行、IM 和远程会话连接，不以当前窗口作为回退。"""
    if not scope_id:
        return None
    executor = executor_for(scope_id)
    backend = getattr(executor, "_backend", None)
    if backend is None or not backend.is_initialized:
        return None

    def on_close(callback):
        callbacks = executor.__dict__.setdefault("_child_cleanup", set())
        callbacks.add(callback)
        return lambda: callbacks.discard(callback)

    def history(sid):
        session = backend.get_current_session(sid)
        return list(session.messages) if session else []

    def config(sid):
        getter = backend._session_model_config_getter(sid)
        return getter() if callable(getter) else {}

    def spawn(create_executor, fallback, spec, **options):
        if not backend.is_initialized or executor_for(scope_id) is not executor:
            raise RuntimeError("父会话已结束")
        options["tool_resources"] = executor
        return create_executor(fallback, spec, **options)

    return SimpleNamespace(
        scope_id=scope_id,
        agent_manager=backend.agent_manager,
        get_current_session=backend.get_current_session,
        get_session_storage=backend.get_session_storage,
        get_session_workdir=backend.get_session_workdir,
        busy=backend._internal_delivery_is_busy,
        mark_mail_answered=backend.mark_mail_answered,
        persist_mail_receipt=backend.persist_mail_receipt,
        deferred_mail=backend.deferred_mail,
        owns=backend.owns_session,
        config=config,
        history=history,
        spawn=spawn,
        on_close=on_close,
    )
