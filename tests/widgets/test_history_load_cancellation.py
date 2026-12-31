"""旧的异步切换请求只通知完成，避免继续准备或排队持有长会话。"""

import gc
import weakref
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend import dependencies, main_widget
from plugins.qt_frontend.widgets import ui_helpers
from tests.main_window_source import method_module


@pytest.mark.parametrize("cancel", ["read", "restore", "display", "none"])
@pytest.mark.parametrize("prepared_open", [True, False])
def test_displaced_load_finishes_without_stale_snapshot(monkeypatch, cancel, prepared_open):
    window = Mock()
    callbacks = []
    calls = []
    record = {"session_id": "doc", "messages": [{"role": "user", "content": "问题"}]}
    restored = SimpleNamespace(session_id="doc")
    prepared = object()
    replacement = object()

    def stage(name):
        calls.append(name)
        if name == cancel:
            window._pending_history_load = replacement

    def read(_sid, *, cache_messages):
        assert not cache_messages
        stage("read")
        return None if cancel == "read" else record

    def restore(*_args):
        stage("restore")
        return restored

    def prepare(session, *, consolidated):
        assert session is restored and consolidated
        stage("display")
        return prepared

    window.history_manager = SimpleNamespace(get_session_by_session_id=read)
    if prepared_open:
        window.history_manager.prepare_session_open = lambda sid: read(sid, cache_messages=False)
    window._gen_thread_pool.start = lambda task, _priority: callbacks.append(task)
    storage = Mock()
    storage.get.return_value = record
    monkeypatch.setattr(dependencies, "session_hooks", SimpleNamespace(get_session_storage=lambda: storage))
    monkeypatch.setattr(method_module("_kick_load_history_messages"), "create_session_from_record", restore)
    monkeypatch.setattr(ui_helpers, "prepare_history_display", prepare)
    main_widget.OpenAIChatToolWindow._kick_load_history_messages(window, {}, "doc")
    request = window._pending_history_load
    callbacks.pop().run()
    stages = ["read", "restore", "display"]
    assert calls == (stages if cancel == "none" else stages[: stages.index(cancel) + 1])
    storage.get.assert_not_called()
    if cancel == "none":
        window._history_load_ready.emit.assert_called_once_with(request, ({"session_id": "doc"}, restored, prepared))
    else:
        window._history_load_ready.emit.assert_called_once_with(request, None)
        assert window._pending_history_load is replacement

@pytest.mark.parametrize("kind", ["history", "branch", "ring", "footer"])
def test_waiting_job_does_not_keep_closed_window_alive(kind):
    class Window:
        _is_destroyed = False
        _is_streaming = False
        _refresh_context_usage_indicator = main_widget.OpenAIChatToolWindow._refresh_context_usage_indicator
        _context_usage_revision = staticmethod(main_widget.OpenAIChatToolWindow._context_usage_revision)
        _get_current_model_config = dict
        _current_project = "local"
        _ctx_usage_inflight = False

        def _worker_actually_busy(self):
            return False

        def bind(self, *_):
            raise AssertionError("已经关闭的窗口不应处理回调")

    tasks = []
    session = SimpleNamespace(session_id="doc", is_temp=False, messages=[{"role": "user"}] * 500, name="test")
    window = Window()
    window._gen_thread_pool = SimpleNamespace(start=lambda task, *_: tasks.append(task))
    window.backend = backend = Mock()
    window.history_manager = history = Mock()
    window.session_manager = SimpleNamespace(get_current_session=lambda: session)
    window.context_usage_ring = object() if kind == "ring" else None
    if kind == "history":
        main_widget.OpenAIChatToolWindow._kick_load_history_messages(
            window, {}, "doc", on_ready=window.bind, after_bind=window.bind
        )
    elif kind == "branch":
        assert main_widget.OpenAIChatToolWindow._prepare_large_branch(window)
    elif kind == "footer":
        main_widget.OpenAIChatToolWindow._kick_reload_ctx_snapshot(window, session, "doc")
    else:
        window._refresh_context_usage_indicator(force=True)
    assert len(tasks) == 1
    ref = weakref.ref(window)
    del window
    gc.collect()
    assert ref() is None
    tasks.pop().run()
    backend.get_context_usage_snapshot.assert_not_called()
    history.prepare_session_open.assert_not_called()
    history.prepare_branch_save.assert_not_called()
