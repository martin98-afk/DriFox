"""隐藏标签页时卸载已渲染批次、可见时不动的最小回归。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def _host(visible, unloaded, protected=()):
    return SimpleNamespace(
        _batch_cards=[[1], [2], None, [3]],
        _hidden_release_timer=MagicMock(),
        _is_virtual_recycling=False,
        _is_loading_history_batches=False,
        _is_jump_in_flight=lambda: False,
        isVisible=lambda: visible,
        _batch_must_stay_loaded=lambda idx: idx in protected,
        _unload_batch=unloaded.append,
        _release_idle_pool_if_all_hidden=lambda: None,
    )


def test_hidden_window_unloads_unprotected_batches():
    unloaded = []
    OpenAIChatToolWindow._release_hidden_batches(_host(False, unloaded, protected={1}))
    assert unloaded == [0, 3]


def test_visible_window_keeps_batches():
    unloaded = []
    OpenAIChatToolWindow._release_hidden_batches(_host(True, unloaded))
    assert unloaded == []


def test_release_idle_pool_keeps_cache_while_any_window_visible(monkeypatch):
    from plugins.qt_frontend import window_registry
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    cleared = []
    pool = WebViewPool()
    monkeypatch.setattr(WebViewPool, "_instance", pool)
    monkeypatch.setattr(pool, "clear", lambda: cleared.append(True))
    monkeypatch.setattr(
        window_registry,
        "alive_window_instances",
        lambda: [SimpleNamespace(isVisible=lambda: True)],
    )
    OpenAIChatToolWindow._release_idle_pool_if_all_hidden()
    assert cleared == []

    monkeypatch.setattr(
        window_registry,
        "alive_window_instances",
        lambda: [SimpleNamespace(isVisible=lambda: False)],
    )
    OpenAIChatToolWindow._release_idle_pool_if_all_hidden()
    assert cleared == [True]


def test_hidden_page_never_rebuilds_batches_from_old_scroll_timers():
    win = SimpleNamespace(_chat_page_hidden=True)
    OpenAIChatToolWindow._recycle_out_of_view_batches(win)
    OpenAIChatToolWindow._sync_visible_cards_on_scroll(win)


def test_release_retries_unsettled_cards_only_three_times():
    win = _host(False, [])
    for _ in range(5):
        OpenAIChatToolWindow._release_hidden_batches(win)
    assert win._hidden_release_timer.start.call_count == 3


def test_streaming_card_is_protected_even_after_current_card_changes():
    win = SimpleNamespace(_batch_cards=[[SimpleNamespace(_streaming=True)]], _current_assistant_card=None)
    assert OpenAIChatToolWindow._batch_is_streaming_or_welcome(win, 0)


def test_restore_recounts_once_for_the_entire_pass():
    win = SimpleNamespace(
        _message_batch=[[i] for i in range(20)],
        _render_message_to_card=MagicMock(),
        _recount_rendered_cards=MagicMock(),
    )
    OpenAIChatToolWindow._restore_pending_placeholder_batches(win, [(i, i) for i in range(20)])
    assert win._render_message_to_card.call_count == 20
    win._recount_rendered_cards.assert_called_once()
