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
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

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


def test_range_shrink_preserves_visible_message_anchor(qapp, qtbot):
    """下方历史收缩挤掉锚点行程时，先保住行程再恢复同一消息位置。"""
    from PyQt5.QtWidgets import QVBoxLayout

    area = QScrollArea()
    area.setWidgetResizable(True)
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.setAlignment(Qt.AlignTop)

    prefix = QWidget(container)
    prefix.setFixedHeight(1600)
    anchor = QWidget(container)
    anchor.setFixedHeight(100)
    tail = QWidget(container)
    tail.setFixedHeight(1500)
    layout.addWidget(prefix)
    layout.addWidget(anchor)
    layout.addWidget(tail)
    area.setWidget(container)
    area.resize(400, 300)
    area.show()
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() > 2000)

    win = _make_win(area, away=True)
    win.chat_container = container
    win._history_wheel_up = True
    bar = area.verticalScrollBar()
    bar.setValue(anchor.y())
    qtbot.waitUntil(lambda: anchor.y() - bar.value() == 0)
    win._viewport_reading_anchor = (anchor, 0)
    win._prev_scroll_range = (bar.minimum(), bar.maximum())
    bar.rangeChanged.connect(lambda minimum, maximum: win._on_scroll_range_changed(minimum, maximum))

    tail.setFixedHeight(100)

    qtbot.waitUntil(lambda: container.minimumHeight() > 0)
    assert bar.value() == anchor.y()
    assert anchor.y() - bar.value() == 0
    assert container.minimumHeight() > 0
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
    from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel, scroll_wheel_to, set_wheel_input_hook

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


def _make_aligned_win(area, container, away=True):
    """带真实对齐判定的桩：rangeChanged 同序连接（对齐 → 收缩保位）。"""
    win = _make_win(area, away=away)
    win._welcome_layout_active = False
    win.chat_layout = container.layout()
    bar = area.verticalScrollBar()
    # 桩实例上信号连接必须经普通可调用对象转发（bound method 在
    # 未初始化 sip 实例上会被信号侧弱引用，触发前就被回收）
    win._align_cb = lambda mn, mx: win._align_chat_messages(mn, mx)
    win._yank_cb = lambda lo, hi: win._on_scroll_range_changed(lo, hi)
    bar.rangeChanged.connect(win._align_cb)
    bar.rangeChanged.connect(win._yank_cb)
    return win


def test_shrink_to_one_screen_repositions_last_card(qapp, qtbot):
    """滚动范围归零后，即使没有下一条消息触发布局，末卡也应贴底。"""
    area, container, card = _build_area(qapp)
    qtbot.addWidget(area)
    win = _make_aligned_win(area, container, away=False)
    bar = area.verticalScrollBar()
    win._align_chat_messages(bar.minimum(), bar.maximum())
    bar.setValue(bar.maximum())
    qapp.processEvents()
    assert bar.maximum() > 0

    card.setFixedHeight(100)
    qtbot.waitUntil(lambda: bar.maximum() == 0)
    qapp.processEvents()
    assert card.y() + card.height() == area.viewport().height()


def test_content_fits_viewport_releases_hold_and_aligns_bottom(qapp):
    """收缩后内容不足一屏：垫高必须释放，列表回到底部对齐。

    用户报障（2026-12-06）：流式中途中断后消息停在列表顶部、下方大片空白。
    机制：中断折叠让卡片收缩，`_hold_viewport_on_shrink` 把收缩量垫到容器
    minimumHeight 上保位；垫高让滚动条 range 恒为正，`_align_chat_messages`
    继续按「可滚动 → 顶对齐」处理，内容已不足一屏也不会再贴底。
    """
    area, container, big = _build_area(qapp)  # 2000px 内容 / 300px 视口
    win = _make_aligned_win(area, container)
    win._prev_scroll_range = (0, area.verticalScrollBar().maximum())
    bar = area.verticalScrollBar()
    bar.setValue(1500)
    qapp.processEvents()

    # 阅读态下收缩 400px：垫高保位
    win._on_scroll_range_changed(0, 1000)
    qapp.processEvents()
    assert container.minimumHeight() > 0, "阅读态收缩应先垫高保位"
    assert int(win.chat_layout.alignment()) & int(Qt.AlignTop)

    # 卡片继续收缩到不足一屏：高度回调触发对齐复核 → 释放垫高 + 贴底
    big.setFixedHeight(100)
    qapp.processEvents()
    assert container.minimumHeight() > 0, "range 未变时垫高仍在（rangeChanged 不会触发）"
    win._align_chat_messages(bar.minimum(), bar.maximum())
    qapp.processEvents()
    assert container.minimumHeight() == 0, "内容不足一屏时不得留下垫高死白"
    assert int(win.chat_layout.alignment()) & int(Qt.AlignBottom)

    # 后续再收到收缩事件也不得重新垫高（内容已不足一屏）
    win._hold_viewport_on_shrink(300, 500)
    qapp.processEvents()
    assert container.minimumHeight() == 0
    assert int(win.chat_layout.alignment()) & int(Qt.AlignBottom)
    area.close()


def test_content_still_overflows_keeps_hold_and_top_align(qapp):
    """真实内容仍超一屏时，垫高保位与顶对齐都要保留。"""
    area, container, big = _build_area(qapp)
    win = _make_aligned_win(area, container)
    bar = area.verticalScrollBar()
    bar.setValue(1500)
    qapp.processEvents()
    win._prev_scroll_range = (0, bar.maximum())
    win._on_scroll_range_changed(0, 1000)
    qapp.processEvents()
    hold_h = container.minimumHeight()
    assert hold_h > 0

    big.setFixedHeight(1200)  # 仍高于 300px 视口
    qapp.processEvents()
    assert container.minimumHeight() == hold_h
    assert int(win.chat_layout.alignment()) & int(Qt.AlignTop)
    area.close()


def test_multistep_shrink_does_not_accumulate_hold_growth(qapp):
    """回归：非跟底时同一阅读位置多次保位（多拍收缩回调），垫高目标不得逐拍自增。

    旧公式 `base = max(natural, container.minimumHeight()) + over_px` 把上一轮
    已垫入的最小高度当成基数再叠加本轮收缩量：后续高度回调每来一次，
    容器最小高度都被垫得更高，在消息列表底部制造一片死白。
    """
    area, container, big = _build_area(qapp, content_h=20000, viewport_h=400)
    win = _make_aligned_win(area, container)
    bar = area.verticalScrollBar()
    bar.setValue(18000)
    win._history_wheel_up = False
    win._user_intentionally_away_from_bottom = True
    qapp.processEvents()

    # 同一阅读点多次触发保位回调
    keep_value = 17800
    win._hold_viewport_on_shrink(200, keep_value)
    heights = [container.minimumHeight()]
    for step in range(1, 6):
        over = 200 - step * 15
        win._hold_viewport_on_shrink(over, keep_value)
        heights.append(container.minimumHeight())

    # 首轮已建立目标，后续同等/更小收缩不得在上面继续叠加垫高
    assert max(heights[1:]) <= heights[0] + 2, f"保位 minimumHeight 随收缩回调越垫越高: {heights}"
