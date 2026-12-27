# -*- coding: utf-8 -*-
"""I10 回归：finalize_stop 门面 timeout 透传。

主线程阻塞线收尾：backend/engines.base 门面默认值收紧为 400ms（原无参默认
落 executor 3000+1000ms，切历史会话主线程阻塞实测可达 4s）；后台路径显式
None 保持不限短时语义。executor 内部预算拆分逻辑不在本单范围（禁动）。

覆盖：
① backend.finalize_stop：默认透传 400 / 显式 None 透传 None / 显式值原样透传；
② BaseEngine.finalize_stop：默认 400 / 显式 None；
③ 窗口委托后台线程收尾，timeout_ms=None，完成信号只发一次
   （防止未来重构吃掉显式参数、后台路径误吃 400 默认）。
"""

from unittest.mock import MagicMock, call
from types import SimpleNamespace


def _make_backend():
    """最小 ChatBackend（绕过 __init__，只注入 _chat_engine）。"""
    from plugins.conversation_engine.core.conversation.backend import ChatBackend

    backend = ChatBackend.__new__(ChatBackend)
    engine = SimpleNamespace(finalize_stop=MagicMock(return_value=[]))
    backend._chat_engine = engine
    return backend, engine


def test_backend_default_passes_400():
    """门面无参调用 → engine 收到 timeout_ms=400（新默认，主线程安全预算）。"""
    backend, engine = _make_backend()
    assert backend.finalize_stop() == []
    engine.finalize_stop.assert_called_once_with(timeout_ms=400)


def test_backend_none_passthrough():
    """显式 timeout_ms=None → 原样透传（后台路径不限短时语义）。"""
    backend, engine = _make_backend()
    backend.finalize_stop(timeout_ms=None)
    engine.finalize_stop.assert_called_once_with(timeout_ms=None)


def test_backend_explicit_value_passthrough():
    """显式数值（既有调用点 main_widget 主线程热路径 400 等）→ 原样透传，向后兼容。"""
    backend, engine = _make_backend()
    backend.finalize_stop(timeout_ms=800)
    engine.finalize_stop.assert_called_once_with(timeout_ms=800)


def test_base_engine_default_and_none():
    """BaseEngine：默认 400 / 显式 None，均透传 conversation_executor。"""
    from plugins.conversation_engine.core.engines.base import BaseEngine

    executor = SimpleNamespace(finalize_stop=MagicMock(return_value=[]))
    engine = BaseEngine(conversation_core=None, conversation_executor=executor)
    engine.finalize_stop()
    executor.finalize_stop.assert_called_once_with(timeout_ms=400)
    engine.finalize_stop(timeout_ms=None)
    assert executor.finalize_stop.call_args_list[-1] == call(timeout_ms=None)


def test_background_finalize_path_explicit_none(local_session_client, monkeypatch):
    """主线程取走旧 worker，只有后台线程执行不限短时的 finalize。"""
    from threading import Event, current_thread

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    finished = Event()
    main_thread = current_thread()
    calls = []

    def finalize(worker, *, timeout_ms):
        calls.append((worker, timeout_ms, current_thread()))
        return ["interrupted"]

    executor = MagicMock()
    executor.finalize_stopped_worker.side_effect = finalize
    client, backend = local_session_client
    monkeypatch.setattr(backend, "_chat_engine", SimpleNamespace(is_streaming=False, conversation_executor=executor))
    emitted = MagicMock(side_effect=lambda *args: finished.set())
    win = SimpleNamespace(
        _reply_token=object(),
        _finalized_reply=None,
        _interrupt_complete=SimpleNamespace(emit=emitted),
        backend=client,
    )
    OpenAIChatToolWindow._launch_background_finalize(win)
    OpenAIChatToolWindow._launch_background_finalize(win)
    assert finished.wait(3)
    executor.take_stopped_worker.assert_called_once_with()
    executor.finalize_stopped_worker.assert_called_once_with(executor.take_stopped_worker.return_value, timeout_ms=None)
    assert len(calls) == 1 and calls[0][2] is not main_thread
    emitted.assert_called_once_with(["interrupted"], win._reply_token)
