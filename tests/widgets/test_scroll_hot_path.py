# -*- coding: utf-8 -*-
"""T23 滚动热路径优化回归测试。

三处改动（对齐 T21 方案 b>c>a）：

1. **b（TTL 放宽 + 高度失效）**：`SCROLL_MAX_CACHE_TTL` 0.03 → 0.12，覆盖
   sticky 锚定期的 100ms 拍（`_maintain_bottom_anchor` 每拍调
   `_sync_scroll_maximum`）；同时高度真变化（`_on_message_card_height_changed`
   读到非零 delta）时置 `_scroll_max_cache = None` 主动失效，避免读到陈旧上界。

2. **c（增量可视集）**：`_sync_visible_cards_on_scroll` 只对**本拍新进入**
   视口的卡片跑 `sync_width`（1.4ms/张）。常驻视口内的卡片在上一拍已同步，
   重复同步是纯浪费；集合每拍整体替换，离开视口后再滚入会重新同步。


测试策略：不实例化完整窗口；TTL/失效用 `__new__` + MagicMock 行为测；
可视集与 epoch 用真实组件或源码静态断言（布局链依赖过多，行为测成本高）。
"""

import time
from pathlib import Path
from unittest.mock import MagicMock

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.main_widget import SCROLL_MAX_CACHE_TTL, OpenAIChatToolWindow

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "plugins" / "qt_frontend" / "main_widget.py"


# ─── 改动 b：TTL 窗口内 sizeHint 不触发 + 高度变化失效重算 ─────────────


def _make_scroll_window(maximum=1000):
    """构造 `_sync_scroll_maximum` 可运行的最小实例（真实 QWidget 容器）"""
    from PyQt5.QtWidgets import QScrollArea

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._programmatic_scroll_depth = 0
    win._scroll_max_cache = None
    win._batch_placeholders = {}  # [MEM] 占位死区段（_sync_visible_cards_on_scroll 尾部）在 __new__ 桩上会抛 RuntimeError
    scroll_area = QScrollArea()
    container = QWidget()
    container.resize(400, 5000)  # sizeHint 的底气：真实高度
    scroll_area.setWidget(container)
    scroll_area.resize(400, 200)
    win.chat_scroll_area = scroll_area
    return win


def test_ttl_covers_anchor_tick_interval():
    """TTL 必须 ≥ 0.1s（覆盖 sticky 锚定期的 100ms 拍间隔）"""
    assert SCROLL_MAX_CACHE_TTL >= 0.1, "TTL 需覆盖 _maintain_bottom_anchor 的 100ms 拍，否则锚定期仍每拍重算 sizeHint"


def test_sizehint_reused_within_ttl_window(qapp):
    """TTL 窗口内第二次调用命中缓存：不再重算 sizeHint（用替身计数验证）"""
    win = _make_scroll_window()
    calls = []
    container = win.chat_scroll_area.widget()
    assert container is not None  # _make_scroll_window 已 setWidget
    real_size_hint = container.sizeHint

    # 用替身包裹 sizeHint 计数（缓存命中时不应被调用第二次）
    def counting_size_hint():
        calls.append(1)
        return real_size_hint()

    container.sizeHint = counting_size_hint

    win._sync_scroll_maximum()
    first = len(calls)
    win._sync_scroll_maximum()  # 窗口内：应命中缓存
    assert len(calls) == first, "TTL 窗口内第二次调用不得重算 sizeHint（这是锚定期每拍开销的主项）"


def test_deleted_card_height_notification_cannot_move_the_new_view(qapp):
    from PyQt5 import sip

    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard(role="assistant")
    card._content_just_loaded = True
    card._last_height_delta = 90
    card.is_user_reading_inside = MagicMock(return_value=False)
    host = MagicMock(_is_loading_history_batches=False, _batch_cards=[])
    host.sender.return_value = card
    host._is_view_at_bottom.return_value = True
    sip.delete(card)

    OpenAIChatToolWindow._on_message_card_height_changed(host, 135)
    card.is_user_reading_inside.assert_not_called()
    host._scroll_to_bottom.assert_not_called()


def test_height_change_invalidates_max_cache(qapp):
    """高度真变化（非零 delta）→ 缓存置 None，下一次调用重算"""
    from PyQt5.QtWidgets import QVBoxLayout

    from plugins.qt_frontend.widgets.message_card import MessageCard

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._programmatic_scroll_depth = 0
    win._scroll_max_cache = (time.monotonic(), 8888)  # 伪造“刚缓存过”
    win._should_follow_bottom = MagicMock(return_value=False)
    win._user_intentionally_away_from_bottom = True

    from PyQt5.QtWidgets import QScrollArea

    scroll_area = QScrollArea()
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    card = MessageCard(role="assistant", parent=container)
    layout.addWidget(card)
    scroll_area.setWidget(container)
    scroll_area.resize(400, 200)
    win.chat_scroll_area = scroll_area

    card._last_height_delta = 42  # 非零 → 真变化
    # 直接走处理器主体（sender() 在无信号发射时为 None，故改用桩替代）
    win.sender = lambda: card  # type: ignore[method-assign]
    win._sync_scroll_maximum = MagicMock(return_value=1000)
    old_max = scroll_area.verticalScrollBar().maximum()

    win._on_message_card_height_changed(100)

    # [T29] 契约更新：增长方向改走 O(1) 增量（不再置 None + 全量 sizeHint），
    # 判断标准从「缓存被清空」变为「缓存上界已含本次 delta」——这是
    # 「不读到陈旧上界」的本质保证，且不引入 O(卡片数) 的布局重算。
    assert win._scroll_max_cache is not None, "增长方向应把缓存抬到新上界，而非清空"
    assert win._scroll_max_cache[1] >= old_max + 42, "缓存上界必须含本次 delta，否则会读到陈旧上界"
    # 增量路径不得再触发全量 sizeHint（这正是本次优化要消除的 O(N) 开销）
    win._sync_scroll_maximum.assert_not_called()


# ─── 改动 c：可视集增量 ──────────────────────────────────────────────


def test_visible_set_skips_already_visible_cards(qapp):
    """同一张卡连续两拍：第二拍不再调 sync_width（增量跳过）"""
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout

    from plugins.qt_frontend.widgets.message_card import MessageCard

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._last_visible_card_ids = set()
    win._restore_queue = []
    win._log_render_quota = MagicMock()
    win._batch_placeholders = {}  # [MEM] 占位死区段在 __new__ 桩上会抛 RuntimeError

    scroll_area = QScrollArea()
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    card = MessageCard(role="assistant", parent=container)
    card.setFixedHeight(300)
    layout.addWidget(card)
    scroll_area.setWidget(container)
    scroll_area.resize(400, 200)
    scroll_area.show()
    qapp.processEvents()
    win.chat_scroll_area = scroll_area
    win.chat_layout = layout

    calls = []
    win._sync_single_card_width = lambda c, force=True: calls.append(id(c))  # type: ignore[method-assign]

    win._sync_visible_cards_on_scroll()
    assert len(calls) == 1, "首拍：卡片新进入视口，应同步宽度"

    win._sync_visible_cards_on_scroll()
    assert len(calls) == 1, "第二拍：卡片仍在上一拍视口集内，应跳过 sync_width"

    # 滚出视口后又滚回：集合已不含该卡 → 重新同步
    win._last_visible_card_ids = set()
    win._sync_visible_cards_on_scroll()
    assert len(calls) == 2, "离开视口后再次滚入必须重新同步（保证宽度正确）"


# ─── T36 P1：会话切换后新卡宽度必同步（id 复用防串） ─────────────────


def test_take_chat_widgets_resets_visible_set():
    """会话切换出口必须清空可视集（T36 P1 的动作）"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._current_assistant_card = None
    win._displayed_session_id = None
    win._last_visible_card_ids = {111, 222}  # 旧会话残留 id

    from PyQt5.QtWidgets import QVBoxLayout

    container = QWidget()
    win.chat_layout = QVBoxLayout(container)

    win._take_chat_widgets()

    assert win._last_visible_card_ids == set(), (
        "必须清空可视集：否则新卡复用旧卡堆地址（id 相同）会被误判'已同步'而永久跳过宽度同步"
    )


def test_new_card_with_recycled_id_is_resynced(qapp):
    """T36 P1 行为复现：新卡命中旧 id 时仍必须跑宽度同步

    复现路径：旧会话卡片 id 残留在 _last_visible_card_ids，新会话卡片复用同一
    堆地址 → 旧实现 `cid in prev_visible` 判真 → continue 跳过 sync_width →
    新卡宽度永久错。T36 在 _take_chat_widgets 清空集合后，该判定必然为假。
    """
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout

    from plugins.qt_frontend.widgets.message_card import MessageCard

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._restore_queue = []
    win._log_render_quota = MagicMock()
    win._batch_placeholders = {}  # [MEM] 占位死区段在 __new__ 桩上会抛 RuntimeError

    scroll_area = QScrollArea()
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    card = MessageCard(role="assistant", parent=container)
    card.setFixedHeight(300)
    layout.addWidget(card)
    scroll_area.setWidget(container)
    scroll_area.resize(400, 200)
    scroll_area.show()
    qapp.processEvents()
    win.chat_scroll_area = scroll_area
    win.chat_layout = layout

    synced = []
    win._sync_single_card_width = lambda c, force=True: synced.append(id(c))  # type: ignore[method-assign]

    # 模拟「会话切换前」的残留：可视集里已有本卡 id（等价于堆地址复用场景）
    win._last_visible_card_ids = {id(card)}

    # 未清空时（修复前语义）：被误判为已同步 → 跳过
    win._sync_visible_cards_on_scroll()
    assert synced == [], "前置校验：残留 id 确实会触发跳过（复现修复前的 bug 路径）"

    # T36 P1 修复动作：清空可视集
    win._last_visible_card_ids = set()
    win._sync_visible_cards_on_scroll()
    assert len(synced) == 1, "清空可视集后，同一张卡必须重新同步宽度（T36 P1 锁死点）"


# ─── away 守卫：sticky 逐拍锚定不得拽回已滚离的视口 ───────────────────

def test_maintain_bottom_anchor_respects_away(qapp, monkeypatch):
    """[MEM] away 守卫：sticky 窗口内滚离底部（`_should_follow_bottom=False`）
    → `_maintain_bottom_anchor` 清 deadline、停 timer、不再 setValue。

    回归「用户滚到顶被贴底链拽回」：sticky 期间 `_scroll_bottom_timer` 被
    停但 `_bottom_anchor_timer` 不停，逐拍 setValue(landed_bottom) 把视口
    拽回底部。与 `_do_scroll_to_bottom` 的 away 守卫对齐。
    """
    import time as _time
    from PyQt5.QtCore import QObject, QTimer

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    QObject.__init__(win)
    win._is_destroyed = False
    win._is_jump_scroll_locked = lambda: False
    win._should_follow_bottom = lambda: False  # away=True（用户滚离）
    win._bottom_anchor_deadline = _time.monotonic() + 10.0  # sticky 窗口内
    timer = QTimer()
    timer.start(10000)
    win._bottom_anchor_timer = timer
    win._scroll_diag = MagicMock()
    win.chat_scroll_area = MagicMock()
    scroll_bar = MagicMock()
    win.chat_scroll_area.verticalScrollBar.return_value = scroll_bar
    win._sync_scroll_maximum = MagicMock()
    win._landed_bottom_value = MagicMock(return_value=999)

    win._maintain_bottom_anchor()

    scroll_bar.setValue.assert_not_called()
    assert win._bottom_anchor_deadline == 0.0
    assert not timer.isActive(), "away 守卫必须停掉逐拍锚定 timer"
    win._scroll_diag.assert_any_call("anchor-away", throttle=1.0)


def test_maintain_bottom_anchor_still_anchors_when_following(qapp, monkeypatch):
    """对照：away=False（跟随态）→ 逐拍锚定照常（setValue + timer 重启）。

    防止 away 守卫误伤正常锚定路径。
    """
    import time as _time
    from PyQt5.QtCore import QObject, QTimer

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    QObject.__init__(win)
    win._is_destroyed = False
    win._is_jump_scroll_locked = lambda: False
    win._should_follow_bottom = lambda: True  # 跟随态
    win._bottom_anchor_deadline = _time.monotonic() + 10.0
    timer = QTimer()
    timer.start(10000)
    win._bottom_anchor_timer = timer
    win._scroll_diag = MagicMock()
    win.chat_scroll_area = MagicMock()
    scroll_bar = MagicMock()
    win.chat_scroll_area.verticalScrollBar.return_value = scroll_bar
    win._programmatic_scroll_depth = 0
    win._sync_scroll_maximum = MagicMock()
    win._landed_bottom_value = MagicMock(return_value=999)

    win._maintain_bottom_anchor()

    scroll_bar.setValue.assert_called()
    assert timer.isActive(), "跟随态 timer 必须重启（逐拍驱动继续）"
    win._scroll_diag.assert_any_call("anchor")


# ─── [JUMP] _snap_bottom_queued 跳转锁单点收紧（#64 / #45）───

def test_snap_bottom_queued_blocked_by_jump_lock(qapp):
    """跳转锁真（尾巴过期但 in_flight）→ 不 setValue。

    回归 #45：`_should_follow_bottom()` 只认 until 未过期，跳转 t≈3.1s 起
    本槽投递撞锁空窗被放行，`setValue(landed)` 把落点拽回底部。单点收紧
    后锁判据由 `_is_jump_scroll_locked()`（含 in_flight 检查 + 10s hard cap）兜住。
    """
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._bottom_snap_queued = True
    win._programmatic_scroll_depth = 0
    win._should_follow_bottom = lambda: True  # 公共判据放行（空窗场景）
    win._is_jump_scroll_locked = lambda: True  # 锁仍真（in_flight）
    win.chat_scroll_area = MagicMock()
    scroll_bar = MagicMock()
    win.chat_scroll_area.verticalScrollBar.return_value = scroll_bar
    win._landed_bottom_value = MagicMock(return_value=999)

    win._snap_bottom_queued()

    assert win._bottom_snap_queued is False, "队列标志必须先清，防止锁期内反复重投"
    assert not scroll_bar.setValue.called, "跳转锁期内 queued snap 不得贴底（#45 拉回根因）"


def test_snap_bottom_queued_follow_state_still_snaps(qapp):
    """对照：锁假 + 跟随态 → setValue 照常执行（既有行为不回归）"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._bottom_snap_queued = True
    win._programmatic_scroll_depth = 0
    win._should_follow_bottom = lambda: True
    win._is_jump_scroll_locked = lambda: False
    win.chat_scroll_area = MagicMock()
    scroll_bar = MagicMock()
    # 贴底前会用「已落地底」补齐 range（landed > maximum 才抬高），
    # 桩必须给出可比较的数值，否则 MagicMock 参与 > 比较直接 TypeError。
    scroll_bar.maximum.return_value = 0
    win.chat_scroll_area.verticalScrollBar.return_value = scroll_bar
    win._landed_bottom_value = MagicMock(return_value=999)

    win._snap_bottom_queued()

    scroll_bar.setValue.assert_called_once_with(999)

