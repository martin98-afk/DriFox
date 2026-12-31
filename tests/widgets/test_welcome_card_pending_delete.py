# -*- coding: utf-8 -*-
"""_invalidate_welcome_card / _clear_chat_area 待删标记防闪退

根因（2026-10-15 13:41 / 13:42 连崩两次，源码版 python main.py）：
插件热重载（token-usage 删除后重装）→ UIPluginRegistry._refresh_welcome_cards
对 2 个窗口 _invalidate_welcome_card（hide + setParent(None) + deleteLater），
同时 rescheduled=2 → _schedule_initial_welcome 用 QTimer.singleShot 排重建
→ 回调 _show_initial_welcome → _clear_chat_area(delete_widgets=False)
→ takeAt(0) 把"已标记待删"的旧欢迎卡片取出来 → widget.hide()
→ 对已脱离父窗口树的 QWebEngineView 操作原生 HWND → ACCESS_VIOLATION。

deleteLater() 只把销毁事件排进队列，**不立即执行**，所以中间存在一个
"半死窗口期"：C++ 对象还活着、Python 引用还有效、但已无父窗口树。

修法：
1. _invalidate_welcome_card 摘除时先 chat_layout.removeWidget(cached)，
   并在 deleteLater 前打 _pending_delete 标记；
2. _clear_chat_area 收集阶段剔除带该标记的 widget，不进入 hide / 焦点摘除。

线程归属：两次崩溃线程都是主线程（Dummy-46 / tid 0x6bb8），
与跨线程无关——切勿再往"加主线程守卫"方向修。
"""

from unittest.mock import DEFAULT, MagicMock, patch

import pytest
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from tests.main_window_source import method_module


class TestInvalidateMarksPendingDelete:
    @pytest.fixture()
    def invalidated(self, qapp):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = QWidget()
        layout = QVBoxLayout(host)
        card = QWidget()
        layout.addWidget(card)
        window = MagicMock(_window_id="old", _welcome_card_cache={"old": card}, chat_layout=layout)
        events = MagicMock()
        # 按真实发生顺序记录布局摘除、隐藏、脱离父窗口和排队销毁。
        for obj, name in ((layout, "removeWidget"), (card, "hide"), (card, "setParent"), (card, "deleteLater")):
            spy = MagicMock(wraps=getattr(obj, name))
            setattr(obj, name, spy)
            events.attach_mock(spy, name)
        pending = []

        def record_pending():
            pending.append(getattr(card, "_pending_delete", False))
            return DEFAULT

        events.deleteLater.side_effect = record_pending
        OpenAIChatToolWindow._invalidate_welcome_card(window)
        assert not window._welcome_card_cache
        yield card, layout, events, pending
        host.deleteLater()

    def test_invalidate_sets_pending_delete_flag(self, invalidated):
        card, _, _, _ = invalidated
        assert card._pending_delete is True
        card.deleteLater.assert_called_once_with()

    def test_invalidate_removes_from_chat_layout(self, invalidated):
        card, layout, events, _ = invalidated
        layout.removeWidget.assert_called_once_with(card)
        assert layout.count() == 0 and card.parent() is None
        card.setParent.assert_called_once_with(None)
        assert [event[0] for event in events.mock_calls] == ["removeWidget", "hide", "setParent", "deleteLater"]

    def test_pending_delete_set_before_deletelater(self, invalidated):
        """在排队瞬间读取标记，事后补标无效。"""
        _, _, _, pending = invalidated
        assert pending == [True]


class TestClearChatAreaSkipsPendingDelete:
    @pytest.fixture(params=[False, True], ids=["reuse", "delete"])
    def cleared(self, qapp, request):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        host = QWidget()
        layout = QVBoxLayout(host)
        old, current = QWidget(), QWidget()
        old._pending_delete = True
        for card in (old, current):
            layout.addWidget(card)
            card.hide = MagicMock(wraps=card.hide)
        old.setParent = MagicMock(wraps=old.setParent)
        old.deleteLater = MagicMock(wraps=old.deleteLater)
        window = MagicMock(chat_layout=layout)
        window._defer_destroy_enabled.return_value = False
        owner = method_module("_clear_chat_area")
        # 记录调用时的卡片，防止后续原地删改列表掩盖先后顺序错误。
        detach = MagicMock()
        with (
            patch.object(owner, "_detach_focus_from_widgets", lambda cards: detach(list(cards))),
            patch.object(owner, "clear_global_render_cache"),
            patch.object(owner, "QTimer"),
        ):
            OpenAIChatToolWindow._clear_chat_area(window, delete_widgets=request.param)
        assert layout.count() == 0
        yield old, current, detach
        host.deleteLater()

    def test_clear_skips_pending_delete_widgets(self, cleared):
        old, current, _ = cleared
        old.hide.assert_not_called()
        old.setParent.assert_not_called()
        old.deleteLater.assert_not_called()
        current.hide.assert_called_once_with()

    def test_clear_skips_before_focus_detach(self, cleared):
        """焦点处理时就必须滤除待删卡片。"""
        _, current, detach = cleared
        detach.assert_called_once_with([current])


class TestBehavioralWithRealQt:
    """用真实 Qt 对象验证标记语义（offscreen 可跑）"""

    @pytest.fixture()
    def qapp(self):
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        return app

    def test_getattr_on_deleted_widget_returns_default(self, qapp):
        """对已 deleteLater 的 widget getattr(_pending_delete) 不抛异常"""

        w = QWidget()
        w._pending_delete = True
        w.deleteLater()
        # 先不 processEvents：对象仍活着，标记可读
        assert getattr(w, "_pending_delete", False) is True

    def test_removeWidget_empties_layout(self, qapp):
        """removeWidget 后 takeAt 取不到该 widget"""

        host = QWidget()
        lay = QVBoxLayout(host)
        w = QWidget()
        lay.addWidget(w)
        assert lay.count() == 1
        lay.removeWidget(w)
        assert lay.count() == 0
        # takeAt 循环拿不到
        got = []
        while lay.count():
            item = lay.takeAt(0)
            if item and item.widget():
                got.append(item.widget())
        assert got == []

    def test_hide_after_setparent_none_is_the_danger(self, qapp):
        """记录危险模式：setParent(None) 后仍持有引用，hide() 是崩溃动作。

        本测试不真的触发 AV（无法在测试进程内崩溃），只断言语义：
        widget 在 setParent(None) 后 parent() 为 None，但 sip 对象未删除。
        """
        from PyQt5 import sip

        parent = QWidget()
        w = QWidget(parent)
        assert w.parent() is parent
        w.setParent(None)
        assert w.parent() is None
        # 关键：此刻 sip.isdeleted 仍为 False → 现有存活探测拦不住

        assert sip.isdeleted(w) is False
