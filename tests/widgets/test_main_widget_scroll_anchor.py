# -*- coding: utf-8 -*-
"""回归测试：向上滚动加载历史批次时，懒渲染完成不得把视口拉回底部

Bug 复现路径：
1. 会话初始加载（_loading_session=True）懒渲染批次进行中，或加载更多历史后
2. 用户向上滚动到顶 → _on_scroll_changed → _load_more_history_batches()
3. 新批次卡片进入 _pending_lazy_cards，_process_next_lazy_batch 继续处理
4. 修复前：置底分支（_loading_session 为 True 时 setValue(maximum)）与
   sticky 滚底分支（pending 清空后 _scroll_to_bottom(sticky_ms=900)）未考虑
   _user_intentionally_away_from_bottom，把视口强制拉回底部。

修复：两个置底路径都受 _user_intentionally_away_from_bottom 保护；
_on_scroll_changed 滚回底部附近时复位该标志。

测试策略：不实例化完整窗口（依赖过多），用 __new__ + MagicMock 构造
_process_next_lazy_batch 所需的最小属性，验证置底/滚底是否被触发。
"""

import sys
from typing import Callable
from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import QObject

# 注意：不得在此插入 "app" 到 sys.path——drifox-zero/drifox_zero（regular package）会
# 劫持顶层 `plugins.*` 命名空间解析，令 tests/plugins 下 import plugins.* 的
# 测试在混合收集时全部 ModuleNotFoundError。仓库根已由 pytest rootdir 提供。

from plugins.qt_frontend.main_widget import AT_BOTTOM_TOLERANCE, OpenAIChatToolWindow  # noqa: E402


def _make_window(**overrides):
    """构造 _process_next_lazy_batch 可运行的最小实例"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    # ⚠️ 必须显式给值：PyQt 对象未经 __init__ 时 getattr(self, "_is_destroyed", False)
    # 会抛 RuntimeError（super-class __init__ was never called），而带默认值的
    # getattr 兜不住这个异常。凡走 _is_destroyed 守卫的方法都要靠它。
    win._is_destroyed = False
    win._pending_lazy_cards = []
    win._batch_cards = []
    win._loading_session = False
    win._lazy_batch_timer_active = False
    win._is_widget_alive = lambda card: True
    win._rendered_card_count = 0
    win._max_rendered_cards = 100
    win._recycle_lru_batches = MagicMock()
    # 🛡️ _process_next_lazy_batch 排空分支调 _log_render_quota（近期新增打点），
    # 裸 __new__ 实例 getattr 未定义属性会抛 RuntimeError —— 必须预置
    win._last_quota_log_at = 0.0
    win._initial_scroll_to_bottom = False
    # [FIX-1] _ensure_height_batch 是「风暴主修 1a」新增调用：getattr 未定义属性
    # 对裸 __new__ 实例抛 RuntimeError（同 _is_destroyed 先例）。预置 MagicMock
    # 模拟「batch 已存在」→ 直接返回，begin() 幂等；不能用 None（chat_scroll_area
    # 是 MagicMock 非 None，会走创建分支把 MagicMock 传给 QTimer(parent) 崩）。
    win._height_batch = MagicMock()
    win._user_intentionally_away_from_bottom = False
    win._scroll_to_bottom = MagicMock()
    # _on_scroll_changed 依赖（滚动同步/定时器/历史加载）
    win._bottom_anchor_deadline = 0.0
    win._bottom_anchor_timer = MagicMock()
    win._virtual_scroll_timer = MagicMock()
    win._scroll_sync_timer = MagicMock()
    # T9：_is_view_at_bottom / _on_scroll_changed 依赖的程序滚动状态
    win._programmatic_scroll_depth = 0
    win._sync_scroll_maximum = MagicMock(return_value=1000)
    win._load_more_history_batches = MagicMock()
    win._history_load_threshold = 48
    scroll_bar = MagicMock()
    scroll_bar.maximum.return_value = 1000
    scroll_bar.value.return_value = 0  # 顶部
    area = MagicMock()
    area.verticalScrollBar.return_value = scroll_bar
    # _is_view_at_bottom 走「已落地底」（_landed_bottom_value）：container.height
    # 动态跟随 maximum、viewport 高度 0 → landed 恒等 maximum，与旧
    # maximum - value 判定严格等价；个别测试覆写 maximum 后自动跟随。
    landed_container = MagicMock()
    landed_container.height.side_effect = lambda: scroll_bar.maximum()
    area.widget.return_value = landed_container
    landed_viewport = MagicMock()
    landed_viewport.height.return_value = 0
    area.viewport.return_value = landed_viewport
    win.chat_scroll_area = area
    for key, value in overrides.items():
        setattr(win, key, value)
    return win


def _make_card(lazy_rendered: bool = False):
    card = MagicMock()
    card._lazy_rendered = lazy_rendered
    return card


@pytest.fixture(autouse=True)
def _reset_global_pages():
    """隔离模块级 _global_rendered_pages 计数器（所有权在 memory_governor）"""
    from plugins.qt_frontend.utils import memory_governor

    old = memory_governor._global_rendered_pages
    memory_governor._global_rendered_pages = 0
    yield
    memory_governor._global_rendered_pages = old


# ─── 置底分支（_loading_session 期间批次渲染完成） ───────────────


def test_lazy_batch_no_scroll_bottom_when_user_away():
    """用户已滚离底部（上滚加载历史）→ 懒渲染批次不得置底"""
    win = _make_window(
        _loading_session=True,
        _initial_scroll_to_bottom=False,
        _user_intentionally_away_from_bottom=True,
    )
    win._pending_lazy_cards = [_make_card()]
    win._process_next_lazy_batch()

    scroll_bar = win.chat_scroll_area.verticalScrollBar()
    scroll_bar.setValue.assert_not_called()
    # 队列未清空 → 继续调度下一批，不触发 sticky 滚底
    win._scroll_to_bottom.assert_not_called()


def test_lazy_batch_scroll_bottom_when_initial_loading():
    """初始加载且用户未滚动 → 首次懒渲染批次强制置底（原有行为保留）"""
    win = _make_window(
        _loading_session=True,
        _initial_scroll_to_bottom=False,
        _user_intentionally_away_from_bottom=False,
    )
    win._pending_lazy_cards = [_make_card()]
    win._process_next_lazy_batch()

    scroll_bar = win.chat_scroll_area.verticalScrollBar()
    scroll_bar.setValue.assert_called_once_with(1000)
    assert win._initial_scroll_to_bottom is True


def test_lazy_batch_scroll_bottom_when_near_bottom():
    """加载中用户在底部附近且未主动滚离 → 跟随置底（原有行为保留）"""
    win = _make_window(
        _loading_session=True,
        _initial_scroll_to_bottom=True,
        _user_intentionally_away_from_bottom=False,
    )
    win.chat_scroll_area.verticalScrollBar().value.return_value = 990  # max-10
    win._pending_lazy_cards = [_make_card()]
    win._process_next_lazy_batch()

    scroll_bar = win.chat_scroll_area.verticalScrollBar()
    scroll_bar.setValue.assert_called_once_with(1000)


def test_deferred_lazy_card_stays_queued_until_it_can_render(monkeypatch):
    """不可见卡片的 ensure_rendered 延期后，队列不能把它永久丢掉。"""
    win = _make_window(_loading_session=True)
    card = _make_card(lazy_rendered=False)
    card._render_deferred = True
    card.ensure_rendered.side_effect = lambda: setattr(card, "_render_deferred", True)
    win._pending_lazy_cards = [card]
    win._is_lazy_render_page_active = lambda: False

    scheduled = []
    monkeypatch.setattr(
        "plugins.qt_frontend.main_widget.QTimer.singleShot",
        staticmethod(lambda delay, callback: scheduled.append((delay, callback))),
    )

    win._process_next_lazy_batch()

    assert win._pending_lazy_cards == [card]
    assert not win._lazy_batch_timer_active
    assert scheduled == []


def test_deferred_lazy_card_resumes_when_window_becomes_active(monkeypatch):
    """窗口恢复可见时，仍在队列中的延期卡片会重新启动 drain。"""
    win = _make_window(_session_initialized=True)
    card = _make_card(lazy_rendered=False)
    win._pending_lazy_cards = [card]
    win._lazy_batch_timer_active = False
    win._is_destroyed = False
    win._is_lazy_render_page_active = lambda: True
    win.isVisible = lambda: True
    win._is_tab_active = lambda: True
    scheduled = []
    monkeypatch.setattr(
        "plugins.qt_frontend.main_widget.QTimer.singleShot",
        staticmethod(lambda delay, callback: scheduled.append((delay, callback))),
    )

    OpenAIChatToolWindow._resume_pending_lazy_cards(win)

    assert win._lazy_batch_timer_active is True
    assert scheduled
    assert scheduled[-1][1] == win._process_next_lazy_batch


# ─── sticky 滚底分支（pending 清空后） ──────────────────────────


def test_no_sticky_scroll_bottom_when_user_away():
    """用户已滚离底部 → pending 清空后不得触发 sticky 滚底"""
    win = _make_window(
        _loading_session=True,
        _initial_scroll_to_bottom=True,
        _user_intentionally_away_from_bottom=True,
    )
    win._pending_lazy_cards = [_make_card()]
    win._process_next_lazy_batch()

    scroll_bar = win.chat_scroll_area.verticalScrollBar()
    scroll_bar.setValue.assert_not_called()
    win._scroll_to_bottom.assert_not_called()


def test_sticky_scroll_bottom_when_user_at_bottom():
    """用户未滚离底部 → pending 清空后 sticky 滚底（原有行为保留）"""
    win = _make_window(
        _loading_session=True,
        _initial_scroll_to_bottom=True,
        _user_intentionally_away_from_bottom=False,
    )
    win._pending_lazy_cards = [_make_card()]
    win._process_next_lazy_batch()

    win._scroll_to_bottom.assert_called_once_with(sticky_ms=900)


# ─── 入口：_on_scroll_changed 的 away 标志状态机 ─────────────────


def test_away_flag_set_when_scroll_up_then_cleared_at_bottom():
    """滚离底部 30px 以上置 away；滚回底部附近复位"""
    win = _make_window()
    scroll_bar = win.chat_scroll_area.verticalScrollBar()

    # 用户滚到顶部（历史加载区）
    scroll_bar.value.return_value = 10
    scroll_bar.maximum.return_value = 1000
    win._mark_user_scroll_input()
    win._on_scroll_changed(10)
    assert win._user_intentionally_away_from_bottom is True

    # 用户滚回底部附近 → 复位
    scroll_bar.value.return_value = 990
    win._on_scroll_changed(990)
    assert win._user_intentionally_away_from_bottom is False


def test_history_lookahead_counts_input_distance_only_for_same_direction():
    from time import monotonic

    body = MagicMock()
    body._retained_handoff = True
    body._servo_scroll_watch._frame_cost = 0.02
    win = _make_window(
        chat_container=body,
        _history_motion=(monotonic(), 16000),
        _history_travel=(420, 460, 450, 470),
    )
    assert win._history_lookahead(600, -1) == 2400
    assert win._history_lookahead(600, 1) == 1200
    win._history_motion = (monotonic() - 0.5, 16000)
    assert win._history_lookahead(600, -1) == 1200


@pytest.mark.parametrize("cancel", ["none", "reverse", "session", "hidden"])
def test_history_drain_rechecks_gesture_and_container(qtbot, cancel):
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.history_prefetch import continue_input

    chat = QWidget()
    qtbot.addWidget(chat)
    chat.chat_container = QWidget(chat)
    chat.chat_container._retained_handoff = True
    chat._history_drag_full = True
    chat._is_virtual_recycling = False
    chat._history_motion = object()
    chat._pending_lazy_cards = [object()]
    chat._has_recent_user_scroll_input = lambda: True
    chat._is_jump_in_flight = lambda: False
    chat._is_lazy_render_page_active = lambda: True
    chat._restore_placeholders_in_viewport = MagicMock()
    continue_input(chat, -1, chat._history_motion)
    qtbot.waitUntil(lambda: "_after_history_drain" in chat.__dict__)
    chat._pending_lazy_cards.clear()
    if cancel == "session":
        chat.chat_container = QWidget(chat)
    elif cancel == "reverse":
        chat._history_motion = object()
    elif cancel == "hidden":
        chat._is_lazy_render_page_active = lambda: False
    chat.__dict__.pop("_after_history_drain")()
    if cancel == "none":
        chat._restore_placeholders_in_viewport.assert_called_once_with(ahead=-1)
    else:
        chat._restore_placeholders_in_viewport.assert_not_called()


def test_mixed_scroll_pins_settled_visible_reply_instead_of_estimate():
    """新上沿仍在估高，保留已经显示的正文位置。"""
    body = MagicMock()
    body._frame_budget = True
    body._servo_scroll_watch = MagicMock(_mixed_rows=385)
    pending, visible = MagicMock(), MagicMock()
    for item, y in ((pending, 300), (visible, 595)):
        item.parentWidget.return_value = body
        item.y.return_value = y
        item.height.return_value = 295
        item.role = "assistant"
        item._streaming = False
        item.viewer._frame_budget = True
        item.viewer._image.isNull.return_value = False
        item.viewer.visibleRegion().isEmpty.return_value = False
    pending.is_layout_height_settled.return_value = False
    visible.is_layout_height_settled.return_value = True
    win = _make_window(
        chat_container=body,
        _history_motion=(1, 15000),
        _scroll_anchor_candidates=[pending, visible],
        _viewport_reading_anchor=(pending, -100),
    )
    win.chat_scroll_area.verticalScrollBar().value.return_value = 400
    win.chat_scroll_area.viewport().height.return_value = 600
    win._capture_scroll_reading_anchor()
    assert win._viewport_reading_anchor == (visible, 195)
    pending.removeEventFilter.assert_called_once_with(win)
    visible.installEventFilter.assert_called_once_with(win)


def test_height_batch_keeps_reading_card_after_reserved_rows_are_released():
    """归还画布预留行后，上沿估高卡增高仍须按同一张阅读卡补偿。"""
    body = MagicMock()
    body._frame_budget = True
    body._servo_scroll_watch = MagicMock(_mixed_rows=False)
    visible = MagicMock()
    visible.parentWidget.return_value = body
    win = _make_window(
        chat_container=body,
        _history_motion=(1, 4500),
        _viewport_reading_anchor=(visible, 214),
    )
    assert win._mixed_height_anchor() is visible
    win._history_motion = (2, -4500)
    assert win._mixed_height_anchor() is None


def test_user_scroll_refreshes_reading_anchor():
    """实际滚动值落地后记录当前可见消息，供后续异步布局变化保位。"""
    capture = MagicMock()
    win = _make_window(_capture_scroll_reading_anchor=capture)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.value.return_value = 400

    win._mark_user_scroll_input()
    win._on_scroll_changed(400)

    capture.assert_called_once_with(prefer_bottom=False)


# ─── 统一守卫：AT_BOTTOM_TOLERANCE / _should_follow_bottom ───────
# 背景：同一语义曾散落 5 套阈值（20/30/50/80），且 4 处滚底入口绕过 away 守卫，
# 导致「流式输出时无法自由阅读」。以下用例锁定收敛后的单点裁决语义。


def test_is_view_at_bottom_uses_single_tolerance():
    """贴底判定只认 AT_BOTTOM_TOLERANCE，边界值不得有两套解释"""
    win = _make_window()
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1000

    bar.value.return_value = 1000 - AT_BOTTOM_TOLERANCE  # 恰好在阈值内
    assert win._is_view_at_bottom() is True
    bar.value.return_value = 1000 - AT_BOTTOM_TOLERANCE - 1  # 越过阈值 1px
    assert win._is_view_at_bottom() is False


def test_is_view_at_bottom_true_when_content_shorter_than_viewport():
    """内容不足一屏（maximum==0，无处可滚）必须判为贴底"""
    win = _make_window()
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 0
    bar.value.return_value = 0
    assert win._is_view_at_bottom() is True


def test_should_follow_bottom_falls_back_to_actual_position():
    """away 标志与实际位置冲突时以实际位置为准，避免标志卡死后永不跟随"""
    win = _make_window(_user_intentionally_away_from_bottom=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1000

    bar.value.return_value = 1000
    assert win._should_follow_bottom() is True
    bar.value.return_value = 0
    assert win._should_follow_bottom() is False


def test_reset_bottom_follow_clears_away():
    """用户点击发送 → 恢复跟随（否则「发了消息没反应」）"""
    win = _make_window(_user_intentionally_away_from_bottom=True)
    win._reset_bottom_follow()
    assert win._user_intentionally_away_from_bottom is False


def test_away_cleared_when_content_shorter_than_viewport():
    """回归：旧实现 `elif maximum > 0` 在 maximum==0 时不复位 → away 永久卡 True"""
    win = _make_window(_user_intentionally_away_from_bottom=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 0
    bar.value.return_value = 0
    win._on_scroll_changed(0)
    assert win._user_intentionally_away_from_bottom is False


def test_ensure_at_bottom_skipped_when_user_away():
    """回归：流式结束兜底重试链曾靠「2s 宽限期」显式忽略 away，强行拽回视口"""
    win = _make_window(_user_intentionally_away_from_bottom=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1000
    bar.value.return_value = 0
    win._ensure_at_bottom(retries=0)
    bar.setValue.assert_not_called()


# ─── 批次卸载等高占位 ───────────────────────────────────────────
# 背景：B4 回收把卡片移出布局后容器高度瞬间塌陷，随后卡片高度再异步上报，
# 与 _ensure_at_bottom 的 8×300ms 重试链重叠 → 长对话滚动期抖动。
# 占位让总高度在回收瞬间保持不变。


def _make_placeholder_window():
    """造一个带真实 chat_layout / chat_container 的最小实例"""
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    win = _make_window()
    container = QWidget()
    layout = QVBoxLayout(container)
    win.chat_container = container
    win.chat_layout = layout
    win._batch_placeholders = {}
    return win, container, layout


def test_install_batch_placeholder_keeps_height(qapp):
    """占位等高且落在原位；摘掉卡片后布局里仍留着它 → 高度不塌陷"""
    from PyQt5.QtWidgets import QWidget

    win, container, layout = _make_placeholder_window()
    card = QWidget(container)
    card.setFixedHeight(120)
    layout.addWidget(card)
    idx = layout.indexOf(card)

    assert win._install_batch_placeholder(3, 120, idx) is True
    ph = win._batch_placeholders[3]
    assert ph.minimumHeight() == 120  # 等高
    assert layout.indexOf(ph) == idx  # 原位

    layout.removeWidget(card)
    card.setParent(None)
    assert layout.count() == 1  # 占位还在 → 容器总高度没塌


def test_take_batch_placeholder_returns_index_and_removes(qapp):
    """取回占位要还回原索引与高度 —— 否则重建的卡片会被追加到末尾（顺序错乱）
    且从最小高度起步（容器塌陷，T42）"""
    from PyQt5.QtWidgets import QWidget

    win, container, layout = _make_placeholder_window()
    card = QWidget(container)
    layout.addWidget(card)
    idx = layout.indexOf(card)

    win._install_batch_placeholder(7, 80, idx)
    assert win._take_batch_placeholder(7) == (idx, 80)
    assert win._take_batch_placeholder(7) is None  # 幂等：取过就没了


def test_install_batch_placeholder_rejects_bad_args(qapp):
    """高度 0 / 索引非法时不安装，调用方必须回退到旧的滚动值补偿"""
    win, _container, _layout = _make_placeholder_window()
    assert win._install_batch_placeholder(0, 0, 0) is False
    assert win._install_batch_placeholder(0, 100, -1) is False
    assert win._batch_placeholders == {}


def test_clear_batch_placeholders(qapp):
    """清空会话 / 重建布局时必须能一次性摘干净，防止索引错位"""
    from PyQt5.QtWidgets import QWidget

    win, container, layout = _make_placeholder_window()
    card = QWidget(container)
    layout.addWidget(card)
    win._install_batch_placeholder(1, 60, layout.indexOf(card))
    win._install_batch_placeholder(2, 60, layout.indexOf(card))
    assert len(win._batch_placeholders) == 2
    win._clear_batch_placeholders(remove_from_layout=True)
    assert win._batch_placeholders == {}
    assert layout.count() == 1  # 只剩原来那张 card，占位已摘掉


# ─── 主题切换刷新 ───────────────────────────────────────────────


def test_theme_changed_event_refreshes_button(qapp):
    """回归：按钮必须靠 EV_THEME_CHANGED 刷新，光注册 refresh_target 收不到

    🐛 主程序主题切换走 `main_widget._execute_batched_theme_refresh`，它只做
    Colors.refresh() + theme_manager.on_theme_changed() + per-window
    `_apply_runtime_ui_settings()`，**从不调用 theme_manager.dispatch_refresh()**
    → 注册进 `_refresh_targets` 的 widget 一个都收不到 refresh_theme()。
    （main_widget.py 的批量刷新注释里也点明了这一点。）
    """
    from plugins.foundation.infra.ui_event_bus import EV_THEME_CHANGED, UIEventBus
    from plugins.qt_frontend.utils.design_tokens import Colors
    from plugins.qt_frontend.utils.theme_manager import theme_manager
    from plugins.qt_frontend.widgets.scroll_to_bottom_button import ScrollToBottomButton

    _win, container, _layout = _make_placeholder_window()
    btn = ScrollToBottomButton(container, anchor=None, on_click=None)
    before = btn.styleSheet()

    # 订阅必须真实存在（模块级只订阅一次）
    assert UIEventBus.get_instance().subscriptions().get(EV_THEME_CHANGED, 0) >= 1

    saved = (Colors.CARD_BG, Colors.BORDER, Colors.HOVER_BG)
    try:
        Colors.CARD_BG = "rgba(250, 250, 250, {alpha})"
        Colors.BORDER = "#dddddd"
        Colors.HOVER_BG = "rgba(0, 0, 0, 0.12)"
        # 模拟主程序主题切换：Colors 刷新 + on_theme_changed（内部 publish 事件）
        theme_manager.on_theme_changed()
        assert btn.styleSheet() != before
        assert "#dddddd" in btn.styleSheet()
    finally:
        Colors.CARD_BG, Colors.BORDER, Colors.HOVER_BG = saved
        theme_manager.on_theme_changed()


def test_apply_style_skips_when_signature_unchanged(qapp):
    """签名未变时不重复渲染 SVG（按钮每次浮出都会调 _apply_style）"""
    from plugins.qt_frontend.widgets.scroll_to_bottom_button import ScrollToBottomButton

    _win, container, _layout = _make_placeholder_window()
    btn = ScrollToBottomButton(container, anchor=None, on_click=None)
    sig = btn._style_sig
    btn._apply_style()
    assert btn._style_sig == sig  # 没变 → 没重刷
    btn._apply_style(force=True)
    assert btn._style_sig == sig  # 强制重刷后签名依然一致


# ─── 卡片高度锚定补偿（v2）─────────────────────────────────────────
# 背景：锚定补偿初版用 `card_top < value` 作为「增量发生在视口上方」的代理
# 判据。工具折叠框展开后卡片常高于视口 → 该条件恒成立；而流式正文是在卡片
# **底部**增长的 → 每个流式高度回调（~80ms 一次）都 += delta，视口被持续
# 下拽，内容从用户眼下漂走 —— 即「滚轮位置反复被重置到奇怪位置」。
#
# ⚠️ v2 按「卡片是否在流式」一刀切关补偿，结果把跟底通道也堵死了 → 流式
# 中途「置顶」（补偿是流式期间唯一的跟底手段，见源码注释）。
#
# v3 判据（补偿成立只需其一）：
#   A. 整张卡片在视口上方（card_bottom <= value）→ 增量必然在视口之上 → 补偿；
#   B. 视口处于跟随态（_should_follow_bottom）→ 补偿 == 保持贴底。
# 用户已上滚阅读且卡片跨视口顶部 → 不补偿。


class _AnchorHarness(QObject):
    """承载 `_on_message_card_height_changed` 的真实 QObject 载体

    该处理器依赖 `self.sender()` 取信号发送者，必须是已完成 C++ 初始化的
    QObject；直接复写类属性即可把它挂到轻量载体上，避免实例化整个主窗口。
    """

    _on_message_card_height_changed = OpenAIChatToolWindow._on_message_card_height_changed
    _should_follow_bottom = OpenAIChatToolWindow._should_follow_bottom
    _is_view_at_bottom = OpenAIChatToolWindow._is_view_at_bottom
    _programmatic_scroll = OpenAIChatToolWindow._programmatic_scroll
    _landed_bottom_value = OpenAIChatToolWindow._landed_bottom_value
    # 跟随态贴底（invokeMethod 排队版，2026-10-15 折叠栏抖动修复引入）
    _schedule_bottom_snap = OpenAIChatToolWindow._schedule_bottom_snap
    _snap_bottom_queued = OpenAIChatToolWindow._snap_bottom_queued
    # [FIX-1] 跳转置底压制锁：_snap_bottom_queued 执行前复查新增调用，
    # 桩必须同步（方法自身 try/except AttributeError 兜底，类属性置 0 = 默认未锁）
    _is_jump_scroll_locked = OpenAIChatToolWindow._is_jump_scroll_locked
    _jump_scroll_lock_until = 0.0
    # _make_anchor_window 运行时注入的实例属性（类型声明供 pyright 收窄）
    _programmatic_scroll_depth: int
    _sync_scroll_maximum: Callable[[], int]
    _bottom_snap_queued: bool


def _make_anchor_window(card_top, card_height, value, maximum=5000, streaming=False, away=False):
    """构造带真实容器/卡片 + 可控滚动条的窗口，用于验证锚定补偿判据

    ⚠️ 不能用 `_make_window()`（`OpenAIChatToolWindow.__new__`）—— 未经
    `QObject.__init__` 的实例调 `self.sender()` 拿不到信号发送者，处理器会在
    `isinstance(sender, MessageCard)` 处直接 return，测不到补偿逻辑。
    故用一个真实 QObject 载体承载该处理器（它只依赖 self.sender/聊天滚动区）。

    Args:
        card_top: 卡片顶部在容器中的 y（用等高占位撑出）
        card_height: 卡片高度（决定 card_bottom = card_top + card_height）
        value: 滚动条当前值（视口顶部在内容坐标系的位置）
        maximum: 滚动条最大值
        streaming: 卡片是否处于流式输出中
        away: 用户是否已主动滚离底部（_user_intentionally_away_from_bottom）
    """
    from PyQt5.QtCore import QObject, QRect
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.message_card import MessageCard

    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    if card_top:
        filler = QWidget(container)
        filler.setFixedHeight(card_top)
        layout.addWidget(filler)

    card = MessageCard(role="assistant", parent=container)
    card.setFixedHeight(card_height)
    layout.addWidget(card)
    # 末尾 stretch：否则 QVBoxLayout 会把唯一子项垂直居中，card_top 不可控
    layout.addStretch(1)
    # 显式布排：未 show 的顶层 widget 不会自动激活布局，card_top 会恒为 0
    # 底高 ≥5200：贴底动作改贴「已落地底」（_landed_bottom_value = container
    # 高 - viewport 高），container 需足够高使 landed ≥ maximum，跟随态断言
    # 的贴底值才能继续等于 maximum（bar 桩值 5000）。
    total_h = max(5200, card_top + card_height + 500)
    container.resize(400, total_h)
    layout.setGeometry(QRect(0, 0, 400, total_h))

    card._streaming = streaming
    card._content_just_loaded = False

    bar = MagicMock()
    bar.value.return_value = value
    bar.maximum.return_value = maximum
    area = MagicMock()
    area.widget.return_value = container
    area.verticalScrollBar.return_value = bar
    # _landed_bottom_value 需要 viewport 高度换算「已落地底」
    viewport = MagicMock()
    viewport.height.return_value = 200
    area.viewport.return_value = viewport

    win = _AnchorHarness()
    win.chat_scroll_area = area
    win._is_streaming = streaming
    win._user_intentionally_away_from_bottom = away
    # T9：_is_view_at_bottom / 补偿分支依赖的程序滚动状态
    win._programmatic_scroll_depth = 0
    win._sync_scroll_maximum = MagicMock(return_value=maximum)
    win._bottom_snap_queued = False

    card.heightChanged.connect(win._on_message_card_height_changed)
    return win, card, bar


@pytest.mark.parametrize("frame_budget", [False, True])
def test_prefetched_history_cannot_schedule_a_late_bottom_scroll(qapp, frame_budget):
    win, card, _ = _make_anchor_window(card_top=0, card_height=200, value=5000)
    win._seeding_history = frame_budget
    win._is_loading_history_batches = False
    win._scroll_to_bottom = MagicMock()
    win._scroll_diag = MagicMock()
    win._is_view_at_bottom = lambda: True
    card._content_just_loaded = True
    card.heightChanged.emit(200)
    win._scroll_to_bottom.assert_not_called()
    assert not card._content_just_loaded

    # 同一窗口随后收到真正的新消息，仍可正常跟随。
    del win._seeding_history
    card._content_just_loaded = True
    card.heightChanged.emit(200)
    win._scroll_to_bottom.assert_called_once()


def test_settled_height_resumes_quota_without_rebuilding_neighbors(qapp):
    win, card, _ = _make_anchor_window(card_top=0, card_height=1200, value=300, away=True)
    win._quota_waiting_for_height = True
    win._schedule_quota_recheck = MagicMock()
    win._virtual_scroll_timer = MagicMock()
    win._virtual_scroll_timer.isActive.return_value = False
    card.heightChanged.emit(1200)
    card.heightChanged.emit(1200)
    win._schedule_quota_recheck.assert_called_once_with(16)
    win._virtual_scroll_timer.start.assert_not_called()


def test_streaming_card_not_compensated_when_user_scrolled_away(qapp):
    """回归核心：用户上滚阅读 + 卡片跨视口顶部（折叠框展开的典型形态）→ 不补偿

    折叠框展开后卡片 1200px 高于视口，card_top(0) < value(300) 恒成立；
    但正文在卡片**底部**增长（增量在视口之下），补偿会把视口每 ~80ms
    下拽 Δ → 内容持续从用户眼下漂走。
    """
    win, card, bar = _make_anchor_window(card_top=0, card_height=1200, value=300, streaming=True, away=True)
    card._last_height_delta = 20
    card.heightChanged.emit(1220)

    bar.setValue.assert_not_called()  # 视口不得被下拽


def test_streaming_card_keeps_bottom_follow_when_user_at_bottom(qapp):
    """回归 v2 引入的「流式中途置顶」：跟随态必须继续补偿（补偿 == 跟底）

    ⚠️ 补偿是流式期间唯一的跟底通道 —— 下方滚底逻辑被 `_content_just_loaded`
    挡着，而流式 chunk / 工具·思考更新故意不置该标记。v2 按「卡片是否在流式」
    一刀切关补偿，视口就停在原地、内容在下方越长越多 → 用户看到「置顶」。
    """
    win, card, bar = _make_anchor_window(card_top=0, card_height=1200, value=300, streaming=True, away=False)
    card._last_height_delta = 20
    card.heightChanged.emit(1220)
    # [2026-10-15] 跟随态贴底改为 invokeMethod 排队（等布局落地），需派发队列
    qapp.processEvents()

    # [T32] 跟随态不再走「value + delta」累加，而是直接取当前上界贴底：
    # 累加与 Qt 布局传播后的真实上界存在系统性偏差（实测恒定欠 12px），
    # 且追踪收尾拍会清零 delta 吞掉最后一拍增量 → 视口长期离底十几 px 浮动。
    bar.setValue.assert_called_once_with(5000)  # == maximum（贴底）


def test_short_streaming_card_keeps_bottom_follow(qapp):
    """卡片矮于视口（card_top >= value）且跟随态 → 仍要补偿，否则丢失跟底

    流式刚开始、卡片还没长过视口时正是这个形态：card_top(1000) > value(300)，
    若因「顶部已在视口内」而跳过补偿，视口会随内容增长被落在后面。
    """
    win, card, bar = _make_anchor_window(card_top=1000, card_height=200, value=300, streaming=True, away=False)
    card._last_height_delta = 30
    card.heightChanged.emit(230)
    qapp.processEvents()  # 跟随态贴底已排队（2026-10-15）

    # [T32] 跟随态贴底（见上一用例注释）：卡片矮于视口时同样只认上界
    bar.setValue.assert_called_once_with(5000)


def test_card_entirely_above_viewport_compensated_even_when_user_away(qapp):
    """整张卡片都在视口上方 → 增量必然在视口之上 → 补偿（与跟随态无关）"""
    win, card, bar = _make_anchor_window(card_top=0, card_height=200, value=500, streaming=True, away=True)
    card._last_height_delta = 40
    card.heightChanged.emit(240)

    bar.setValue.assert_called_once_with(540)  # 500 + 40


def test_card_below_viewport_top_not_compensated_when_user_away(qapp):
    """用户已上滚阅读 + 卡片整体位于视口下方 → 增量不可能影响视口 → 不补偿"""
    win, card, bar = _make_anchor_window(card_top=1000, card_height=200, value=300, streaming=False, away=True)
    card._last_height_delta = 100
    card.heightChanged.emit(300)

    bar.setValue.assert_not_called()


# ─── sticky anchor 到期后的兜底接力 ───────────────────────────────────
# 背景：会话加载排空走 _scroll_to_bottom(sticky_ms=900)，anchor 定时器每
# 100ms setValue(max) 维持贴底；到期分支直接清零 return，不接力任何兜底。
# WebEngine 卡片高度异步上报晚于 900ms 窗口（大会话/慢机器常态）→ 内容撑高
# 后视口永久停在消息列表中部，即「加载历史会话偶尔不置底」的根因。
# 非 sticky 路径（_do_scroll_to_bottom 的 else 分支）有 _ensure_at_bottom
# (retries=8) 兜底窗口 —— sticky 路径恰恰缺失。修复：到期接力同款兜底。


class _FakeClock:
    """可控单调时钟，patch 进 plugins.qt_frontend.main_widget.time"""

    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class _FakeScrollBar:
    """带真实 value/max 状态的滚动条替身（MagicMock 的 setValue 无侧效）"""

    def __init__(self, maximum=1000, value=0):
        self._max = maximum
        self._val = value

    def maximum(self):
        return self._max

    def value(self):
        return self._val

    def setValue(self, v):
        self._val = max(0, min(v, self._max))


def _make_sticky_window(away=False):
    """构造 _scroll_to_bottom / _maintain_bottom_anchor 可运行的最小实例"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._pending_scroll_to_bottom = False
    win._bottom_anchor_deadline = 0.0
    win._bottom_anchor_timer = MagicMock()
    win._scroll_bottom_timer = MagicMock()
    win._user_intentionally_away_from_bottom = away
    # T9：置底链路会调真实 _sync_scroll_maximum / _programmatic_scroll（访问
    # _scroll_max_cache / _programmatic_scroll_depth），裸 __new__ 实例属性访问
    # 抛 RuntimeError → 预置/替身隔离
    win._programmatic_scroll_depth = 0
    win._sync_scroll_maximum = MagicMock(return_value=1000)
    bar = _FakeScrollBar(maximum=1000, value=1000)  # 贴底起点
    area = MagicMock()
    area.verticalScrollBar.return_value = bar
    # _landed_bottom_value 换算「已落地底」= min(maximum, 2000-200=1800)：
    # 用例里 bar._max 最高抬到 1400，landed 恒取 maximum，断言值不变
    landed_container = MagicMock()
    landed_container.height.return_value = 2000
    landed_viewport = MagicMock()
    landed_viewport.height.return_value = 200
    area.widget.return_value = landed_container
    area.viewport.return_value = landed_viewport
    win.chat_scroll_area = area
    return win


def _drive_sticky_lifecycle(win, clock):
    """驱动 sticky(900ms) 完整生命周期：置底 → anchor 100ms tick → 到期清零"""
    win._scroll_to_bottom(sticky_ms=900)
    clock.advance(0.05)
    win._do_scroll_to_bottom()  # 50ms 后置底并启动 anchor
    for _ in range(8):
        clock.advance(0.1)
        win._maintain_bottom_anchor()  # 100~800ms tick，维持贴底
    clock.advance(0.1)
    win._maintain_bottom_anchor()  # ~900ms 到期 → 清零 return
    assert win._bottom_anchor_deadline == 0.0


@pytest.mark.parametrize("sticky_ms", [0, 900])
def test_bottom_follows_landed_height_before_retry(qapp, monkeypatch, sticky_ms):
    """150ms 兜底回调尚未执行时，首屏屏外回复增长也不能顶走可见消息。"""
    import plugins.qt_frontend.main_widget as mw

    clock = _FakeClock()
    win = _make_sticky_window()
    win._ensure_ab_active = False
    win._ensure_ab_active_until = 0.0
    bar = win.chat_scroll_area.verticalScrollBar()
    container = win.chat_scroll_area.widget()
    container.height.return_value = 1200
    monkeypatch.setattr(mw, "time", clock)
    monkeypatch.setattr(mw.QTimer, "singleShot", staticmethod(lambda ms, cb: None))
    if sticky_ms:
        _drive_sticky_lifecycle(win, clock)
    else:
        win._scroll_to_bottom()
        win._do_scroll_to_bottom()
    clock.advance(0.016)
    bar._max = 1064
    win._on_scroll_range_changed(0, 1064)
    assert bar.value() == 1000  # 仅预抬上限，消息还没变高。
    container.height.return_value = 1264
    win._follow_landed_bottom()
    assert bar.value() == 1064

    win._user_intentionally_away_from_bottom = True
    bar._val = 700
    container.height.return_value = 1328
    bar._max = 1128
    win._on_scroll_range_changed(0, 1128)
    assert bar.value() == 700


def test_sticky_anchor_expiry_relays_bottom_guard(qapp):
    """sticky 900ms 到期后晚到的高度上报必须仍被追平（加载不置底根因）

    修复前：到期分支清零 return，链路终止 —— 之后的高度上报把视口顶离底部
    后无人再管，永久停在中间。修复后：到期接力 _ensure_at_bottom 兜底窗口。
    """
    import types
    from unittest import mock

    import plugins.qt_frontend.main_widget as mw

    clock = _FakeClock()
    singles = []
    win = _make_sticky_window()
    bar = win.chat_scroll_area.verticalScrollBar()
    with (
        mock.patch.object(mw, "time", types.SimpleNamespace(monotonic=clock.monotonic)),
        mock.patch.object(mw.QTimer, "singleShot", staticmethod(lambda ms, cb: singles.append((ms, cb)))),
    ):
        _drive_sticky_lifecycle(win, clock)
        # 晚到高度上报：内容撑高 400px，视口距底 400（远超 AT_BOTTOM_TOLERANCE）
        bar._max = 1400
        clock.advance(0.15)  # 接力 singleShot(150) 到期
        for _ms, cb in list(singles):
            cb()
    assert bar.value() == 1400  # 修复前停 1000（红），修复后追平（绿）


def test_old_bottom_recheck_cannot_move_a_new_session(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.conversation import scroll_follow_mixin as follow

    win = _make_sticky_window()
    calls = []
    monkeypatch.setattr(follow.QTimer, "singleShot", lambda delay, cb: calls.append(cb))
    follow._schedule_bottom_recheck(win, 150, retries=8)
    win._reset_bottom_follow()
    bar = win.chat_scroll_area.verticalScrollBar()
    bar._max = 1400
    calls.pop()()
    assert bar.value() == 1000
    follow._schedule_bottom_recheck(win, 150, retries=2)
    follow._schedule_bottom_recheck(win, 150, retries=8)
    calls[0]()
    assert bar.value() == 1000
    calls[1]()
    assert bar.value() == 1400


def test_sticky_anchor_expiry_relay_respects_away(qapp):
    """到期接力不得覆盖用户阅读位置：away=True 时守卫拦截，不强制置底"""
    import types
    from unittest import mock

    import plugins.qt_frontend.main_widget as mw

    clock = _FakeClock()
    singles = []
    win = _make_sticky_window(away=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar._val = 400  # 用户停在消息列表中部阅读
    win._bottom_anchor_deadline = clock.t + 0.9
    with (
        mock.patch.object(mw, "time", types.SimpleNamespace(monotonic=clock.monotonic)),
        mock.patch.object(mw.QTimer, "singleShot", staticmethod(lambda ms, cb: singles.append((ms, cb)))),
    ):
        clock.advance(1.0)
        win._maintain_bottom_anchor()  # 到期 → 清零 + 接力
        assert win._bottom_anchor_deadline == 0.0
        bar._max = 1400  # 内容撑高
        clock.advance(0.15)
        for _ms, cb in list(singles):
            cb()
    assert bar.value() == 400  # away 守卫拦截，阅读位置不被打扰


# ─── 加载期 away 污染（加载不置底的真正主因）──────────────────────────
# 背景：首屏 12 批渲染必超单窗配额 12 张 → B4 回收触发补偿
# setValue(value-removed_total)。此刻加载中 maximum 因卡片高度异步上报
# 持续增长，value 停在最后程序置底处（差值 >24px），valueChanged →
# _on_scroll_changed 把「不在底部」误归因为用户滚离 → away=True。
# 之后批次置底、最后卡救场、排空 sticky 全被守卫拦下且无复位事件
# → 视口永久停在消息列表中间。短会话（<12 卡）不触发回收 → 「偶尔」。


def test_loading_scroll_change_does_not_pollute_away():
    """加载期程序性 value 移动（B4 补偿触发 valueChanged）不得置 away"""
    win = _make_window(_loading_session=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1400
    bar.value.return_value = 1000  # 差值 400 > 24（加载中 max 涨、value 未跟）

    win._on_scroll_changed(1000)

    assert win._user_intentionally_away_from_bottom is False


def test_loading_scroll_change_still_resets_away():
    """加载期贴底时仍复位 away（保留原语义）"""
    win = _make_window(_loading_session=True, _user_intentionally_away_from_bottom=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1000
    bar.value.return_value = 1000  # 贴底

    win._on_scroll_changed(1000)

    assert win._user_intentionally_away_from_bottom is False


def test_non_loading_scroll_still_marks_away():
    """非加载期行为不变：不贴底的 valueChanged 仍置 away（用户滚离阅读）"""
    win = _make_window(_loading_session=False)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1400
    bar.value.return_value = 400

    win._mark_user_scroll_input()
    win._on_scroll_changed(400)

    assert win._user_intentionally_away_from_bottom is True


def test_away_pollution_blocks_sticky_end_to_end():
    """端到端复现：加载期 away 被污染 → 排空 sticky 不启动 → 停在中间

    模拟真实信号序列：首批置底后 max 因高度上报涨到 1400，B4 回收补偿
    触发 valueChanged(1000)，随后懒渲染排空。修复前 away=True 拦下
    sticky，修复后 sticky 启动把视口追平到底。
    """
    win = _make_window(_loading_session=True)
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.maximum.return_value = 1400
    bar.value.return_value = 1000

    # B4 回收补偿 setValue(1000-removed) 触发 valueChanged → _on_scroll_changed
    win._on_scroll_changed(1000)
    # 懒渲染排空分支的 sticky 条件：initial_scroll 已 True + not away
    win._initial_scroll_to_bottom = True
    win._loading_session = False
    if not win._user_intentionally_away_from_bottom:
        win._scroll_to_bottom(sticky_ms=900)

    win._scroll_to_bottom.assert_called_once()  # 修复前不调用（红）


def test_height_delta_is_one_shot(qapp):
    """增量是一次性令牌：同一 delta 不得被后续 heightChanged 重复补偿

    heightChanged 可能由多条路径发射（含"重发已应用高度"的动画结束回调），
    若 delta 不清零，同一增量会被反复累加 → 视口持续漂移。
    """
    win, card, bar = _make_anchor_window(card_top=0, card_height=200, value=500, streaming=False, away=True)
    card._last_height_delta = 40
    card.heightChanged.emit(240)
    bar.setValue.assert_called_once_with(540)

    bar.setValue.reset_mock()
    card.heightChanged.emit(240)  # 无新增量 → 不得再补
    bar.setValue.assert_not_called()


def test_negative_delta_clamped_at_zero(qapp):
    """卡片收拢（负增量）时补偿不得让 value 变负

    跟随态 + 卡片大幅收拢（如坞态归位、内容重渲染变短）时最容易撞到负值。
    """
    win, card, bar = _make_anchor_window(card_top=0, card_height=1200, value=30, streaming=False, away=False)
    card._last_height_delta = -80
    card.heightChanged.emit(1120)
    qapp.processEvents()  # 跟随态贴底已排队（2026-10-15）

    # [T32] 跟随态贴底：负增量不再参与 value 算术（不可能为负）。
    # 非跟随态的锚定分支仍走 max(0, value + delta)，由下方用例覆盖。
    bar.setValue.assert_called_once_with(5000)


# ─── T5-5: _build_node_to_batch_mapping 等价性（指纹缓存 + 单 pass） ───────────
def _map_window(batches):
    """最小实例：_build_node_to_batch_mapping 仅依赖 _message_batch 与缓存属性"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._message_batch = batches
    win._node_batch_map_cache = None
    return win


def _u():
    return [{"role": "user", "content": "hi"}]


def _a():
    return [{"role": "assistant", "content": "ok"}]


def _t():
    return [{"role": "tool", "content": "result"}]


def test_mapping_interleave_user_assistant_tool():
    """形态1：user/assistant/tool 交错 → 每个 user 都有配对"""
    win = _map_window([_u(), _a(), _t(), _u(), _a()])
    assert win._build_node_to_batch_mapping() == [0, 3]


def test_mapping_trailing_user():
    """形态2：trailing user（无配对）→ trailing check 补节点"""
    win = _map_window([_u(), _a(), _u()])
    assert win._build_node_to_batch_mapping() == [0, 2]


def test_mapping_consecutive_users_only_last_paired():
    """形态3：连续 user → 只有配对 assistant 的最后一个生成节点"""
    win = _map_window([_u(), _u(), _a()])
    assert win._build_node_to_batch_mapping() == [1]


def test_mapping_empty_batches_skipped():
    """形态4：空 batch 跳过，不影响配对判定"""
    win = _map_window([_u(), [], _a()])
    assert win._build_node_to_batch_mapping() == [0]


def test_mapping_cache_hit_and_invalidate():
    """指纹命中返回缓存；批次变化后自动失效重建"""
    win = _map_window([_u(), _a()])
    first = win._build_node_to_batch_mapping()
    assert win._node_batch_map_cache is not None
    assert win._build_node_to_batch_mapping() is first  # 缓存命中（同一对象）
    win._message_batch.append(_u())  # 追加 trailing user → 指纹变化
    second = win._build_node_to_batch_mapping()
    assert second == [0, 2]
    assert second is not first


def test_mapping_equivalence_with_reference_fuzz():
    """fuzz 对照：固定 seed 伪随机批次序列，新算法与参考实现逐例同输出

    参考实现 = 旧 O(B²) 扫描（规格的直译，保留在测试内作为行为锚）。
    覆盖 spec 四形态之外的分支配对：空 batch / role=None / 未知 role 的
    非空 batch（旧语义：不参与配对也不终止扫描）。
    """
    import random

    def _reference_mapping(batches):
        mapping = []
        last_user_batch_idx = -1
        for idx, batch in enumerate(batches):
            if not batch or batch[0].get("role") != "user":
                continue
            last_user_batch_idx = idx
            has_paired = False
            for next_idx in range(idx + 1, len(batches)):
                next_batch = batches[next_idx]
                if not next_batch:
                    continue
                next_role = next_batch[0].get("role")
                if next_role in ("assistant", "tool"):
                    has_paired = True
                    break
                if next_role == "user":
                    break
            if has_paired:
                mapping.append(idx)
        if last_user_batch_idx >= 0 and (not mapping or mapping[-1] != last_user_batch_idx):
            mapping.append(last_user_batch_idx)
        return mapping

    rng = random.Random(0xB2C0)
    for case in range(300):
        n = rng.randint(0, 25)
        batches = []
        for _ in range(n):
            kind = rng.random()
            if kind < 0.12:
                batches.append([])  # 空 batch
            elif kind < 0.18:
                batches.append([{"content": "no-role"}])  # role 缺失
            elif kind < 0.22:
                batches.append([{"role": "system", "content": "x"}])  # 其他 role
            else:
                batches.append(rng.choice([_u(), _a(), _t()]))
        win = _map_window(batches)
        assert win._build_node_to_batch_mapping() == _reference_mapping(batches), (
            f"fuzz case {case} 不等价: batches={batches!r}"
        )


# ─── HeightCommitBatch flush 的程序滚动豁免（T9 away-set 死锁修复） ─────────
# 背景：flush 末尾的置底（follow 分支）与锚定修正（anchor 分支）都是程序滚动，
# 必须发生在 _programmatic_scroll 豁免上下文内。此前裸 setValue 参与 away 判定
# → resize 恢复期把用户误判为「主动滚离」→ 滚底守卫卡死。


class _RecordingCtx:
    """记录 enter/exit 与其间 setValue 时序的豁免上下文替身"""

    def __init__(self):
        self.events: list = []

    def __call__(self):
        return self

    def __enter__(self):
        self.events.append("enter")
        return self

    def __exit__(self, *exc):
        self.events.append("exit")
        return False


def _make_batch_harness(qapp, follow_bottom: bool, ctx=None):
    """构造 flush 可运行的最小 HeightCommitBatch（真 QScrollArea + Mock 滚动条）

    ctx：_RecordingCtx 实例（同时充当豁免上下文工厂与 setValue 事件记录器）；
    None 表示不注入豁免上下文（向后兼容路径）。
    """
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.height_commit_batch import HeightCommitBatch

    scroll_area = QScrollArea()
    scroll_area.setWidgetResizable(True)
    container = QWidget()
    QVBoxLayout(container)
    scroll_area.setWidget(container)
    scroll_area.resize(400, 200)
    scroll_area.show()
    qapp.processEvents()

    bar = MagicMock()
    bar.maximum.return_value = 1000
    bar.value.return_value = 0
    if ctx is not None:
        bar.setValue.side_effect = lambda *_: ctx.events.append("setValue")
    scroll_area.verticalScrollBar = lambda: bar  # 实例属性遮蔽，供 flush 断言

    batch = HeightCommitBatch(
        scroll_area,
        container,
        lambda: follow_bottom,
        programmatic_scroll_fn=ctx,
    )
    return batch, bar, container


def test_flush_follow_setvalue_inside_programmatic_ctx(qapp):
    """follow 分支：置底 setValue 必须发生在程序滚动豁免上下文内"""
    ctx = _RecordingCtx()
    batch, bar, _container = _make_batch_harness(qapp, follow_bottom=True, ctx=ctx)
    card = MagicMock()
    card.viewer = MagicMock()
    batch.begin()
    batch.submit(card, 120)
    batch.flush()

    bar.setValue.assert_called_once_with(1000)
    assert ctx.events == ["enter", "setValue", "exit"]


def test_flush_anchor_setvalue_inside_programmatic_ctx(qapp):
    """anchor 分支：锚定修正 setValue 同样必须发生在豁免上下文内"""
    from PyQt5.QtWidgets import QWidget

    ctx = _RecordingCtx()
    batch, bar, container = _make_batch_harness(qapp, follow_bottom=False, ctx=ctx)
    card = QWidget(container)
    card.setFixedHeight(50)
    layout = container.layout()
    assert layout is not None  # _make_batch_harness 已装 QVBoxLayout
    layout.addWidget(card)
    qapp.processEvents()

    batch.begin()
    batch.submit(card, 120)
    batch.flush()

    bar.setValue.assert_called_once()  # 锚定修正恰好一次
    assert ctx.events == ["enter", "setValue", "exit"]


def test_flush_without_programmatic_ctx_still_works(qapp):
    """向后兼容：未注入豁免上下文（旧调用方/测试桩）时 flush 走 nullcontext 不炸"""
    batch, bar, _container = _make_batch_harness(qapp, follow_bottom=True)
    card = MagicMock()
    card.viewer = MagicMock()
    batch.begin()
    batch.submit(card, 120)
    batch.flush()

    bar.setValue.assert_called_once_with(1000)


def test_scroll_button_fade_is_continuous_and_ends_hidden(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QScrollArea, QWidget
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.scroll_to_bottom_button import ScrollToBottomButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    scroll = QScrollArea(host)
    button = ScrollToBottomButton(host, anchor=scroll)
    host.show()
    scroll.verticalScrollBar().setRange(0, 100)
    button.set_visible_pref(False)
    assert button.graphicsEffect() is None
    button.set_visible_pref(True)
    anim = button._fade_anim
    anim.setCurrentTime(anim.duration() // 2)
    opacity = button.graphicsEffect().opacity()
    assert 0 < opacity < 1
    button.set_visible_pref(False)
    assert button.graphicsEffect().opacity() == opacity
    anim.setCurrentTime(anim.duration() // 2)
    elapsed = anim.currentTime()
    button.set_visible_pref(False)
    assert anim.currentTime() == elapsed
    button.set_visible_pref(True)
    anim.setCurrentTime(anim.duration())
    assert button.graphicsEffect().opacity() == 1
    scroll.verticalScrollBar().setRange(0, 0)
    button.set_visible_pref(True)
    anim.setCurrentTime(anim.duration())
    assert button.isHidden()

def test_continuous_scroll_keeps_pending_viewport_update(qtbot):
    from PyQt5.QtCore import QTimer

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(60)
    win = _make_window(_scroll_sync_timer=timer)
    updates = []
    timer.timeout.connect(lambda: updates.append(True))
    # 确保在松手之前也能看到更新；真定时器测滚动信号对排期的影响。
    wheel = QTimer()
    wheel.setInterval(10)
    wheel.timeout.connect(lambda: win._on_scroll_changed(150))
    wheel.start()
    try:
        qtbot.waitUntil(lambda: len(updates) >= 2, timeout=1000)
    finally:
        wheel.stop()
        timer.stop()


def test_user_scroll_during_lazy_load_keeps_reading_position():
    win = _make_window(_loading_session=True, _pending_lazy_cards=[_make_card()])
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.value.return_value = 600
    win._mark_user_scroll_input()
    win._on_scroll_changed(600)
    win._process_next_lazy_batch()
    bar.setValue.assert_not_called()
    win._scroll_to_bottom.assert_not_called()
    assert win._user_intentionally_away_from_bottom


def test_history_restore_after_initial_load_does_not_restart_sticky_scroll():
    win = _make_window(_initial_scroll_to_bottom=True, _pending_lazy_cards=[_make_card()])
    win._process_next_lazy_batch()
    win._scroll_to_bottom.assert_not_called()


def test_wheel_requests_visible_cards_while_scrolling(qtbot):
    from PyQt5.QtCore import QPoint, QTimer, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication, QScrollArea

    from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel, set_wheel_input_hook

    win, container, layout = _make_placeholder_window()
    area = QScrollArea()
    qtbot.addWidget(area)
    win.chat_scroll_area = area
    area.setWidgetResizable(True)
    win._message_batch = [[{"role": "assistant", "content": f"回复 {idx}"}] for idx in range(64)]
    for idx in range(len(win._message_batch)):
        assert win._install_batch_placeholder(idx, 100, layout.count())
    area.setWidget(container)
    area.resize(400, 320)
    area.show()
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() > 6000)
    bar = area.verticalScrollBar()
    bar.setValue(bar.maximum())
    install_fast_wheel(area)
    set_wheel_input_hook(area, win._mark_user_scroll_input)
    timer = QTimer(area)
    timer.setSingleShot(True)
    win._scroll_sync_timer = timer
    landings = []
    timer.timeout.connect(lambda: landings.append(win._viewport_reading_position()))
    bar.valueChanged.connect(lambda value: win._on_scroll_changed(value))
    viewport = area.viewport()
    pos = viewport.rect().center()
    for _ in range(12):
        wheel = QWheelEvent(
            pos, viewport.mapToGlobal(pos), QPoint(0, 48), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False
        )
        QApplication.sendEvent(viewport, wheel)
        qtbot.wait(15)
    assert bar.value() == bar.maximum() - 12 * 48
    # _scroll_sync_timer 滚动中同步拍已从 32ms 收敛到 100ms（singleShot）：
    # 12×15ms=180ms 的滚轮突发内只够 1 拍，不再要求 >=2。真正的正确性由
    # 下方「停手后末拍收敛到最终视口位置」保证（跟手由 Qt 原生滚动条负责）。
    assert len(landings) >= 1
    expected = win._viewport_reading_position()
    qtbot.waitUntil(lambda: landings[-1] == expected)


def test_small_wheel_up_survives_delayed_layout_at_bottom(qtbot):
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication, QScrollArea, QWidget

    from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel, set_wheel_input_hook

    win = _make_window(_loading_session=True)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    content = QWidget()
    content.setFixedHeight(2400)
    area.setWidget(content)
    area.show()
    bar = area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 1000)
    bar.setValue(bar.maximum())
    install_fast_wheel(area)
    set_wheel_input_hook(area, win._mark_chat_wheel_input, with_event=True)
    bar.valueChanged.connect(lambda value: win._on_scroll_changed(value))
    viewport = area.viewport()

    def wheel(dy):
        pos = viewport.rect().center()
        event = QWheelEvent(
            pos, viewport.mapToGlobal(pos), QPoint(0, dy), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False
        )
        QApplication.sendEvent(viewport, event)

    for _ in range(4):
        wheel(3)
        value = bar.value()
        assert not win._should_follow_bottom()
        win._pending_lazy_cards = [_make_card()]
        win._process_next_lazy_batch()
        assert bar.value() == value
    # Qt 自发钳到新上界，随后布局再次增长。上滚意图应一直有效。
    bar.setMaximum(bar.value() - 2)
    assert not win._should_follow_bottom()
    content.setFixedHeight(2500)
    qtbot.waitUntil(lambda: bar.value() < bar.maximum())
    assert not win._should_follow_bottom()
    wheel(-1000)
    assert win._should_follow_bottom()


@pytest.mark.parametrize("shift", [130, -110])
def test_wheel_keeps_remaining_distance_when_earlier_reply_reflows(qtbot, monkeypatch, shift):
    """滚轮走到一半时，上方回复的高度回报只能移动坐标原点，不能吞掉余下半格。"""
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.utils.motion import Animations
    from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    win, container, layout = _make_placeholder_window()
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(400, 320)
    above, card = QWidget(container), QWidget(container)
    above.setFixedHeight(600)
    card.setFixedHeight(2200)
    layout.addWidget(above)
    layout.addWidget(card)
    area.setWidget(container)
    area.show()
    install_fast_wheel(area, native_scrollbar=False, smooth_ms=160)
    wheel = area._drifox_fast_wheel_filter
    wheel._elapsed = MagicMock()
    bar = area.verticalScrollBar()
    assert bar is not None
    bar.setValue(card.y() + 300)
    wheel._elapsed.elapsed.return_value = 0
    wheel._scroll_by(bar, -120)
    wheel._elapsed.elapsed.return_value = 80
    wheel._tick()
    assert bar.value() == card.y() + 240
    win._viewport_reading_anchor = (card, -240)
    above.setFixedHeight(600 + shift)
    layout.activate()
    win._restore_reading_offset()
    assert bar.value() == card.y() + 240
    wheel._elapsed.elapsed.return_value = 160
    wheel._tick()
    assert bar.value() == card.y() + 180
    assert not wheel._timer.isActive()


@pytest.mark.parametrize("operation", ["_reset_bottom_follow", "_lock_scroll_after_jump"])
def test_explicit_navigation_cancels_wheel_at_same_position(qtbot, monkeypatch, operation):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.utils.motion import Animations
    from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    area = QScrollArea()
    qtbot.addWidget(area)
    win = _make_window(chat_scroll_area=area, _scroll_bottom_timer=MagicMock(), _release_viewport_hold=MagicMock())
    install_fast_wheel(area, native_scrollbar=False, smooth_ms=160)
    bar = area.verticalScrollBar()
    assert bar is not None
    bar.setRange(0, 2000)
    bar.setValue(800)
    wheel = area._drifox_fast_wheel_filter
    wheel._scroll_by(bar, -120)
    assert wheel._timer.isActive()
    getattr(win, operation)()
    assert not wheel._timer.isActive() and wheel._anim_bar is None
    assert bar.value() == 800


def test_reading_offset_stays_in_reply_after_estimated_height_shrinks(qtbot):
    from PyQt5.QtWidgets import QScrollArea, QWidget

    win, container, layout = _make_placeholder_window()
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(400, 320)
    for height in (500, 3400, 4000):
        widget = QWidget(container)
        widget.setFixedHeight(height)
        layout.addWidget(widget)
    card = layout.itemAt(1).widget()
    area.setWidget(container)
    area.show()
    bar = area.verticalScrollBar()
    bar.setValue(card.y() + 2800)
    win._viewport_reading_anchor = (card, card.y() - bar.value())
    card.setFixedHeight(140)
    layout.activate()
    win._restore_reading_offset()
    assert bar.value() == card.y()


def test_scroll_button_hover_keeps_solid_surface_and_reverses(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QApplication, QWidget
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.scroll_to_bottom_button import ScrollToBottomButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    button = ScrollToBottomButton(host)
    host.show()
    button.show()
    QApplication.sendEvent(button, QEvent(QEvent.Enter))
    motion = button._hover
    image = button.grab().toImage()
    assert image.pixelColor(image.width() // 2, image.height() // 6).alpha() == 255
    motion.setCurrentTime(motion.duration() // 2)
    mid = motion.progress
    assert 0 < mid < 1
    QApplication.sendEvent(button, QEvent(QEvent.Leave))
    assert motion.progress == mid
    button.hide()
    assert motion.progress == 0
    assert motion.state() == motion.Stopped


def test_wheel_brings_forward_pending_layout_but_preserves_earlier_deadline(qtbot):
    from PyQt5.QtCore import QTimer

    timer = QTimer()
    timer.setSingleShot(True)
    win = _make_window(_scroll_sync_timer=timer, _batch_placeholders={2: object()})
    win._capture_scroll_reading_anchor = MagicMock()
    win._on_scroll_changed(400)
    assert timer.isActive() and timer.interval() == 100
    win._mark_user_scroll_input()
    win._on_scroll_changed(350)
    assert timer.interval() == 16
    timer.start(0)
    win._on_scroll_changed(310)
    assert timer.interval() == 0
    win._thumb_dragging = True
    win._on_scroll_changed(280)
    assert timer.interval() == 90
    timer.stop()


def test_scroll_button_ignores_transient_gap_but_responds_to_user(qtbot):
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.widgets.scroll_to_bottom_button import ScrollToBottomButton

    host = QWidget()
    qtbot.addWidget(host)
    scroll = QScrollArea(host)
    button = ScrollToBottomButton(host, anchor=scroll)
    host.show()
    bar = scroll.verticalScrollBar()
    bar.setRange(0, 100)
    bar.setValue(100)
    button.watch_scrollbar(lambda: button.set_visible_pref(bar.maximum() - bar.value() > 40))

    # 流式排版撑高，视口在下一步贴底，中间不应闪现按钮或创建动画。
    for end in range(200, 2000, 100):
        bar.setMaximum(end)
        assert button.isHidden()
        bar.setValue(end)
    assert button.graphicsEffect() is None and not button._settle.isActive()
    # 手动上滚、回底立即反馈，只有内容变高且没有跟随时才等待一次确认。
    bar.setValue(100)
    assert button._fade_target == 1
    bar.setValue(bar.maximum())
    assert button._fade_target == 0
    bar.setMaximum(2400)
    qtbot.waitUntil(lambda: button._fade_target == 1)
    assert not button._settle.isActive()


def test_scroll_button_uses_the_same_visible_bottom_as_follow():
    button = MagicMock()
    win = _make_window(_scroll_to_bottom_button=button)
    area = win.chat_scroll_area
    area.widget().height.side_effect = None
    area.widget().height.return_value = 1200
    area.viewport().height.return_value = 400
    bar = area.verticalScrollBar()
    bar.setRange(0, 1000)
    bar.value.return_value = 800
    win._update_scroll_to_bottom_button()
    button.set_visible_pref.assert_called_once_with(False)
    area.widget().height.return_value = 1400
    win._update_scroll_to_bottom_button()
    button.set_visible_pref.assert_called_with(True)


def test_stalled_frame_still_prepares_sustained_wheel_steps():
    from time import monotonic

    body = MagicMock()
    body._retained_handoff = True
    body._servo_scroll_watch._frame_cost = 0.18
    body._servo_scroll_watch._checked_mix = True
    body._servo_scroll_watch._mixed_rows = 385
    win = _make_window(
        chat_container=body,
        _history_motion=(monotonic(), 2000),
        _history_travel=(96, 96, 96, 96),
    )
    # 主线程繁忙，连续四次方向不变的大步长仍足以在数拍内穿过一屏。
    assert win._history_lookahead(600, -1) >= 1800
    assert win._history_lookahead(600, 1) == 1200
    body._servo_scroll_watch._mixed_rows = 0
    assert win._history_lookahead(600, -1) == 1200
    body._servo_scroll_watch._mixed_rows = 385
    win._history_travel = (96,)
    assert win._history_lookahead(600, -1) == 1200
    win._history_travel = (96, 96, 12, 12)
    assert win._history_lookahead(600, -1) == 1200
