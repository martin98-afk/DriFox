"""会话所属插件的运行环境。延迟创建，随授权撤销或插件卸载释放。"""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

from drifox_zero.capabilities.injection import BoundResource

from ...dependencies import dispatch
from ...dependencies import selection_api
ModelSelection = selection_api.ModelSelection
from .backend import ChatBackend


class DetachedRuntime:
    frontend: Any

    def __init__(self):
        self.backend = ChatBackend(window_id=uuid4().hex)
        try:
            self.backend.initialize(
                get_model_config=self.config, get_session_model_config=self.config, workdir=os.getcwd()
            )
            self.backend.bind_service()
        except BaseException:
            self.backend.cleanup()
            raise

    def config(self, session_id=""):
        session = self.backend.get_current_session(session_id) if session_id else None
        choice = session.metadata.get("model") if session is not None else None
        return ModelSelection(choice)._get_current_model_config()

    def close(self):
        backend = self.backend
        frontend = getattr(self, "frontend", None)
        if frontend is not None:
            for subscriptions in tuple(frontend.subscriptions.values()):
                for unsubscribe in tuple(subscriptions):
                    unsubscribe()
            frontend.sessions.clear()
            frontend.subscriptions.clear()
        for sid in tuple(backend._owned_session_ids):
            backend.bind_service().stop(sid)
        backend.cleanup()


_runtimes = {}


def delivery_target(scope_id, sid):
    """后台连接也能接收定向内部消息。不能借用其它连接或按当前焦点推断。"""
    if scope_id and sid:
        for runtime in tuple(_runtimes.values()):
            backend = runtime.backend
            if backend._window_id == scope_id and sid in backend._owned_session_ids:
                return runtime
    return None


def runtime_for(ctx, capability, *, shared=None):
    """后台和前端分别持有自己的运行环境，所有会话共用进程的调度和存储服务。"""
    if not ctx.plugin:
        raise PermissionError("需要已登记的调用插件")
    if not dispatch.is_owner_thread():
        raise RuntimeError("会话操作需要交给运行时主线程")
    scope = ctx.scope or ctx.registry.scope_for(ctx.plugin, ctx.surface)
    identity = getattr(scope, "resource_identity", None) if shared else None
    key = identity or scope, shared or capability
    runtime = _runtimes.get(key)
    if runtime is None:
        runtime = DetachedRuntime()
        runtime.bindings = set()
    # 跨进程每次 bind 都有独立的远端作用域，即使能力名称相同。
    # 同一消费作用域共享前端状态，但临时引用退出不能关闭仍在使用的兄弟连接。
    binding = scope, capability
    if binding in runtime.bindings:
        return runtime
    runtime.bindings.add(binding)

    def release():
        if _runtimes.get(key) is not runtime:
            return
        runtime.bindings.discard(binding)
        # 用户会话库的授权由独立能力持有，最后一个库授权撤回时仍须关闭已打开的个人会话。
        library_revoked = (
            capability == "session.library"
            and getattr(getattr(runtime, "frontend", None), "personal", False)
            and not any(name == "session.library" for _, name in runtime.bindings)
        )
        if runtime.bindings and not library_revoked:
            return
        del _runtimes[key]
        if dispatch.is_owner_thread():
            runtime.close()
        else:
            dispatch.post(runtime.close)

    _runtimes[key] = runtime
    try:
        BoundResource(ctx, capability, release)
    except BaseException:
        release()
        raise
    return runtime
