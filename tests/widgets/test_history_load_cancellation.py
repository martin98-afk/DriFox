"""旧的异步切换请求只通知完成，避免继续准备或排队持有长会话。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend import dependencies, main_widget
from plugins.qt_frontend.widgets import ui_helpers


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
    monkeypatch.setattr(main_widget, "create_session_from_record", restore)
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
