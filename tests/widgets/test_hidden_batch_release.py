"""隐藏标签页时卸载已渲染批次、可见时不动的最小回归。"""

from types import SimpleNamespace

from app.main_widget import OpenAIChatToolWindow


def _host(visible, unloaded, protected=()):
    return SimpleNamespace(
        _batch_cards=[[1], [2], None, [3]],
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
    from app.core.infra import window_registry
    from app.main_widget import OpenAIChatToolWindow
    from app.widgets.webview_pool import WebViewPool

    cleared = []
    monkeypatch.setattr(WebViewPool, "clear", lambda self: cleared.append(True))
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
