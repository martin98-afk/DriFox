# -*- coding: utf-8 -*-
"""提问卡用户焦点追踪回归测试

用户焦点进入卡片（点击/键盘/焦点移入）→ userFocusChanged(True)，失焦（点卡外/隐藏）
→ userFocusChanged(False)。弹卡/翻页后的程序自动聚焦（_focus_default_button）
不得算作用户焦点，否则倒计时一弹卡就被冻结。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from PyQt5.QtCore import QEvent, QEventLoop, QPointF, Qt, QTimer
from PyQt5.QtGui import QKeyEvent, QMouseEvent
from PyQt5.QtWidgets import QApplication, QWidget

# app.* 延迟到 _setup 里导入（收集期早于共享 GL 上下文预热的模块级导入会踩 Qt 雷）
_APP = None


def _setup():
    global _APP
    from plugins.qt_frontend.widgets.cards.floating.question_floating_widget import QuestionFloatingWidget  # noqa: F401

    _APP = QApplication.instance() or QApplication(sys.argv)
    return _APP


def _pump(ms: int = 60):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _question():
    return [
        {
            "question": "请选择你的答案？",
            "options": [
                {"label": "选项A", "description": ""},
                {"label": "选项B", "description": ""},
            ],
            "multiple": False,
        }
    ]


def _make(questions=None, before_show=None):
    from plugins.qt_frontend.widgets.cards.floating.question_floating_widget import QuestionFloatingWidget

    w = QuestionFloatingWidget()
    if before_show is not None:
        before_show(w)
    w.show_question(questions or _question())
    w.resize(420, 600)
    w.show()
    _pump(120)
    return w


def _click(widget):
    ev = QMouseEvent(
        QEvent.MouseButtonPress, QPointF(5, 5), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier
    )
    QApplication.sendEvent(widget, ev)
    QApplication.processEvents()


def test_auto_focus_on_show_does_not_emit_user_focus():
    """弹卡自动聚焦到「下一步」按钮 ≠ 用户焦点（否则倒计时一弹卡就停）。"""
    _setup()
    events = []
    w = _make(before_show=lambda w: w.userFocusChanged.connect(events.append))
    assert w._next_btn.hasFocus(), "前置：弹卡后默认焦点应落在下一步按钮（自动聚焦）"
    assert events == [], f"自动聚焦不得触发用户焦点：{events}"
    w.hide()


def test_click_inside_card_sets_user_focus_and_outside_clears():
    _setup()
    w = _make()
    other = QWidget()
    other.resize(120, 80)
    other.show()
    _pump(30)
    events = []
    w.userFocusChanged.connect(events.append)

    _click(w._option_widgets[0])
    assert events == [True], "点击卡片内控件应视为用户焦点"

    _click(other)
    assert events == [True, False], "点击卡外控件应清除用户焦点（恢复倒计时）"
    other.hide()
    w.hide()


def test_key_press_inside_card_sets_user_focus():
    _setup()
    w = _make()
    events = []
    w.userFocusChanged.connect(events.append)

    ev = QKeyEvent(QEvent.KeyPress, Qt.Key_1, Qt.NoModifier, "1")
    QApplication.sendEvent(w._next_btn, ev)
    QApplication.processEvents()
    assert events == [True], "卡片内键盘输入应视为用户焦点"
    w.hide()


def test_focus_change_into_and_out_of_card():
    """焦点从卡外移入 → True；移出 → False（Tab / 程序调 setFocus 路径）。"""
    _setup()
    w = _make()
    w._window_active = lambda: True  # offscreen 多窗口下 activeWindow 不确定，固定为激活
    other = QWidget()
    events = []
    w.userFocusChanged.connect(events.append)

    w._on_app_focus_changed(other, w._next_btn)
    assert events == [True]
    w._on_app_focus_changed(w._next_btn, other)
    assert events == [True, False]
    w.hide()


def test_focus_from_none_is_ignored():
    """窗口初始激活给的默认焦点（old=None）是程序行为，不算用户焦点。"""
    _setup()
    w = _make()
    w._window_active = lambda: True
    events = []
    w.userFocusChanged.connect(events.append)

    w._on_app_focus_changed(None, w._next_btn)
    assert events == []
    w.hide()


def test_window_deactivate_clears_user_focus():
    """窗口失活（用户切去别的窗口/应用）→ 清除用户焦点，恢复倒计时。"""
    _setup()
    w = _make()
    events = []
    w.userFocusChanged.connect(events.append)

    _click(w._option_widgets[0])
    assert events == [True]
    QApplication.sendEvent(w, QEvent(QEvent.WindowDeactivate))
    assert events == [True, False]
    w.hide()


def test_clear_focus_after_option_click_keeps_user_focus():
    """真实鼠标点选项（不可聚焦控件）：Qt 会 clearFocus 当前焦点（focusChanged new=None），
    不得当作离开卡片清掉；只有焦点移到卡外控件才清。"""
    _setup()
    w = _make()
    events = []
    w.userFocusChanged.connect(events.append)
    assert w._next_btn.hasFocus(), "前置：弹卡后焦点在下一步按钮"

    _click(w._option_widgets[0])
    assert events == [True]

    # 真实点击后 Qt 的 clearFocus（焦点从卡内控件清成 None → focusChanged 信号同步到达）
    w._next_btn.clearFocus()
    _pump(20)
    assert events == [True], f"clearFocus 不得清掉用户焦点：{events}"

    # 用户真正把焦点移到卡外控件 → 清（恢复倒计时）
    other = QWidget()
    w._on_app_focus_changed(None, other)
    assert events == [True, False]
    w.hide()


def test_page_flip_clears_user_focus():
    """翻页进入新一页：上一页的用户焦点暂停清零，新页重新起算。"""
    _setup()
    questions = _question() + [
        {
            "question": "第二题？",
            "options": [{"label": "C", "description": ""}],
            "multiple": False,
        }
    ]
    w = _make(questions)
    events = []
    w.userFocusChanged.connect(events.append)

    _click(w._option_widgets[0])
    assert events == [True]
    w._on_next()
    _pump(30)
    assert events == [True, False], f"翻页应清除用户焦点：{events}"
    assert w._current_index == 1
    w.hide()


def test_hide_clears_user_focus():
    _setup()
    w = _make()
    events = []
    w.userFocusChanged.connect(events.append)

    _click(w._option_widgets[0])
    assert events == [True]
    w.hide()
    _pump(30)
    assert events == [True, False], "隐藏卡片应清除用户焦点"


def test_option_click_with_outside_ancestor_keeps_user_focus():
    """真实场景复现：卡片挂在卡外父容器（BottomCardContainer 之类）之下，点击选项的
    press 会沿父链传播到卡外祖先容器；传播跳不得被误判成「点卡外」把刚设上的
    用户焦点清掉（症状：点选项倒计时不停，只有点输入框才停）。"""
    _setup()
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.widgets.cards.floating.question_floating_widget import QuestionFloatingWidget

    host = QWidget()
    host.resize(520, 700)
    w = QuestionFloatingWidget(host)
    w.show_question(_question())
    w.resize(420, 600)
    host.show()
    _pump(60)
    w.show()
    _pump(120)

    events = []
    w.userFocusChanged.connect(events.append)
    QTest.mouseClick(w._option_widgets[0], Qt.LeftButton)
    _pump(60)
    assert events == [True], f"点击选项应保持用户焦点（不得被传播跳清掉）：{events}"
    assert w._user_focused is True
    w.hide()
    host.hide()
