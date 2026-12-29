"""历史导航复用同一版本的提问索引和上下文用量。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer
from plugins.qt_frontend.widgets import question_edge_navigator as nav
from plugins.qt_frontend.widgets.ui_helpers import is_short_cached_history, prepare_history_display


def test_cached_navigation_limits_synchronous_legacy_text():
    long_text = "粘贴的内容" * 30000
    message = {"role": "user", "content": long_text}
    assert is_short_cached_history({"messages": [message]})
    assert not is_short_cached_history({"messages": [message, message]})
    assert not is_short_cached_history({"messages": [dict(message, content=long_text * 2)]})
    assert is_short_cached_history({"messages": [dict(message, _turn_id="id", content=long_text * 2)]})
    assert not is_short_cached_history({"messages": []})
    assert not is_short_cached_history({"messages": [{"role": "assistant", "content": "答复"}] * 200})


def test_prepared_legacy_jump_checks_only_the_target(monkeypatch):
    messages: list[dict] = [{"role": "user", "content": f"第 {i} 个问题"} for i in range(400)]
    messages.extend(
        [
            {"role": "user", "content": "继续", "timestamp": "12:02"},
            {"role": "user", "content": "继续", "_hook_injected": True, "timestamp": "12:02"},
            {"role": "assistant", "content": "答复"},
            {"role": "user", "content": "继续", "timestamp": "12:02"},
        ]
    )
    session = SimpleNamespace(messages=messages, _messages_version=1)
    prepared = prepare_history_display(session, consolidated=True)
    index = prepared.batch_index
    assert index.prefix[-1] == len(prepared.previews) == 402
    reader = Mock(wraps=nav.question_identity)
    monkeypatch.setattr(nav, "question_identity", reader)
    for row, expected in ((399, 399), (400, 400), (401, 402)):
        key = prepared.previews[row].key
        assert nav.locate_question_batch(prepared.batches, key, batch_index=index) == expected
        reader.assert_called_once_with(prepared.batches[expected][0])
        reader.reset_mock()
    messages[-1]["content"] = "已编辑"
    assert nav.locate_question_batch(prepared.batches, key, batch_index=index) is None


def test_repeated_message_object_and_reordered_batches_use_verified_lookup():
    msg = {"role": "user", "content": "同一问题"}
    session = SimpleNamespace(messages=[msg, msg, {"role": "user", "content": "其他"}], _messages_version=1)
    prepared = prepare_history_display(session, consolidated=True)
    batches = prepared.batches
    batches[1], batches[2] = batches[2], batches[1]
    assert [
        nav.locate_question_batch(batches, row.key, batch_index=prepared.batch_index) for row in prepared.previews
    ] == [
        0,
        2,
        1,
    ]


@pytest.fixture
def usage(monkeypatch):
    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window._is_destroyed = window._is_streaming = window._ctx_usage_inflight = window._ctx_usage_pending = False
    window._ctx_usage_gen = window._last_context_refresh_time = 0
    window._reload_ctx_sid = None
    window._reload_ctx_used_tokens = 0
    window._current_assistant_card = None
    window.context_usage_ring = Mock()
    window._worker_actually_busy = lambda: False
    window._refresh_cache_stats = Mock()
    window._get_current_model_config = lambda: {"模型名称": "test"}
    session = SimpleNamespace(session_id="a", _messages_version=1)
    window.session_manager = Mock(get_current_session=lambda: session)
    window.backend = Mock()
    window.backend.get_context_usage_snapshot.return_value = {"used_tokens": 820, "budget_tokens": 1000}
    card = Mock(role="assistant")
    window._batch_cards = [[card]]
    window._message_batch = [[{"role": "assistant", "elapsed": 2, "token_usage": {"output": 50}}]]
    tasks, callbacks = [], []
    window._gen_thread_pool = Mock(start=tasks.append)
    window._ctx_usage_ready = Mock(emit=window._on_ctx_usage_ready)
    window._reload_ctx_ready = Mock(emit=window._on_reload_ctx_ready)
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: callbacks.append(callback))
    return window, session, card, tasks, callbacks


@pytest.mark.parametrize("ring_first", [False, True])
def test_one_snapshot_supplies_ring_and_history(usage, ring_first):
    window, _, card, tasks, _ = usage
    if ring_first:
        window._refresh_context_usage_indicator()
    window._restore_meta_from_batch(card, window._message_batch[0])
    window._restore_meta_from_batch(card, window._message_batch[0])
    window._refresh_context_usage_indicator()
    assert len(tasks) == 1
    window.backend.get_context_usage_snapshot.assert_not_called()
    tasks.pop().run()
    window.backend.get_context_usage_snapshot.assert_called_once()
    assert window.context_usage_ring.set_usage.call_args.args[1] == 820
    card.set_meta_info.assert_called_with(elapsed=2, token_usage={"total": 820, "output": 50})
    assert not window._ctx_usage_pending and window._reload_ctx_inflight_sid is None


@pytest.mark.parametrize("change", ["switch", "edit", "model", "empty"])
def test_history_waits_for_current_ring_result(usage, change):
    window, session, card, tasks, callbacks = usage
    window._kick_reload_ctx_snapshot(session, session.session_id)
    if change == "switch":
        session = SimpleNamespace(session_id="b", _messages_version=1)
        window.session_manager.get_current_session = lambda: session
        window._kick_reload_ctx_snapshot(session, session.session_id)
    elif change == "edit":
        session._messages_version += 1
    elif change == "model":
        window._refresh_context_usage_indicator(force=True)
    else:
        window.backend.get_context_usage_snapshot.return_value = {}
    assert len(tasks) == 1
    tasks.pop().run()
    card.set_meta_info.assert_not_called()
    assert len(callbacks) == 1
    callbacks.pop()()
    window.backend.get_context_usage_snapshot.return_value = {"used_tokens": 900, "budget_tokens": 1000}
    tasks.pop().run()
    card.set_meta_info.assert_called_once_with(elapsed=2, token_usage={"total": 900, "output": 50})
    assert window._reload_ctx_sid == session.session_id


def test_old_standalone_callback_does_not_cancel_new_request(usage):
    window, session, card, tasks, _ = usage
    window.context_usage_ring = None
    window._kick_reload_ctx_snapshot(session, session.session_id)
    session = SimpleNamespace(session_id="b", _messages_version=1)
    window.session_manager.get_current_session = lambda: session
    window._kick_reload_ctx_snapshot(session, session.session_id)
    tasks.pop(0).run()
    assert window._reload_ctx_inflight_sid == "b"
    window._kick_reload_ctx_snapshot(session, session.session_id)
    assert len(tasks) == 1
    tasks.pop().run()
    card.set_meta_info.assert_called_once_with(elapsed=2, token_usage={"total": 820, "output": 50})
