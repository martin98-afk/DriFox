"""交互反馈首帧、反向、隐藏复位及密集搜索回归。"""

from unittest.mock import Mock

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.qt.controls import LineEdit, PrimaryPushButton, TransparentToolButton
from plugins.qt_frontend.utils.design_tokens import Animations, Colors
from plugins.qt_frontend.widgets.context_usage_ring import ContextUsageRing
from plugins.qt_frontend.widgets.custom_title_bar import CustomTabButton
from plugins.qt_frontend.widgets.message_search import search_highlight_script
from plugins.qt_frontend.widgets.tab_hover_card import TabHoverCard
from tests.widgets.test_message_search import search_page  # noqa: F401


def test_default_tool_tint_reverses_and_resets(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(Colors, "HOVER_BG", "rgba(60,144,245,0.2)")
    button = TransparentToolButton()
    qtbot.addWidget(button)
    button.setFocusPolicy(Qt.NoFocus)
    button.resize(32, 32)
    button.show()
    assert button._tint_motion is None
    idle = button.grab().toImage()
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    motion = button._tint_motion
    motion.setCurrentTime(25)
    middle = button.grab().toImage()
    value = motion.progress
    assert 0 < value < 1 and middle != idle
    qapp.sendEvent(button, QEvent(QEvent.Leave))
    assert motion.startValue() == value and motion.duration() < Animations.HOVER_MS
    assert button.grab().toImage() == middle
    motion.setCurrentTime(motion.duration())
    assert button.grab().toImage() == idle
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    button.hide()
    assert not motion.state() and motion.progress == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.show()
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    assert not motion.state() and motion.progress == 1
    button.setEnabled(False)
    assert motion.progress == 0


def test_style_follows_token_changes_and_keeps_custom_button(qapp, qtbot, monkeypatch):
    edit = LineEdit()
    primary = PrimaryPushButton()
    tool = TransparentToolButton()
    for control in (edit, primary, tool):
        qtbot.addWidget(control)
    custom = "QToolButton {background: #ccbbee;}"
    tool.setStyleSheet(custom)
    tool.show()
    qapp.sendEvent(tool, QEvent(QEvent.Enter))
    tool._sync_style()
    assert tool.styleSheet() == custom and tool._tint_motion is None
    for bg, fg in (("#000000", "#FFFFFF"), ("#ffffff", "#000000")):
        monkeypatch.setattr(Colors, "INPUT_FOCUS_BORDER", bg)
        monkeypatch.setattr(Colors, "TEXT_ACCENT", bg)
        monkeypatch.setattr(Colors, "BUTTON_TEXT_ON_ACCENT", fg)
        edit._sync_style()
        primary._sync_style()
        assert f"selection-background-color: {bg}" in edit.styleSheet()
        assert f"background:{bg}; color:{fg}" in primary.styleSheet()


def test_tab_sweep_and_hide(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tab = CustomTabButton("abc", "工作台")
    qtbot.addWidget(tab)
    tab.show()
    tab.set_hover(True)
    tab._anim_hover.setCurrentTime(24)
    frame = tab._hover_t
    tab.set_hover(False)
    assert tab._hover_t == frame and tab._anim_hover.duration() < Animations.HOVER_MS
    tab.set_active(True)
    tab.hide()
    assert tab._active_t == 1 and tab._hover_t == 0
    assert not tab._anim_active.state() and not tab._anim_hover.state()
    tab.show()
    tab.set_hover(True)
    tab.set_hover(False)
    assert not tab._anim_hover.state() and tab._hover_t == 0


def test_hover_card_only_moves_accent(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    card = TabHoverCard()
    qtbot.addWidget(host)
    qtbot.addWidget(card)
    host.show()
    data = dict(title="校对工作区中的修改", state="streaming", project="项目甲", color="#0066ff", branch="dev")
    card.show_for(host, host, data)
    rect = card.geometry()
    first = card.grab().toImage()
    card._motion.setCurrentTime(33)
    middle = card.grab().toImage()
    card._motion.setCurrentTime(card._motion.duration())
    last = card.grab().toImage()
    assert first != middle and middle != last
    y = round(15 * first.devicePixelRatio())
    assert first.copy(0, y, first.width(), first.height() - y) == last.copy(0, y, first.width(), first.height() - y)
    assert card.geometry() == rect
    card.hide_card()
    assert not card._guard.isActive() and not card._motion.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card.show_for(host, host, data)
    assert not card._motion.state() and card.grab().toImage() == last
    card.hide_card()


def test_hover_title_balances_two_lines_with_emoji(qtbot):
    card = TabHoverCard()
    qtbot.addWidget(card)
    card._payload = {"title": "狐"}
    card._prepare()
    assert card._lines == ["狐"]
    count = card._content_width() // card._fm_title.horizontalAdvance("狐")
    title = "🐾" + "狐" * count
    card._payload = {"title": title}
    first, second = card._wrap_title()
    assert first + second == title
    assert min(len(first), len(second)) > count // 3
    assert max(map(card._fm_title.horizontalAdvance, [first, second])) <= card._content_width()


def test_usage_arc_and_cache_rows(qtbot, monkeypatch, qapp):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    ring.show()
    ring.set_usage(10, 100, 1000)
    assert ring._shown_percent == 10 and ring._arc_motion is None
    ring.set_usage(93, 930, 1000)
    assert "93%" in ring.accessibleDescription()
    motion = ring._arc_motion
    motion.setCurrentTime(30)
    mid = ring._shown_percent
    ring.set_usage(22, 220, 1000)
    assert 10 < mid < 93 and motion.startValue() == mid
    ring._show_tooltip()
    tip = ring._tooltip
    qtbot.addWidget(tip)
    rebuild = Mock()
    monkeypatch.setattr(tip, "_rebuild_legend", rebuild)
    ring.set_cache_stats(hit_rate=0.86)
    qapp.processEvents()
    assert tip._cache_row.isVisible() and tip._cache_val.text() == "86%"
    ring.set_cache_stats()
    qapp.processEvents()
    assert not tip._cache_row.isVisible()
    rebuild.assert_not_called()
    ring.hide()
    assert not motion.state() and ring._shown_percent == 22
    ring.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ring.set_usage(98, 980, 1000)
    assert not motion.state() and ring._shown_percent == 98


def test_dense_inline_search_keeps_nodes_and_styles(search_page):  # noqa: F811
    load, js = search_page
    load("<p>" + '<b style="color:blue">日志</b> ' * 600 + "日<i>志</i></p>")
    js("window.headNode=document.querySelector('b').firstChild")
    assert js(search_highlight_script("日志", 0)) is not None
    assert js("headNode===document.querySelector('b').firstChild")
    assert js("getComputedStyle(headNode.parentElement).backgroundColor") == "rgb(255, 173, 66)"
    assert js(search_highlight_script("日志", 1)) is not None
    assert js("getComputedStyle(headNode.parentElement).backgroundColor") == "rgb(255, 224, 138)"
    assert js(search_highlight_script("日志", 600)) is not None
    assert js("Array.from(document.querySelectorAll('[data-dfx-find-active]'), el=>el.textContent).join('')") == "日志"
    js("headNode.data='刷新'")
    js(search_highlight_script("", -1))
    assert js("headNode.data==='刷新' && headNode.parentElement.style.color==='blue'")
    assert js("document.querySelectorAll('mark,[data-dfx-find-active],[data-dfx-find-whole]').length") == 0


def test_chat_growth_releases_obsolete_scroll_hold(qapp, qtbot):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout

    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(300, 180)
    host = QWidget()
    layout = ChatMessageLayout(host, area)
    card = QWidget()
    card.setMinimumHeight(200)
    layout.addWidget(card)
    area.setWidget(host)
    host.setMinimumHeight(300)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    bar.setValue(50)
    assert host.height() == 300
    card.setMinimumHeight(380)
    qapp.processEvents()
    assert host.height() >= layout.minimumSize().height()
    assert card.geometry().bottom() < host.height()
    assert bar.value() == 50
