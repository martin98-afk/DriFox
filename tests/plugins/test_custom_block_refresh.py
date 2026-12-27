"""界面通知按实际变化的渲染类型分片，过期的界面任务不能保活控件。"""

from types import SimpleNamespace
from weakref import ref

from PyQt5 import sip
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend import window_registry
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets import custom_refresh
from plugins.qt_frontend.widgets.cards import global_card_controller
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.render.blocks import KIND_CUSTOM, KIND_TEXT, BlockRender
from plugins.qt_frontend.widgets.render.cache import BlockCache


def _window(monkeypatch, qtbot):
    win = QWidget()
    qtbot.addWidget(win)
    win._is_destroyed = False
    monkeypatch.setattr(window_registry, "window_instances", [ref(win)])
    return win


def _card(win, kind):
    card = MessageCard("assistant", parent=win, animate_entry=False, show_footer=False)
    card._content_data = [{"type": "custom", "custom_type": kind, "data": {}}]
    card._lazy_rendered = True
    updates = []
    card.viewer = SimpleNamespace(
        _markdown_text="", _schedule_render=lambda immediate: updates.append(immediate), _block_cache=BlockCache()
    )
    return card, updates


def test_unrelated_notifications_do_not_scan_cards_or_rebuild_picker(fresh_registry, monkeypatch, qtbot):
    win = _window(monkeypatch, qtbot)
    scans, wall = [], []
    monkeypatch.setattr(win, "findChildren", lambda cls: scans.append(cls) or [])
    monkeypatch.setattr(window_registry, "last_hot_reload_fingerprint", None)
    monkeypatch.setattr(OpenAIChatToolWindow, "_last_hot_reload_at", 0)
    controller = SimpleNamespace(refresh_provider_wall=lambda: wall.append(True))
    monkeypatch.setattr(global_card_controller, "get_global_card_controller", lambda: controller)
    caller = SimpleNamespace(backend=True, _show_reload_status=lambda name: None)
    fresh_registry.register_content_renderer("other", "other", lambda *_: "ignored")
    for seq, providers in enumerate((False, True)):
        OpenAIChatToolWindow._on_plugin_hot_reload(
            caller, {"_event_seq": seq, "_plugin_name": "button", "ui": not providers, "providers": providers}
        )
    qtbot.wait(15)
    assert wall == [True] and not scans


def test_changes_use_latest_renderer_and_removal_clears_old_html(fresh_registry, monkeypatch, qtbot):
    reg = fresh_registry
    win = _window(monkeypatch, qtbot)
    first, a = _card(win, "first")
    second, b = _card(win, "second")
    other, c = _card(win, "other")
    lazy, d = _card(win, "first")
    lazy._lazy_rendered = False
    other._content_data.append({"type": "text", "_pend": ["still pending"]})
    cache = first.viewer._block_cache
    cache.put("x", BlockRender(KIND_CUSTOM, "x", "old"))
    cache.put("y", BlockRender(KIND_TEXT, "y", "keep"))
    try:
        for plugin, kind in (("one", "first"), ("two", "second")):
            reg.register_content_renderer(plugin, kind, lambda *_: "initial")
            reg.refresh_custom_blocks(plugin)
        calls = []
        reg.register_content_renderer("one", "first", lambda *_: calls.append(1) or "new")
        reg.refresh_custom_blocks("one")
        qtbot.waitUntil(lambda: bool(a and b))
        assert a == b == [True] and not c and not d and calls == [1]
        assert "new" in first.viewer._markdown_text and "initial" in second.viewer._markdown_text
        assert cache.get("x") is None and cache.get("y").html == "keep"
        assert other._content_data[-1]["_pend"] == ["still pending"]
        assert reg.unload_plugin("one")
        reg.refresh_custom_blocks("one")
        qtbot.waitUntil(lambda: len(a) == 2)
        assert first.viewer._markdown_text == "[自定义内容块: first]"
        assert b == [True] and calls == [1]
    finally:
        for card in (first, second, other, lazy):
            card.viewer = None


def test_slice_skips_deleted_cards_and_reset_cancels_pending(fresh_registry, monkeypatch, qtbot):
    win = _window(monkeypatch, qtbot)
    first, a = _card(win, "x")
    second, b = _card(win, "x")
    third, c = _card(win, "x")
    callbacks = []
    monkeypatch.setattr(custom_refresh, "_SLICE_SECONDS", 0)
    monkeypatch.setattr(custom_refresh, "QTimer", SimpleNamespace(singleShot=lambda ms, fn: callbacks.append(fn)))
    fresh_registry.refresh_custom_blocks("")
    callbacks.pop()()
    callbacks.pop()()
    assert a == [True] and not b and not c
    second.viewer = None
    sip.delete(second)
    callbacks.pop()()
    assert not b and not c
    fresh_registry.reset()
    callbacks.pop()()
    assert not c and not callbacks
    first.viewer = third.viewer = None


def test_reentrant_renderer_cannot_write_into_replacement_view(fresh_registry, monkeypatch, qtbot):
    win = _window(monkeypatch, qtbot)
    card, updates = _card(win, "first")
    replacement = SimpleNamespace(_markdown_text="replacement", _schedule_render=lambda **kwargs: updates.append(True))

    def render(*args):
        card.viewer = replacement
        return "stale"

    try:
        fresh_registry.register_content_renderer("one", "first", render)
        assert not card.rerender_custom_blocks("one")
        assert card.viewer is replacement and replacement._markdown_text == "replacement" and not updates
    finally:
        card.viewer = None
