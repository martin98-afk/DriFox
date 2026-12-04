# -*- coding: utf-8 -*-
"""收缩保位回归：内容变矮不得把正在阅读的视口钳回底部。

用户报障（2026-11-30）：「消息列表底部往上滚几下，滚轮又置回底部，且没在对话」。
机制：卡片收缩（dock-blank 收高 / 占位回收）→ 容器变矮 → QScrollArea 的
maximum 落到 value 以下 → Qt 把 value 钳到新上界 = 视口被拽到最后一条消息。
`_hold_viewport_on_shrink` 把被收缩的高度垫到容器 minimumHeight 上保住 value，
`_release_viewport_hold` 在滚到底/发消息/切会话时收回。
"""

from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_win(area, away=True):
    from app.main_widget import OpenAIChatToolWindow

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._programmatic_scroll_depth = 0
    win._scroll_max_cache = None
    win._thumb_dragging = False
    win._user_intentionally_away_from_bottom = away
    win._jump_scroll_lock_until = 0.0
    win._jump_target_card = None
    win._pending_scroll_to_index = None
    win._ensure_ab_active = False
    win._ensure_ab_active_until = 0.0
    win._bottom_anchor_deadline = 0.0
    win._viewport_reading_anchor = None
    win._user_scroll_input_until = 0.0
    win.chat_scroll_area = area
    return win


def _build_area(qapp, content_h=2000, viewport_h=300):
    area = QScrollArea()
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    big = QWidget()
    big.setFixedHeight(content_h)
    layout.addWidget(big)
    area.setWidget(container)
    area.setWidgetResizable(True)
    area.resize(400, viewport_h)
    area.show()
    qapp.processEvents()
    return area, container, big


def test_hold_keeps_value_and_release_restores(qapp):
    area, container, big = _build_area(qapp)
    win = _make_win(area)
    bar = area.verticalScrollBar()
    bar.setValue(500)
    qapp.processEvents()
    assert bar.value() == 500

    # 内容收缩 800px：若无保位，maximum 会落到 value 以下 → 钳回底部
    # 助手层语义：距底充足时直接垫高，value 保持不动
    bar.setValue(800)
    qapp.processEvents()
    win._hold_viewport_on_shrink(400, 800)
    qapp.processEvents()
    assert container.minimumHeight() > 0
    assert bar.value() == 800

    win._release_viewport_hold()
    qapp.processEvents()
    assert container.minimumHeight() == 0
    area.close()


def test_range_shrink_holds_viewport(qapp):
    """rangeChanged 收缩路径：prev range 记录在案时自动垫高保位。"""
    area, container, big = _build_area(qapp)
    win = _make_win(area)
    bar = area.verticalScrollBar()
    bar.setValue(1500)
    qapp.processEvents()

    prev_max = bar.maximum()
    max_after = prev_max - 300  # 假设上界将收缩 300
    # 预置上一拍 range；value(1500) > max_after 才会触发钳位
    win._prev_scroll_range = (0, prev_max)
    win._on_scroll_range_changed(0, max_after)
    qapp.processEvents()
    assert container.minimumHeight() > 0
    assert bar.value() == 1500
    area.close()


def test_follow_mode_does_not_hold(qapp):
    """跟随时（贴底阅读）不垫高：直接落新底，避免底部留白。"""
    area, container, big = _build_area(qapp)
    win = _make_win(area, away=False)
    bar = area.verticalScrollBar()
    bar.setValue(bar.maximum())
    qapp.processEvents()
    win._hold_viewport_on_shrink(400, bar.value())
    qapp.processEvents()
    assert container.minimumHeight() == 0
    area.close()


def test_range_shrink_following_releases_existing_hold(qapp):
    """贴底态收缩：不新增垫高，并释放此前阅读态残留的垫高（避免底部死白）。"""
    area, container, big = _build_area(qapp)
    win = _make_win(area, away=True)
    bar = area.verticalScrollBar()
    bar.setValue(1500)
    qapp.processEvents()

    # 阅读态先垫高一次
    win._prev_scroll_range = (0, bar.maximum())
    win._on_scroll_range_changed(0, 1000)
    qapp.processEvents()
    assert container.minimumHeight() > 0

    # 用户已回到底部（follow 态）后再遇到收缩：旧垫高必须释放
    win._user_intentionally_away_from_bottom = False
    bar.setValue(1500)
    qapp.processEvents()
    win._prev_scroll_range = (0, bar.maximum())
    win._on_scroll_range_changed(0, 1000)
    qapp.processEvents()
    assert container.minimumHeight() == 0, "贴底态不得留下垫高死白"
    area.close()


def test_following_with_thumb_drag_does_not_release(qapp):
    """拖滑块期间不释放垫高（避免 grip 换算基准被二次 rangeChanged 打乱）。"""
    area, container, big = _build_area(qapp)
    win = _make_win(area, away=False)
    win._release_viewport_hold = MagicMock()
    win._thumb_dragging = True
    bar = area.verticalScrollBar()
    bar.setValue(1500)
    qapp.processEvents()
    win._prev_scroll_range = (0, bar.maximum())
    win._on_scroll_range_changed(0, 1000)
    qapp.processEvents()
    win._release_viewport_hold.assert_not_called()
    area.close()


@pytest.mark.parametrize("settled_height", [29988, 29800, 3000])
def test_history_height_settles_after_small_upward_wheel(qapp, qtbot, settled_height):
    from app.utils.scroll_tuning import install_fast_wheel, scroll_wheel_to, set_wheel_input_hook

    area, container, history = _build_area(qapp, content_h=30000)
    tail = QWidget(container)
    tail.setFixedHeight(1200)
    layout = container.layout()
    bar = area.verticalScrollBar()
    viewport = area.viewport()
    assert layout is not None and bar is not None and viewport is not None
    layout.addWidget(tail)
    tail.show()
    qtbot.waitUntil(lambda: tail.y() >= history.height() and bar.maximum() > 30000)
    win = _make_win(area, away=False)
    win._loading_session = False
    win._history_load_threshold = 48
    win._scroll_sync_timer = MagicMock()
    bar.setValue(bar.maximum())
    win._prev_scroll_range = (0, bar.maximum())
    bar.rangeChanged.connect(lambda lo, hi: win._on_scroll_range_changed(lo, hi))
    bar.valueChanged.connect(lambda value: win._on_scroll_changed(value))
    install_fast_wheel(area)
    set_wheel_input_hook(area, win._mark_chat_wheel_input, with_event=True)
    pos = viewport.rect().center()
    event = QWheelEvent(
        pos,
        viewport.mapToGlobal(pos),
        QPoint(0, 12),
        QPoint(),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )
    try:
        assert scroll_wheel_to(area, event)
        offset = tail.y() - bar.value()
        assert bar.maximum() - bar.value() == 12
        expected_max = bar.maximum() - (history.height() - settled_height)
        history.setFixedHeight(settled_height)
        qtbot.waitUntil(lambda: bar.maximum() == expected_max)
        assert tail.y() - bar.value() == offset
        assert bar.maximum() - bar.value() == 12
    finally:
        area.close()
