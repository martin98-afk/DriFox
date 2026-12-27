# -*- coding: utf-8 -*-
# 注意：__new__ + 手工塞属性的 fixture 必须与生产 __init__ 对账，否则会掩盖 AttributeError 类回归
"""[A3-C] 方案 C：非活动标签卡片延迟销毁（DRIFOX_TAB_KEEP_SECS）。

覆盖（#26 规格 1-5）：
1. 默认 0 → 切走即走原销毁链（keep=False，行为与改前一致）
2. >0 → 切走后卡片存活未 deleteLater；切回零重建（同一 widget 对象回布局）
3. 到期 → 原销毁链执行（cleanup/deleteLater）、槽清空、定时器停
4. A→B→A→B → 只保留最近一个，不累积
5. 非法值/负值 → 回退 0

__new__ 最小实例（与 test_virtual_scroll_recycle_rebuild_loop 同法，不触 WebEngine）。
"""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLayout, QVBoxLayout, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def _is_deleted(w) -> bool:
    import sip

    return sip.isdeleted(w)


class _Host(QWidget):
    """chat_layout 宿主（offscreen 不显示）"""


@pytest.fixture
def win(qapp):
    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    for key, value in {
        "_is_destroyed": False,
        "_displayed_session_id": None,
        "_current_session_id": None,
        "_kept_session_tabs": {},
        "_pending_kept_restore": None,
        "_session_card_cache": {},
        "_rendered_card_count": 0,
        "_batch_cards": [],
        "_message_batch": [],
        "_user_prefix_cache": [0],
        "_node_batch_map_cache": None,
        "_last_visible_card_ids": set(),
        "_visible_batch_start": 0,
        "_visible_batch_end": 0,
        "_is_loading_history_batches": False,
        "_lazy_batch_timer_active": False,
        "_pending_lazy_cards": [],
        "_current_assistant_card": None,
    }.items():
        setattr(w, key, value)
    # 生产语义的活性判定（sip.isdeleted）
    w._is_widget_alive = lambda x: not _is_deleted(x)
    w._clear_pending_diff_stats = MagicMock()
    w._reset_bottom_follow = MagicMock()
    w._sync_global_rendered_pages = MagicMock()
    host = _Host()
    w._probe_host = host  # 保持引用：局部变量被 GC 会连带删掉布局的 C++ 对象
    lay = QVBoxLayout(host)
    # chat_layout 需要的布局语义：count/takeAt/addWidget/removeWidget
    w.chat_layout = lay
    return w


def _make_cards(w, n, prefix="c"):
    """造 n 张假卡片塞进 chat_layout，并同步 _batch_cards/_message_batch"""
    cards = []
    for i in range(n):
        c = QWidget()
        c.cleanup = MagicMock()
        c.setObjectName(f"{prefix}_{i}")
        cards.append(c)
        w.chat_layout.addWidget(c)
    w._batch_cards = [[c] for c in cards]
    w._message_batch = [[{"role": "user"}] for _ in cards]
    w._user_prefix_cache = [0]
    return cards


def test_default_zero_keeps_old_behavior(monkeypatch, win):
    """1. 默认 0：_keep_previous_session_tab 返回 False（走原销毁链），槽不建"""
    monkeypatch.delenv("DRIFOX_TAB_KEEP_SECS", raising=False)
    assert win._load_tab_keep_secs() == 0
    _make_cards(win, 2)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is False
    assert win._kept_session_tabs == {}


def test_keep_then_restore_same_widgets(monkeypatch, win):
    """2. >0：切走保留（卡片存活未 deleteLater）；切回同一对象回布局零重建"""
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    cards = _make_cards(win, 2)
    snap_ref = win._batch_cards  # 快照应还原到同一列表对象
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True
    kept = win._kept_session_tabs["s1"]
    assert kept is not None and kept["sid"] == "s1"
    for c in cards:
        assert not _is_deleted(c), "保留期内卡片被销毁"
    assert kept["timer"].isActive()

    # 新会话重建覆盖状态（模拟切换后的窗口状态）
    win._batch_cards = [None]
    win._message_batch = [[]]

    # 切回：同一 widget 对象恢复（零重建）
    assert win._restore_kept_session("s1") is True
    assert win._kept_session_tabs == {}
    assert win._batch_cards is snap_ref  # 快照还原（同一列表对象）
    assert win._batch_cards[0][0] is cards[0]
    for c in cards:
        assert not _is_deleted(c)


def test_restore_prepends_before_cards_created_while_away(monkeypatch, win):
    """切回时保留历史必须前置：切走期间新产生的实时卡（如插话消费新开的
    回复卡）是更新的内容，不能被历史反超。"""
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    kept_cards = _make_cards(win, 2)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True
    # 切走期间：新回复卡追加进已清空的布局
    live = QWidget()
    win.chat_layout.addWidget(live)
    assert win._restore_kept_session("s1") is True
    order = [win.chat_layout.itemAt(i).widget() for i in range(win.chat_layout.count())]
    assert order == [kept_cards[0], kept_cards[1], live], "保留历史未前置，实时卡被反超"


def test_expire_runs_destroy_chain(monkeypatch, win):
    """3. 到期：原销毁链（cleanup + 脱父 + deleteLater）执行、槽清空、定时器停"""
    win._tool_card_map = {}  # 模拟生产 __init__ 已初始化
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    cards = _make_cards(win, 2)
    win._displayed_session_id = "s1"
    win._keep_previous_session_tab()
    kept = win._kept_session_tabs["s1"]
    for c in cards:
        c.cleanup = MagicMock()
        c.setParent(win.chat_layout.parentWidget())
    win._expire_kept_session()
    for c in cards:
        c.cleanup.assert_called_once()
        assert c.parent() is None, "销毁链未解除父引用"
    assert win._kept_session_tabs == {}
    assert not kept["timer"].isActive()


def test_single_slot_no_accumulation(monkeypatch, win):
    """4. A→B→A→B 快速切换：只保留最近一个，旧保留先走销毁链"""
    win._tool_card_map = {}  # 模拟生产 __init__ 已初始化
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    cards_a = _make_cards(win, 1, prefix="A")
    win._displayed_session_id = "A"
    win._keep_previous_session_tab()
    kept_b = _make_cards(win, 1, prefix="B")
    win._displayed_session_id = "B"
    win._keep_previous_session_tab()  # 名额被占：A 保留先销毁
    assert list(win._kept_session_tabs) == ["B"]
    from PyQt5.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)  # 强投删除队列
    assert _is_deleted(cards_a[0]), "被挤出的 A 卡未走销毁链"
    _make_cards(win, 1, prefix="A2")
    win._displayed_session_id = "A"
    win._keep_previous_session_tab()
    assert list(win._kept_session_tabs) == ["A"]
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert _is_deleted(kept_b[0]), "被挤出的 B 卡未走销毁链"


def test_tool_card_map_cleared_on_switch(win, monkeypatch):
    """[A3-2] 切会话 _clear_chat_area 清空 _tool_card_map；新写入可正常读出"""
    from unittest.mock import MagicMock

    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "0")

    win._tool_card_map = {"old_tid": MagicMock()}
    # _clear_chat_area 需要的容器已由 fixture/chat_layout 提供
    win._current_assistant_card = None
    win._clear_chat_area(delete_widgets=False)
    assert not win._tool_card_map, "切会话后工具卡映射未清空"
    # 新会话写入新工具卡 → 正常读出（clear 不破坏功能）
    new_card = MagicMock()
    win._tool_card_map["new_tid"] = new_card
    assert win._tool_card_map.get("new_tid") is new_card


def test_tool_card_map_entries_of_expired_kept_cards_pruned(win, monkeypatch):
    """驻留卡到期销毁：只剔除指向已销毁驻留卡的映射，不误伤当前会话的映射"""
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    cards = _make_cards(win, 1)
    win._displayed_session_id = "s1"
    win._keep_previous_session_tab()
    live = QWidget()
    win._tool_card_map = {"kept_tid": cards[0], "live_tid": live}
    win._expire_kept_session()
    assert "kept_tid" not in win._tool_card_map, "已销毁驻留卡的映射未剔除"
    assert win._tool_card_map.get("live_tid") is live, "当前会话映射被误清"


def test_invalid_env_falls_back_to_zero(win, monkeypatch):
    """5. 非法值/负值/0 → 回退 0"""
    for bad in ("", "abc", "-1", "0"):
        monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", bad)
        assert win._load_tab_keep_secs() == 0, f"非法值 {bad!r} 未回退 0"
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "5")
    assert win._load_tab_keep_secs() == 5


def test_clear_chat_area_no_attribute_error_without_lazy_field(win):
    """回归（欢迎卡 P0）：_tool_card_map 是 _on_stream_started 懒初始化属性，
    未流过式的实例没有它——_clear_chat_area/_expire_kept_session 必须防御式
    读取，否则切会话即 AttributeError → 会话加载中断 → 欢迎卡不渲染。
    本用例刻意不预置该字段，复现生产初始化路径。"""
    from unittest.mock import MagicMock

    # 删掉 fixture 预置的字段，回到真实「未流式」实例状态
    # （__dict__ 直查直删：hasattr 会触发 Qt 属性机制在 __new__ 实例上炸）
    win.__dict__.pop("_tool_card_map", None)
    assert "_tool_card_map" not in win.__dict__
    # 载体限制：__new__ 实例无 C++ 包装，属性缺失抛 RuntimeError（生产完整
    # 实例抛 AttributeError，getattr 默认值只兜后者）——故运行时路径在此不可
    # 直测，改用锚点断言锁住防御式读取（两处 clear 均为 getattr+None 兜底）。
    src = (Path(__file__).resolve().parents[2] / "plugins" / "qt_frontend" / "main_widget.py").read_text(encoding="utf-8")
    assert "self._tool_card_map: dict = {}" in src, (
        "__init__ 缺少 _tool_card_map 初始化（懒初始化会让未流式窗口 AttributeError）"
    )
    assert src.count("self._tool_card_map.clear()") >= 2, "两处清理锚点丢失"
    # _expire 路径在槽为 None 时直接返回，同样不触属性（运行时安全）
    win._expire_kept_session()


def test_restore_preserves_alignment_and_spacer_stretch(monkeypatch, win):
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    user, assistant, spacer = _make_cards(win, 3)
    user.role, assistant.role = "user", "assistant"
    user.setFixedWidth(200)
    assistant.setFixedWidth(300)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab()
    assert win._restore_kept_session("s1")
    layout = win.chat_layout
    assert layout.itemAt(0).alignment() == Qt.AlignRight
    assert layout.itemAt(1).alignment() == Qt.AlignLeft
    assert not layout.itemAt(2).alignment()
    assert layout.stretch(2) == 0
    win._probe_host.resize(800, 600)
    layout.activate()
    assert user.geometry().right() == layout.contentsRect().right()
    assert assistant.geometry().left() == layout.contentsRect().left()
    assert spacer.width() == layout.contentsRect().width()


def _attach_running_backend(win, running_ids):
    class _Backend:
        def _is_session_pinned(self, sid):
            return sid in running_ids

    win.backend = _Backend()


def test_running_session_kept_without_keep_env(monkeypatch, win):
    """运行中会话不受 DRIFOX_TAB_KEEP_SECS 限制：默认 0 也驻留卡片树（无过期）"""
    monkeypatch.delenv("DRIFOX_TAB_KEEP_SECS", raising=False)
    _attach_running_backend(win, {"s1"})
    win._capture_kept_stream_snapshot = MagicMock(return_value=None)
    cards = _make_cards(win, 2)
    win._displayed_session_id = "s1"

    assert win._keep_previous_session_tab() is True
    entry = win._kept_session_tabs["s1"]
    assert entry["running"] is True and entry["timer"] is None
    for card in cards:
        assert not _is_deleted(card), "运行中会话驻留期卡片被销毁"

    # 切回零重建：同一 widget 对象回布局
    win._batch_cards = [None]
    win._message_batch = [[]]
    assert win._restore_kept_session("s1") is True
    assert win._kept_session_tabs == {}
    assert win.chat_layout.itemAt(0).widget() is cards[0]
    assert win._pending_kept_restore is not None


def test_multiple_running_sessions_kept_simultaneously(monkeypatch, win):
    """可同时驻留多个运行中会话的卡片树（互不挤占）"""
    monkeypatch.delenv("DRIFOX_TAB_KEEP_SECS", raising=False)
    _attach_running_backend(win, {"s1", "s2"})
    win._capture_kept_stream_snapshot = MagicMock(return_value=None)

    a_cards = _make_cards(win, 1, prefix="A")
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True
    b_cards = _make_cards(win, 1, prefix="B")
    win._displayed_session_id = "s2"
    assert win._keep_previous_session_tab() is True
    assert set(win._kept_session_tabs) == {"s1", "s2"}

    assert win._restore_kept_session("s1") is True
    assert win.chat_layout.itemAt(0).widget() is a_cards[0]
    assert "s2" in win._kept_session_tabs
    assert not _is_deleted(b_cards[0]), "另一运行中会话的驻留卡被误销毁"


def test_restore_kept_running_session_passes_stream_snapshot(win):
    _attach_running_backend(win, {"s1"})
    snapshot = [{"role": "assistant", "content": "前半"}]
    win._capture_kept_stream_snapshot = MagicMock(return_value=snapshot)
    _make_cards(win, 1)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True

    assert win._restore_kept_session("s1") is True
    assert win._pending_kept_restore is not None
    assert win._pending_kept_restore.get("stream_snapshot") == snapshot


def test_restore_rejected_when_run_state_changed(win):
    """驻留期间运行态变了（后台结束/久置后重新开跑）：不复用失真卡片树"""
    _attach_running_backend(win, {"s1"})
    win._capture_kept_stream_snapshot = MagicMock(return_value=None)
    cards = _make_cards(win, 1)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True

    _attach_running_backend(win, set())  # 后台结束：pin 判据转为不运行
    assert win._restore_kept_session("s1") is False
    assert "s1" not in win._kept_session_tabs
    assert cards[0].parent() is None, "失真驻留卡未走销毁链"


def test_retire_running_kept_after_background_finish(monkeypatch, win):
    monkeypatch.delenv("DRIFOX_TAB_KEEP_SECS", raising=False)
    _attach_running_backend(win, {"s1"})
    win._capture_kept_stream_snapshot = MagicMock(return_value=None)
    _make_cards(win, 1)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True

    _attach_running_backend(win, set())
    win._retire_kept_running_if_idle("s1")
    assert "s1" not in win._kept_session_tabs


def test_retire_running_kept_converts_to_normal_lru_when_keep_enabled(monkeypatch, win):
    """运行结束后仍开 keep：转普通 LRU（单槽 + 过期计时），不再无期限常驻"""
    monkeypatch.setenv("DRIFOX_TAB_KEEP_SECS", "30")
    _attach_running_backend(win, {"s1"})
    win._capture_kept_stream_snapshot = MagicMock(return_value=None)
    _make_cards(win, 1)
    win._displayed_session_id = "s1"
    assert win._keep_previous_session_tab() is True
    entry = win._kept_session_tabs["s1"]
    assert entry["running"] is True and entry["timer"] is None

    _attach_running_backend(win, set())
    win._retire_kept_running_if_idle("s1")
    assert entry["running"] is False
    assert entry["timer"] is not None and entry["timer"].isActive()
    assert "s1" in win._kept_session_tabs


def test_reconcile_restored_kept_batches_keeps_prefix_and_rebuilds_tail(win):
    """驻留期间后台新增/更新尾段：前缀卡片保留，只销毁并重建变化尾段"""
    from types import SimpleNamespace

    from PyQt5.QtCore import QCoreApplication, QEvent

    win._batch_placeholders = {}
    win._batch_placeholder_overhead = {}
    win._initial_visible_batch_count = 12
    win._visible_batch_start = 0
    win._visible_batch_end = 4
    cards = _make_cards(win, 4, prefix="R")
    old = [
        [{"role": "user", "content": "q1", "params": {}}],
        [{"role": "assistant", "content": "a1"}],
        [{"role": "user", "content": "q2", "params": {}}],
        [{"role": "assistant", "content": "partial"}],
    ]
    win._message_batch = old
    session = SimpleNamespace(
        session_id="s1",
        messages=old[0] + old[1] + old[2] + [{"role": "assistant", "content": "partial more"}],
    )
    win.session_manager = SimpleNamespace(get_current_session=lambda: session)
    win._build_user_prefix_cache = MagicMock()
    win._refresh_all_cards_round_index = MagicMock()
    win._render_message_to_card = MagicMock()

    assert win._reconcile_restored_kept_batches("s1") is True
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    # 前 3 批保持不变；第 4 批旧卡销毁，仅新尾段交渲染
    assert not _is_deleted(cards[0]) and not _is_deleted(cards[1]) and not _is_deleted(cards[2])
    assert win._batch_cards[0] is not None and win._batch_cards[2] is not None
    assert win._batch_cards[3] is None
    assert _is_deleted(cards[3])
    assert win._message_batch[3] == [{"role": "assistant", "content": "partial more"}]
    win._render_message_to_card.assert_called_once_with(win._message_batch[3:], batch_offset=3)


def test_running_tail_batch_kept_when_background_adds_reply_batch(win):
    """运行中会话后台补出助手批次：驻留流式卡原位挂到尾批次，不重建卡片"""
    from types import SimpleNamespace

    win._batch_placeholders = {}
    win._batch_placeholder_overhead = {}
    win._initial_visible_batch_count = 12
    win._visible_batch_start = 0
    win._visible_batch_end = 1
    win._batch_cards = [[]]
    win._message_batch = [[{"role": "user", "content": "q1", "params": {}}]]
    user_card = QWidget()
    active_card = QWidget()
    active_card.role = "assistant"
    win.chat_layout.addWidget(user_card)
    session = SimpleNamespace(
        session_id="s1",
        messages=[
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "partial", "_partial": True},
        ],
    )
    win.session_manager = SimpleNamespace(get_current_session=lambda: session)
    win._build_user_prefix_cache = MagicMock()
    win._refresh_all_cards_round_index = MagicMock()
    win._render_message_to_card = MagicMock()

    changed = win._reconcile_restored_kept_batches(
        "s1", {"running": True, "active_card": active_card}
    )
    assert changed is False
    assert len(win._message_batch) == 2
    assert win._batch_cards[1] == [active_card]
    assert active_card._message_index == 1
    win._render_message_to_card.assert_not_called()


def test_running_tail_same_length_content_change_keeps_card(win):
    """运行中回合尾批次内容增长：原地保留助手卡与批次槽，只换数据"""
    from types import SimpleNamespace

    win._batch_placeholders = {}
    win._batch_placeholder_overhead = {}
    user_card = QWidget()
    assistant_card = QWidget()
    win.chat_layout.addWidget(user_card)
    win.chat_layout.addWidget(assistant_card)
    win._batch_cards = [[user_card], [assistant_card]]
    win._message_batch = [
        [{"role": "user", "content": "q1", "params": {}}],
        [{"role": "assistant", "content": "partial"}],
    ]
    session = SimpleNamespace(
        session_id="s1",
        messages=[
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "partial more"},
        ],
    )
    win.session_manager = SimpleNamespace(get_current_session=lambda: session)
    win._build_user_prefix_cache = MagicMock()
    win._refresh_all_cards_round_index = MagicMock()
    win._render_message_to_card = MagicMock()

    changed = win._reconcile_restored_kept_batches("s1", {"running": True, "active_card": None})
    assert changed is False
    assert win._message_batch[-1][0]["content"] == "partial more"
    assert win._batch_cards[1] == [assistant_card]
    assert not _is_deleted(assistant_card)
    win._render_message_to_card.assert_not_called()


def test_round_delta_ops_append_only_and_fallback():
    from plugins.qt_frontend.main_widget import _round_delta_ops

    prev = [{"role": "assistant", "content": "前半", "reasoning_content": "想"}]
    nxt = [{"role": "assistant", "content": "前半后段", "reasoning_content": "想法"}]
    assert _round_delta_ops(prev, nxt) == [("reasoning", "法", False), ("content", "后段")]
    # 非前缀增长 → 不能安全追加
    assert _round_delta_ops(prev, [{"role": "assistant", "content": "别的内容"}]) is None
    # 快照之后新增工具消息 → 工具追加动作
    tool = {"role": "tool", "name": "bash", "content": "done", "tool_call_id": "t1"}
    assert _round_delta_ops(prev, prev + [tool]) == [("tool", tool)]


def test_apply_round_delta_appends_only_tail():
    from plugins.qt_frontend.main_widget import _apply_round_delta_to_card

    card = MagicMock()
    card._content_data = [{"type": "text", "text": "前半"}]
    prev = [{"role": "assistant", "content": "前半", "reasoning_content": ""}]
    nxt = [{"role": "assistant", "content": "前半后段", "reasoning_content": ""}]
    assert _apply_round_delta_to_card(card, prev, nxt) is True
    card.set_content.assert_not_called()
    card.update_content.assert_called_once_with("后段")


def test_apply_round_delta_falls_back_when_card_lags_snapshot():
    from plugins.qt_frontend.main_widget import _apply_round_delta_to_card

    card = MagicMock()
    card._content_data = [{"type": "text", "text": "前半"}]
    prev = [{"role": "assistant", "content": "前半后半", "reasoning_content": ""}]
    nxt = [{"role": "assistant", "content": "前半后半尾", "reasoning_content": ""}]
    assert _apply_round_delta_to_card(card, prev, nxt) is False
    card.update_content.assert_not_called()


def test_running_placeholder_slot_kept_when_fresh_has_no_reply(win):
    """发送后立刻切走再切回：fresh 还没有 partial（模型未输出），驻留的尾部空占位槽
    与助手占位卡必须保留，不得当旧尾段销毁（否则 _current_assistant_card 悬垂）。"""
    from types import SimpleNamespace

    win._batch_placeholders = {}
    win._batch_placeholder_overhead = {}
    win._initial_visible_batch_count = 12
    win._visible_batch_start = 0
    win._visible_batch_end = 2
    user_card = QWidget()
    active_card = QWidget()
    active_card.role = "assistant"
    win.chat_layout.addWidget(user_card)
    win.chat_layout.addWidget(active_card)
    win._batch_cards = [[user_card], [active_card]]
    win._message_batch = [[{"role": "user", "content": "q1", "params": {}}], []]
    session = SimpleNamespace(session_id="s1", messages=[{"role": "user", "content": "q1"}])
    win.session_manager = SimpleNamespace(get_current_session=lambda: session)
    win._build_user_prefix_cache = MagicMock()
    win._refresh_all_cards_round_index = MagicMock()
    win._render_message_to_card = MagicMock()

    changed = win._reconcile_restored_kept_batches("s1", {"running": True, "active_card": active_card})
    assert changed is False
    assert not _is_deleted(active_card)
    assert win.chat_layout.indexOf(active_card) >= 0, "助手占位卡被摘出布局"
    assert win._batch_cards[1] == [active_card]
    assert len(win._message_batch) == len(win._batch_cards)
    win._render_message_to_card.assert_not_called()


def test_running_placeholder_slots_kept_when_user_not_yet_in_session(win):
    """发送时 user 消息尚未进 session.messages（尾部两个空占位槽）：
    切回时 fresh 为空，占位槽与两张新卡都必须保留。"""
    from types import SimpleNamespace

    win._batch_placeholders = {}
    win._batch_placeholder_overhead = {}
    win._initial_visible_batch_count = 12
    win._visible_batch_start = 0
    win._visible_batch_end = 2
    user_card = QWidget()
    active_card = QWidget()
    active_card.role = "assistant"
    win.chat_layout.addWidget(user_card)
    win.chat_layout.addWidget(active_card)
    win._batch_cards = [[user_card], [active_card]]
    win._message_batch = [[], []]
    session = SimpleNamespace(session_id="s1", messages=[])
    win.session_manager = SimpleNamespace(get_current_session=lambda: session)
    win._build_user_prefix_cache = MagicMock()
    win._refresh_all_cards_round_index = MagicMock()
    win._render_message_to_card = MagicMock()

    changed = win._reconcile_restored_kept_batches("s1", {"running": True, "active_card": active_card})
    assert changed is False
    assert not _is_deleted(active_card)
    assert win.chat_layout.indexOf(active_card) >= 0
    assert win._batch_cards[1] == [active_card]
    assert len(win._message_batch) == len(win._batch_cards)
    win._render_message_to_card.assert_not_called()
