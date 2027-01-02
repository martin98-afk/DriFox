# -*- coding: utf-8 -*-
"""欢迎卡片刷新定向：window_id 过滤 + 页签未变不重建整卡。

背景（2027-01-02）：
- ``EV_WELCOME_TAB_REFRESHED`` 契约里 ``window_id`` 可选（缺省 = 全窗口），
  但 ``MessageCard._on_refresh`` 只看 mode_key：任何窗口的定向刷新都会让所有
  处于同 mode 的欢迎卡片跟着重渲。现在按 window_id 过滤，其他窗口的卡片不再响应。
- ``UIPluginRegistry._refresh_welcome_cards`` 在插件 UI 加载/卸载时无条件
  ``_invalidate_welcome_card``（销毁整卡 + QWebEngineView）。同 key 热重载
  （tab 集合没变）时改为就地重渲染当前 mode，不再让所有欢迎卡片整卡闪一下。
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.conversation.welcome_mixin import WelcomeMixin
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.welcome_footer import WelcomeFooter


def test_welcome_refresh_event_respects_window_id(qtbot):
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    card._welcome_mode = "assistants"
    card._content_data = []
    card._parent = SimpleNamespace(_window_id="w-A")
    card._refresh_welcome_plugin_incremental = Mock(return_value=True)

    cb = card._welcome_refresh_cb
    assert cb is not None

    # 定向其他窗口：本卡片不刷新
    cb({"mode_key": "assistants", "window_id": "w-B"})
    card._refresh_welcome_plugin_incremental.assert_not_called()

    # 定向本窗口：刷新
    cb({"mode_key": "assistants", "window_id": "w-A"})
    card._refresh_welcome_plugin_incremental.assert_called_once_with("assistants")

    # 无 window_id = 全窗口（旧插件兼容）
    card._refresh_welcome_plugin_incremental.reset_mock()
    cb({"mode_key": "assistants"})
    card._refresh_welcome_plugin_incremental.assert_called_once_with("assistants")


def test_welcome_own_window_id_fallback_chain(qtbot):
    """父链优先（零成本）→ window() → ctx provider 兜底；全空返回空串。"""

    def card_with(parent_wid="", window_wid="", ctx_wid=""):
        parent = SimpleNamespace(_window_id=parent_wid) if parent_wid else None
        win = SimpleNamespace(_window_id=window_wid)
        return SimpleNamespace(
            _parent=parent,
            window=lambda: win,
            _get_welcome_window_context=lambda: {"window_id": ctx_wid} if ctx_wid else {},
        )

    assert MessageCard._welcome_own_window_id(card_with("w-p", "w-w", "w-c")) == "w-p"
    assert MessageCard._welcome_own_window_id(card_with("", "w-w", "w-c")) == "w-w"
    assert MessageCard._welcome_own_window_id(card_with("", "", "w-c")) == "w-c"
    assert MessageCard._welcome_own_window_id(card_with()) == ""


def test_welcome_refresh_event_fails_open_without_own_window_id(qtbot):
    """无法判定自身 window_id 时退化为响应定向事件（不静默吞掉刷新）。"""
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    card._welcome_mode = "assistants"
    card._content_data = []
    card._parent = None
    card._welcome_ctx_provider = lambda: {}
    card._refresh_welcome_plugin_incremental = Mock(return_value=True)

    card._welcome_refresh_cb({"mode_key": "assistants", "window_id": "w-B"})
    card._refresh_welcome_plugin_incremental.assert_called_once_with("assistants")


@pytest.fixture()
def reg():
    # reset() 会把 _instance 置空：必须先 reset 再取，保证 reg 就是当前单例
    UIPluginRegistry.get_instance().reset()
    registry = UIPluginRegistry.get_instance()
    registry.register_welcome_tab(
        plugin_name="token-usage",
        mode_key="token-usage",
        label="用量",
        render_func=lambda ctx: "<div></div>",
    )
    yield registry
    UIPluginRegistry.get_instance().reset()


def _window(card, *, stale=False, rerender_ok=True):
    return SimpleNamespace(
        _window_id="w1",
        _welcome_card_cache={"w1": card},
        _displayed_session_id=None,
        _invalidate_welcome_card=Mock(),
        _schedule_initial_welcome=Mock(),
        _show_initial_welcome=Mock(),
        _rerender_welcome_card=Mock(return_value=rerender_ok),
        _welcome_card_tabs_stale=lambda: stale,
    )


def test_same_plugin_tab_set_rerenders_in_place(reg):
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=False)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards({"token-usage"})

    mw._rerender_welcome_card.assert_called_once_with()
    mw._invalidate_welcome_card.assert_not_called()
    mw._schedule_initial_welcome.assert_not_called()


def test_other_plugin_unchanged_card_untouched(reg):
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=False)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards({"someone-else"})

    mw._rerender_welcome_card.assert_not_called()
    mw._invalidate_welcome_card.assert_not_called()
    mw._schedule_initial_welcome.assert_not_called()


def test_changed_tab_set_still_invalidates(reg):
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=True)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards({"token-usage"})

    mw._invalidate_welcome_card.assert_called_once_with()
    mw._schedule_initial_welcome.assert_called_once_with()
    mw._rerender_welcome_card.assert_not_called()


def test_rerender_failure_falls_back_to_invalidate(reg):
    """_rerender_welcome_card 返回 False（异常/无有效卡片）→ 回退整卡重建。"""
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=False, rerender_ok=False)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards({"token-usage"})

    mw._rerender_welcome_card.assert_called_once_with()
    mw._invalidate_welcome_card.assert_called_once_with()
    mw._schedule_initial_welcome.assert_called_once_with()


def test_changed_tabs_sync_in_place_without_invalidate(reg):
    """tab 集合变化（热重载 unload 阶段）优先就地同步 tab 栏，不销毁整卡。"""
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=True)
    mw._sync_welcome_card_tabs = Mock(return_value=True)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards({"token-usage"})

    mw._sync_welcome_card_tabs.assert_called_once_with()
    mw._invalidate_welcome_card.assert_not_called()
    mw._schedule_initial_welcome.assert_not_called()


class _FakeWelcomeWindow:
    _rerender_welcome_card = WelcomeMixin._rerender_welcome_card
    _sync_welcome_card_tabs = WelcomeMixin._sync_welcome_card_tabs
    _welcome_card_tabs_stale = WelcomeMixin._welcome_card_tabs_stale

    def __init__(self, card):
        self._window_id = "w1"
        self._welcome_card_cache = {"w1": card}

    @staticmethod
    def _initial_welcome_mode():
        return "sessions"


def test_sync_welcome_card_tabs_updates_label(reg, qtbot):
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    win = _FakeWelcomeWindow(card)
    assert win._welcome_card_tabs_stale() is False

    reg.register_welcome_tab(
        plugin_name="token-usage",
        mode_key="token-usage",
        label="用量统计",
        render_func=lambda ctx: "<div></div>",
    )
    assert win._welcome_card_tabs_stale() is True
    assert win._sync_welcome_card_tabs() is True
    assert card._welcome_tab_labels[-1] == "用量统计"
    assert win._welcome_card_tabs_stale() is False


def test_refresh_keeps_welcome_footer_tabs_visible_without_window_resize(reg, qtbot, qapp):
    window = QWidget()
    qtbot.addWidget(window)
    layout = QVBoxLayout(window)
    card = MessageCard("welcome", parent=window, animate_entry=False)
    composer = QWidget(window)
    footer = WelcomeFooter(window, composer)
    layout.addWidget(card, 1)
    layout.addWidget(footer)
    layout.addWidget(composer)
    footer.attach(card)
    window.resize(760, 580)
    window.show()
    qapp.processEvents()
    tabs = card._welcome_tab_host
    assert tabs is not None
    assert all(tabs.rect().contains(btn.geometry()) for btn in card._welcome_tab_buttons)
    before = window.size()

    win = _FakeWelcomeWindow(card)
    win._invalidate_welcome_card = Mock()
    reg._window_main_widgets = {"w1": win}
    reg.register_welcome_tab(
        plugin_name="token-usage",
        mode_key="token-usage",
        label="用量统计",
        render_func=lambda ctx: "<div></div>",
    )
    reg._refresh_welcome_cards({"token-usage"})
    qapp.processEvents()
    qapp.processEvents()

    assert card._welcome_tab_labels[-1] == "用量统计"
    assert window.size() == before
    for btn in card._welcome_tab_buttons:
        assert btn.isVisible()
        assert tabs.rect().contains(btn.geometry()), (tabs.rect(), btn.geometry())


def test_hot_reload_reflows_footer_from_one_to_two_rows_without_resize(reg, qtbot, qapp):
    window = QWidget()
    qtbot.addWidget(window)
    layout = QVBoxLayout(window)
    card = MessageCard("welcome", parent=window, animate_entry=False)
    composer = QWidget(window)
    footer = WelcomeFooter(window, composer)
    layout.addWidget(card, 1)
    layout.addWidget(footer)
    layout.addWidget(composer)
    footer.attach(card)
    window.resize(400, 580)
    window.show()
    qtbot.waitUntil(lambda: card._welcome_tab_host.isVisible())
    tabs = card._welcome_tab_host
    before = window.size()
    width = tabs.width()
    one_row = tabs.height()
    assert len({btn.y() for btn in card._welcome_tab_buttons}) == 1
    win = _FakeWelcomeWindow(card)
    win._invalidate_welcome_card = Mock()
    reg._window_main_widgets = {"w1": win}
    # Add enough real plugin tabs to force wrapping, without resizing the outer window.
    for i, label in enumerate(("Project dashboard", "Activity history", "Runtime settings")):
        reg.register_welcome_tab(f"extra-{i}", f"extra-{i}", label, lambda ctx: "<div></div>")
    reg._refresh_welcome_cards({f"extra-{i}" for i in range(3)})

    def fully_visible():
        rows = {btn.y() for btn in card._welcome_tab_buttons}
        return (
            len(rows) > 1
            and tabs.height() > one_row
            and tabs.height() == card._welcome_tabs_bar_layout.heightForWidth(tabs.width())
            and all(
                btn.isVisible()
                and tabs.rect().contains(btn.geometry())
                and btn.visibleRegion().contains(btn.rect().center())
                for btn in card._welcome_tab_buttons
            )
        )

    qtbot.waitUntil(fully_visible)
    assert window.size() == before and tabs.width() == width
    assert footer._card is card and card._welcome_tab_host is tabs
    for i in range(3):
        reg.unload_plugin(f"extra-{i}")
    qtbot.waitUntil(
        lambda: (
            len({btn.y() for btn in card._welcome_tab_buttons}) == 1
            and tabs.height() == one_row
            and all(tabs.rect().contains(btn.geometry()) for btn in card._welcome_tab_buttons)
        )
    )
    assert window.size() == before


def test_footer_remeasures_when_tab_size_hint_changes_without_resize(reg, qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    layout = QVBoxLayout(window)
    card = MessageCard("welcome", parent=window, animate_entry=False)
    composer = QWidget(window)
    footer = WelcomeFooter(window, composer)
    layout.addWidget(card, 1)
    layout.addWidget(footer)
    layout.addWidget(composer)
    footer.attach(card)
    window.resize(400, 580)
    window.show()
    qtbot.waitUntil(lambda: card._welcome_tab_host.isVisible())
    tabs = card._welcome_tab_host
    one_row = tabs.height()
    before = window.size()
    win = _FakeWelcomeWindow(card)
    win._invalidate_welcome_card = Mock()
    reg._window_main_widgets = {"w1": win}
    reg.register_welcome_tab("extra", "extra", "A", lambda ctx: "<div></div>")
    reg._refresh_welcome_cards({"extra"})
    qtbot.waitUntil(
        lambda: (
            len(card._welcome_tab_buttons) == 3
            and all(tabs.rect().contains(btn.geometry()) for btn in card._welcome_tab_buttons)
        )
    )
    # Qt can deliver the final text/font size hint after the in-place rebuild.
    # Change real label size at fixed width; no resizeEvent is generated by the window.
    btn = card._welcome_tab_buttons[-1]
    btn.set_text("W" * 20)
    qtbot.waitUntil(lambda: len({b.y() for b in card._welcome_tab_buttons}) > 1)
    qtbot.waitUntil(
        lambda: (
            tabs.height() > one_row
            and all(
                tabs.rect().contains(b.geometry()) and b.visibleRegion().contains(b.rect().center())
                for b in card._welcome_tab_buttons
            )
        )
    )
    assert window.size() == before
    btn.set_text("A")
    qtbot.waitUntil(lambda: tabs.height() == one_row and len({b.y() for b in card._welcome_tab_buttons}) == 1)


def test_sync_welcome_card_tabs_falls_back_when_current_tab_unloaded(reg, qtbot):
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    win = _FakeWelcomeWindow(card)
    card._welcome_mode = "token-usage"
    reg._welcome_tabs.pop("token-usage", None)  # 模拟插件卸载摘掉 tab
    assert win._welcome_card_tabs_stale() is True

    assert win._sync_welcome_card_tabs() is True

    assert card._welcome_tab_ids == ["sessions"]
    assert card._welcome_mode == "sessions"


def test_preferred_welcome_tab_restored_after_unload_and_reload(reg, qtbot):
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    win = _FakeWelcomeWindow(card)
    card.set_welcome_mode("token-usage")
    reg._welcome_tabs.pop("token-usage")
    assert win._sync_welcome_card_tabs()
    assert card._welcome_mode == "sessions"
    assert card._welcome_deferred_mode == "token-usage"

    reg.register_welcome_tab("token-usage", "token-usage", "用量", lambda ctx: "<p>最新</p>")
    assert win._sync_welcome_card_tabs()
    assert card._welcome_mode == "token-usage"
    assert card._welcome_deferred_mode == ""


def test_manual_selection_cancels_preferred_tab_restore(reg, qtbot):
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    win = _FakeWelcomeWindow(card)
    card.set_welcome_mode("token-usage")
    reg._welcome_tabs.pop("token-usage")
    assert win._sync_welcome_card_tabs()
    assert card._welcome_deferred_mode == "token-usage"

    with qtbot.waitSignal(card.welcomeModeChanged) as selection:
        card._on_welcome_mode_tab_clicked("sessions")
    assert selection.args == ["sessions"]
    assert not card._welcome_deferred_mode
    reg.register_welcome_tab("token-usage", "token-usage", "用量", lambda ctx: "<p>最新</p>")
    assert win._sync_welcome_card_tabs()
    assert card._welcome_mode == "sessions"


def test_hidden_conversation_welcome_cards_are_invalidated_without_render(reg, qtbot):
    render = Mock(return_value="<p>更新</p>")
    windows = {}
    for i in range(12):
        card = MessageCard("welcome", animate_entry=False)
        qtbot.addWidget(card)
        card.set_welcome_mode("token-usage")
        card.hide()
        win = _FakeWelcomeWindow(card)
        win._displayed_session_id = f"conversation-{i}"
        win._invalidate_welcome_card = Mock()
        windows[str(i)] = win
    reg.register_welcome_tab("token-usage", "token-usage", "用量", render)
    reg._window_main_widgets = windows
    reg._refresh_welcome_cards({"token-usage"})
    render.assert_not_called()
    for win in windows.values():
        win._invalidate_welcome_card.assert_called_once_with()


def test_hidden_empty_welcome_refresh_coalesces_until_shown(reg, qtbot, qapp):
    class Window(QWidget):
        _rerender_welcome_card = WelcomeMixin._rerender_welcome_card
        _sync_welcome_card_tabs = WelcomeMixin._sync_welcome_card_tabs
        _welcome_card_tabs_stale = WelcomeMixin._welcome_card_tabs_stale
        _welcome_project_context_key = WelcomeMixin._welcome_project_context_key
        _prepare_cached_welcome_card = WelcomeMixin._prepare_cached_welcome_card
        _initial_welcome_mode = staticmethod(lambda: "sessions")

        def __init__(self):
            super().__init__()
            card = MessageCard("welcome", parent=self, animate_entry=False)
            self._window_id = "w1"
            self._welcome_card_cache = {"w1": card}
            self._displayed_session_id = None
            self._invalidate_welcome_card = Mock()
            self._schedule_initial_welcome = Mock()
            QVBoxLayout(self).addWidget(card)

    win = Window()
    qtbot.addWidget(win)
    card = win._welcome_card_cache["w1"]
    card.set_welcome_mode("token-usage")
    reg._window_main_widgets = {"w1": win}
    render = Mock(return_value="<p>更新</p>")
    reg.register_welcome_tab("token-usage", "token-usage", "更新", render)
    reg._refresh_welcome_cards({"token-usage"})
    reg._refresh_welcome_cards({"token-usage"})
    render.assert_not_called()
    win._invalidate_welcome_card.assert_not_called()
    assert card._welcome_registry_dirty
    win.show()
    qapp.processEvents()
    qapp.processEvents()
    render.assert_called_once()
    assert not card._welcome_registry_dirty
    assert card._welcome_tab_labels[-1] == "更新"


def test_single_welcome_reused_within_project_and_refreshes_in_place_across_projects(reg, qtbot):
    from plugins.qt_frontend.widgets.conversation.message_batches_mixin import MessageBatchMixin
    class Window(QWidget):
        _get_or_create_welcome_card = MessageBatchMixin._get_or_create_welcome_card
        _rerender_welcome_card = WelcomeMixin._rerender_welcome_card
        _sync_welcome_card_tabs = WelcomeMixin._sync_welcome_card_tabs
        _welcome_card_tabs_stale = WelcomeMixin._welcome_card_tabs_stale
        _welcome_project_context_key = WelcomeMixin._welcome_project_context_key
        _prepare_cached_welcome_card = WelcomeMixin._prepare_cached_welcome_card
        _initial_welcome_mode = staticmethod(lambda: "token-usage")

        def __init__(self):
            super().__init__()
            self._window_id = "w1"
            self._welcome_card_cache = {}
            self._current_project = "A"
            self._current_workdir = {"A": "/a", "B": "/b"}
            self._current_session_id = "a0"
            self._displayed_session_id = None
            self.handle_recommended_question = Mock()
            self._on_welcome_mode_changed = Mock()
            self._invalidate_welcome_card = Mock()
            QVBoxLayout(self)

        def _build_ui_context(self):
            return {"project_name": self._current_project,
                    "project_root": self._current_workdir[self._current_project],
                    "session_id": self._current_session_id}

    contexts = []
    def render(ctx):
        contexts.append((ctx["project_name"], ctx["project_root"], ctx["session_id"]))
        return "<p>内容</p>"
    reg.register_welcome_tab("token-usage", "token-usage", "用量", render)
    win = Window()
    qtbot.addWidget(win)
    win.show()
    card = win._get_or_create_welcome_card()
    win.layout().addWidget(card)
    assert contexts == [("A", "/a", "a0")]
    for i in range(1, 13):
        win._current_session_id = f"a{i}"
        card.hide()
        assert win._get_or_create_welcome_card() is card
        card.show()
    assert len(contexts) == 1
    win._current_project = "B"
    win._current_session_id = "b1"
    assert win._get_or_create_welcome_card() is card
    assert contexts[-1] == ("B", "/b", "b1") and len(contexts) == 2

    # 真正的插件变化仍会刷新；后台会话的通知只留一份待处理意图。
    win._displayed_session_id = "b1"
    card.hide()
    reg._window_main_widgets = {"w1": win}
    reg._refresh_welcome_cards({"token-usage"})
    reg._refresh_welcome_cards({"token-usage"})
    assert len(contexts) == 2 and card._welcome_registry_dirty
    assert win._welcome_card_cache["w1"] is card
    win._displayed_session_id = None
    assert win._get_or_create_welcome_card() is card
    assert len(contexts) == 3
    assert not card._welcome_registry_dirty
    win._invalidate_welcome_card.assert_not_called()

    # 插件直接注册尚未安排 refresh 回执，首次再次显示必须核对当前 tab 注册表。
    reg.register_welcome_tab("late-owner", "late-mode", "后注册页", lambda ctx: "<p>后注册</p>")
    assert not card._welcome_registry_dirty and "late-mode" not in card._welcome_tab_ids
    assert win._get_or_create_welcome_card() is card
    assert "late-mode" in card._welcome_tab_ids
    assert len(contexts) == 4


def test_unloaded_mode_is_stale_even_when_buttons_were_never_synced(reg, qtbot):
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    win = _FakeWelcomeWindow(card)
    initial_ids = list(card._welcome_tab_ids)
    reg.register_welcome_tab("late-owner", "late-mode", "后注册页", lambda ctx: "<p>后注册</p>")
    card.set_welcome_mode("late-mode")
    assert card._welcome_tab_ids == initial_ids
    reg._welcome_tabs.pop("late-mode")
    assert card._welcome_tab_ids == initial_ids
    assert win._welcome_card_tabs_stale()
    assert win._sync_welcome_card_tabs()
    assert card._welcome_mode == "sessions"


def test_rerender_welcome_card_returns_bool(qtbot):
    """真实 _rerender_welcome_card：成功 True；set_welcome_mode 抛异常 False。"""
    card = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(card)
    card._welcome_mode = "token-usage"
    window = SimpleNamespace(_window_id="w1", _welcome_card_cache={"w1": card})
    assert WelcomeMixin._rerender_welcome_card(window) is True

    card.set_welcome_mode = Mock(side_effect=RuntimeError("boom"))
    assert WelcomeMixin._rerender_welcome_card(window) is False


def test_unspecified_plugin_rerenders_in_place_when_tabs_unchanged(reg):
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=False)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards(None)  # 未指定插件（旧调用方）→ 不按插件裁剪

    # 未指定插件 + 页签集合没变：就地重渲染，仍不销毁整卡
    mw._rerender_welcome_card.assert_called_once_with()
    mw._invalidate_welcome_card.assert_not_called()


def test_unspecified_plugin_still_invalidates_stale_card(reg):
    card = SimpleNamespace(_welcome_mode="token-usage")
    mw = _window(card, stale=True)
    reg._window_main_widgets = {"w1": mw}

    reg._refresh_welcome_cards(None)

    mw._invalidate_welcome_card.assert_called_once_with()
    mw._schedule_initial_welcome.assert_called_once_with()


def test_tab_label_change_marks_card_stale(reg, qapp):
    """key 不变但 label 变了（热重载改 tab 文案）→ 必须判陈旧走重建。"""
    card = MessageCard("welcome", animate_entry=False)
    window = SimpleNamespace(_window_id="w1", _welcome_card_cache={"w1": card})
    assert WelcomeMixin._welcome_card_tabs_stale(window) is False

    reg.register_welcome_tab(
        plugin_name="token-usage",
        mode_key="token-usage",
        label="用量统计",
        render_func=lambda ctx: "<div></div>",
    )
    assert WelcomeMixin._welcome_card_tabs_stale(window) is True
    card.deleteLater()


def test_schedule_flush_carries_plugin_names(reg, qapp):
    seen = []
    reg._refresh_welcome_cards = lambda target=None: seen.append(target)
    reg._schedule_welcome_refresh("token-usage")
    reg._schedule_welcome_refresh("assistant_hub")
    qapp.processEvents()
    assert seen == [{"token-usage", "assistant_hub"}]


def test_schedule_without_plugin_flushes_as_full(reg, qapp):
    seen = []
    reg._refresh_welcome_cards = lambda target=None: seen.append(target)
    reg._schedule_welcome_refresh("token-usage")
    reg._schedule_welcome_refresh()
    qapp.processEvents()
    assert seen == [None]


def _stub_event_bus(monkeypatch):
    import drifox_zero.sdk as sdk

    bus = Mock()
    monkeypatch.setattr(sdk, "EV_WELCOME_TAB_REFRESHED", "welcome_tab_refreshed", raising=False)
    monkeypatch.setattr(sdk, "UIEventBus", Mock(get_instance=Mock(return_value=bus)), raising=False)
    return bus


def test_assistant_hub_select_targets_window(monkeypatch, qapp):
    bus = _stub_event_bus(monkeypatch)
    from plugins.assistant_hub import ui as hub_ui

    mod = Mock()
    monkeypatch.setattr(hub_ui, "_welcome_panel_module", lambda: mod)
    mgr = Mock()
    mgr.has.return_value = True
    monkeypatch.setattr(hub_ui, "_with_manager", lambda: mgr)

    hub_ui._on_welcome_select("aid-1|", {"window_id": "w-1"})
    qapp.processEvents()
    bus.publish.assert_called_once_with("welcome_tab_refreshed", mode_key="assistants", window_id="w-1")


def test_assistant_hub_global_toggle_broadcasts(monkeypatch, qapp):
    """记忆/经验开关是全局配置 → 广播（不带 window_id），所有窗口回显。"""
    bus = _stub_event_bus(monkeypatch)
    from plugins.assistant_hub import ui as hub_ui

    a = Mock(memory_enabled=True, experience_enabled=False)
    mgr = Mock()
    mgr.get.return_value = a
    monkeypatch.setattr(hub_ui, "_with_manager", lambda: mgr)
    monkeypatch.setattr(hub_ui, "_welcome_panel_module", lambda: Mock())

    hub_ui._on_welcome_toggle("aid-1|memory", {"window_id": "w-1"})
    qapp.processEvents()
    bus.publish.assert_called_once_with("welcome_tab_refreshed", mode_key="assistants")


def test_assistant_hub_global_primary_broadcasts(monkeypatch, qapp):
    bus = _stub_event_bus(monkeypatch)
    from plugins.assistant_hub import ui as hub_ui

    mgr = Mock()
    mgr.has.return_value = True
    monkeypatch.setattr(hub_ui, "_with_manager", lambda: mgr)

    hub_ui._on_welcome_primary("aid-1", {"window_id": "w-1"})
    qapp.processEvents()
    bus.publish.assert_called_once_with("welcome_tab_refreshed", mode_key="assistants")
