# -*- coding: utf-8 -*-
"""回归测试：繁忙插话 + 立刻停止 → 幽灵用户卡片导致撤回静默失败（2026-09-13）

症状：AI 流式中发消息（走插话通道）后立刻点停止，点击用户消息卡片的「撤回」
无反应，日志报 [UNDO] Cannot determine valid round_index for card；
随后尝试删除同样失败（[DELETE] Invalid round_index）。

根因：
1. 繁忙发送走 _interject_entry：消息 put 进 hook 队列（_interject=True）+
   UI 立即出用户卡片，但消息不写 session（worker 消费时才落库）
2. 立刻停止 → worker 取消路径 _cancel_with_stop_hook 排空 hook 队列，
   插话消息被 stash 回收（take_recovered_interjects 回填输入框）
3. finalize 用 worker 基线+partial 全量覆写 session（插话从未进基线）
4. UI 卡片无人删除 → session 无对应消息的幽灵卡片
5. 撤回四层 round_index 定位全败（层 1-3 越界、层 4 文本匹配不到）→ 静默 warning

修复：
- M1: _interject_entry 出卡时打 _interject_pending 标记
- M2: _on_finalize_complete 回收回填时按标记删除幽灵卡片
- M3: _undo_from_message 四层全败时兜底删除幽灵卡片（仅删卡片不截断 session）

运行: uv run pytest tests/widgets/test_interject_ghost_card.py -v
"""

import inspect
import sys
from pathlib import Path
from unittest.mock import MagicMock

from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QVBoxLayout, QWidget

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import plugins.qt_frontend.main_widget as mw
from tests.main_window_source import method_module


# ============ 源码契约测试（无 Qt 依赖） ============


def test_m1_interject_entry_marks_pending_card():
    """M1：_interject_entry 出卡时必须打 _interject_pending 标记"""
    src = inspect.getsource(mw.OpenAIChatToolWindow._interject_entry)
    assert "card._interject_pending = True" in src, (
        "_interject_entry 创建用户卡片时必须打 _interject_pending 标记，供幽灵卡片清理与撤回兜底定位"
    )


def test_m2_finalize_recovery_removes_ghost_card():
    """M2：_on_finalize_complete 回收回填插话时必须清理幽灵卡片"""
    src = inspect.getsource(mw.OpenAIChatToolWindow._on_finalize_complete)
    assert "_restore_recovered_interjects()" in src
    src = inspect.getsource(mw.OpenAIChatToolWindow._restore_recovered_interjects)
    assert "_remove_interject_ghost_card" in src, "回收插话回填输入框时必须同步删除幽灵用户卡片（session 无对应消息）"


def test_m3_undo_fallback_before_warning():
    """M3：_undo_from_message 兜底清理必须先于告警返回"""
    src = inspect.getsource(mw.OpenAIChatToolWindow._undo_from_message)
    fallback_pos = src.find("self._remove_interject_ghost_card(")
    warning_pos = src.find("[UNDO] Cannot determine valid round_index for card")
    assert fallback_pos != -1, "撤回失败分支应先尝试幽灵卡片兜底清理"
    assert warning_pos != -1, "非幽灵卡片场景仍需保留告警"
    assert fallback_pos < warning_pos, "兜底清理必须先于告警返回"


def test_committed_interject_card_is_registered_to_its_message_batch(qapp):
    """插话落入会话后，现有临时卡必须接管正式批次，避免虚拟滚动重复建卡。"""
    from plugins.qt_frontend.widgets.message_card import MessageCard

    container = QWidget()
    layout = QVBoxLayout(container)
    card = MessageCard(parent=container, role="user")
    card._turn_id = "interject-turn"
    card._interject_pending = True
    layout.addWidget(card)

    win = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    win.chat_layout = layout
    win._sync_batch_structures = MagicMock()
    win._register_new_cards_into_batches = MagicMock()
    messages = [{"role": "user", "content": "插话内容", "_turn_id": "interject-turn"}]

    assert win._reconcile_injected_interject_cards(messages) is True
    assert card._message_index == 0
    assert card._source_message["_turn_id"] == "interject-turn"
    assert card._interject_pending is False
    win._sync_batch_structures.assert_called_once_with()
    win._register_new_cards_into_batches.assert_called_once_with()

    container.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


# ============ 行为测试（Fake layout，无 Qt 依赖） ============


class _FakeCard:
    """最小卡片：满足 _remove_interject_ghost_card / delete_widgets_from_layout 所需接口"""

    def __init__(self, role="user", text="", pending=False, welcome=False):
        self.role = role
        self._text = text
        self._interject_pending = pending
        self._is_welcome = welcome
        self.cleaned = False
        self.delete_later_called = False

    def get_plain_text(self):
        return self._text

    def cleanup(self):
        self.cleaned = True

    def hide(self):
        pass

    def setParent(self, p):
        pass

    def deleteLater(self):
        self.delete_later_called = True


class _FakeLayoutItem:
    def __init__(self, w):
        self._w = w

    def widget(self):
        return self._w


class _FakeLayout:
    def __init__(self, widgets):
        self._widgets = list(widgets)

    def count(self):
        return len(self._widgets)

    def itemAt(self, i):
        if 0 <= i < len(self._widgets):
            return _FakeLayoutItem(self._widgets[i])
        return None

    def removeWidget(self, w):
        self._widgets.remove(w)


def _make_widget(layout_widgets, monkeypatch):
    """构造最小 widget：__new__ 绕过 Qt 初始化，注入幽灵卡片清理所需依赖"""
    monkeypatch.setattr(method_module("_remove_interject_ghost_card"), "MessageCard", _FakeCard)
    w = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    w.chat_layout = _FakeLayout(layout_widgets)
    w._rebuild_batch_cards_from_layout = lambda: None
    w._refresh_all_cards_round_index = lambda: None
    return w


def test_ghost_card_removed_by_marker_and_text(monkeypatch):
    """按标记 + 文本倒序定位幽灵卡片并删除（含其后到下一 user 卡的 widgets）"""
    normal_user = _FakeCard(role="user", text="真实消息一")
    assistant = _FakeCard(role="assistant", text="回复")
    ghost = _FakeCard(role="user", text="插话消息", pending=True)
    trailing = _FakeCard(role="assistant", text="插话的回复")
    w = _make_widget([normal_user, assistant, ghost, trailing], monkeypatch)

    assert w._remove_interject_ghost_card("插话消息") is True
    remaining = w.chat_layout._widgets
    assert ghost not in remaining, "幽灵卡片应被删除"
    assert trailing not in remaining, "幽灵卡片之后到下一 user 卡的 widgets 应一并删除"
    assert normal_user in remaining and assistant in remaining, "此前的真实卡片不受影响"


def test_ghost_card_same_text_takes_latest(monkeypatch):
    """同文本多次插话：倒序取最近一张（session 中可能已有同名旧消息卡片）"""
    older = _FakeCard(role="user", text="重复文本", pending=True)
    normal = _FakeCard(role="user", text="真实消息")
    newer = _FakeCard(role="user", text="重复文本", pending=True)
    w = _make_widget([older, normal, newer], monkeypatch)

    assert w._remove_interject_ghost_card("重复文本") is True
    remaining = w.chat_layout._widgets
    assert newer not in remaining, "应删除最近一张幽灵卡片"
    assert older in remaining, "更早的同文本卡片不受影响"


def test_unmarked_card_is_not_removed(monkeypatch):
    """无 _interject_pending 标记的普通卡片不得误删"""
    normal = _FakeCard(role="user", text="普通用户消息")
    w = _make_widget([normal], monkeypatch)

    assert w._remove_interject_ghost_card("普通用户消息") is False
    assert normal in w.chat_layout._widgets


def test_no_match_returns_false(monkeypatch):
    """文本不匹配时返回 False 且布局不动"""
    ghost = _FakeCard(role="user", text="插话消息", pending=True)
    w = _make_widget([ghost], monkeypatch)

    assert w._remove_interject_ghost_card("不存在的文本") is False
    assert ghost in w.chat_layout._widgets


# ============ M4：撤回兜底回填输入框 + 停止回填去重（2026-10-10） ============


def test_m4_undo_fallback_restores_input():
    """M4：幽灵卡兜底撤回成功后必须回填输入框并登记已撤回文本"""
    src = inspect.getsource(mw.OpenAIChatToolWindow._undo_from_message)
    assert "_withdraw_interject_to_input" in src, (
        "幽灵卡片兜底只删卡不回填 = 插话文本丢失（2026-10-10 撤销不回输入框根因），"
        "撤回成功后必须取回输入框"
    )


class _FakeInputArea:
    def __init__(self, text=""):
        self._text = text

    def toPlainText(self):
        return self._text

    def setPlainText(self, t):
        self._text = t


def _make_withdraw_widget():
    """构造撤回回填所需最小 widget"""
    w = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    w.input_area = _FakeInputArea()
    w._interject_withdrawn_texts = set()
    return w


def test_withdraw_to_input_empty_box_sets_text():
    """输入框为空 → 直接回填文本并登记去重集合"""
    w = _make_withdraw_widget()
    card = _FakeCard(role="user", text="插话消息")
    w._withdraw_interject_to_input(card)
    assert w.input_area.toPlainText() == "插话消息"
    assert "插话消息" in w._interject_withdrawn_texts


def test_withdraw_to_input_nonempty_box_appends():
    """输入框非空 → 追加（与停止回填链路同语义）"""
    w = _make_withdraw_widget()
    w.input_area = _FakeInputArea("已有草稿")
    card = _FakeCard(role="user", text="插话消息")
    w._withdraw_interject_to_input(card)
    assert w.input_area.toPlainText() == "已有草稿\n插话消息"


def test_filter_withdrawn_interjects_skips_and_unregisters():
    """停止回填过滤：已撤回文本被跳过（防 stash 迟到重复回填）且只消费一次"""
    w = _make_withdraw_widget()
    w._interject_withdrawn_texts.add("插话消息")
    recovered = [
        {"_interject_text": "插话消息"},
        {"_interject_text": "另一条"},
    ]
    kept = w._filter_withdrawn_interjects(recovered)
    assert [item["_interject_text"] for item in kept] == ["另一条"]
    # 一次性消费：同文本第二次出现不再拦截（对齐新插入的同文本插话）
    assert "插话消息" not in w._interject_withdrawn_texts


# ============ M5：中止后残留插话复活 → 双卡片（2026-10-29） ============

class _FakeBackend:
    """记录摘队列调用"""

    def __init__(self):
        self.withdrawn = []
        self.reclaimed = 0

    def withdraw_interject(self, text):
        self.withdrawn.append(text)
        return 1

    def reclaim_pending_interjects(self):
        self.reclaimed += 1
        return 1


def test_ghost_card_removal_withdraws_queue_entry(monkeypatch):
    """删幽灵卡时必须摘除 hook 队列中的同类插话条目

    残留条目会被下一个 worker 当新插话消费 → 已撤回消息复活 + 双卡片。
    """
    ghost = _FakeCard(role="user", text="插话消息", pending=True)
    w = _make_widget([ghost], monkeypatch)
    w.backend = _FakeBackend()

    assert w._remove_interject_ghost_card("插话消息") is True
    assert w.backend.withdrawn == ["插话消息"], "删幽灵卡必须同步摘除队列中未消费的插话条目"


def test_stop_clicked_reclaims_pending_interjects():
    """源码契约：停止链路必须立即回收队列插话（不等 worker 线程退出）"""
    src = inspect.getsource(mw.OpenAIChatToolWindow._on_stop_clicked)
    assert "reclaim_pending_interjects" in src, (
        "中止时 worker 可能卡在工具执行，退出不经过取消排空 → 停止链路必须主动回收插话"
    )


def test_delete_message_handles_ghost_interject_card():
    """源码契约：删除路径对幽灵插话卡兜底（删卡 + 摘队列 + 登记，不回填输入框）"""
    src = inspect.getsource(mw.OpenAIChatToolWindow._delete_message)
    assert "_interject_pending" in src, "删除未生效分支必须识别幽灵插话卡"
    assert "withdraw_interject" in src, "删除幽灵插话卡必须同步摘除队列条目"
    assert "_remove_interject_ghost_card" in src, "删除幽灵插话卡必须移除 UI 卡片"
    assert "_withdraw_interject_to_input" not in src, "删除语义不回填输入框（撤回才回填）"


def test_mail_before_interject_stays_on_original_reply(qapp):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    container = QWidget()
    layout = QVBoxLayout(container)
    before, user, after = [MessageCard(parent=container, role=role) for role in ("assistant", "user", "assistant")]
    for index, card in enumerate((before, user, after), 1):
        card._message_index = index
        layout.addWidget(card)
    before._turn_id = "initial"
    before._content_data = [{"type": "text", "text": "处理第一项"}]
    after._content_data = []
    user._turn_id = "interject"
    user._interject_pending = True
    win = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    win.chat_layout = layout
    win._current_assistant_card = after
    win._sync_batch_structures = MagicMock()
    win._register_new_cards_into_batches = MagicMock()
    win._batch_cards = [None, [before], [user], [after]]
    messages = [
        {"role": "user", "content": "开始", "_turn_id": "initial"},
        {"role": "assistant", "content": "处理第一项"},
        {"role": "user", "content": "来信", "_hook_event": "SubAgentMessage",
         "_hook_injected": True, "_delivery_id": "d1",
         "_subagent_mail": {"kind": "report", "event_id": "d1", "body": "来信"}},
        {"role": "user", "content": "请继续", "_turn_id": "interject"},
    ]
    try:
        # 只在实际消费时绑定用户插话卡，不能拿预写占位当成真实轮次边界。
        pending = [*messages[:-2], dict(messages[-1], _interject_pending=True)]
        assert not win._reconcile_injected_interject_cards(pending)
        assert user._interject_pending
        assert win._reconcile_injected_interject_cards(messages)
        assert not win._reconcile_injected_interject_cards(messages)
        assert [b.get("_delivery_id") or b.get("text") for b in before._content_data] == ["处理第一项", "d1"]
        assert not after._content_data
    finally:
        container.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_no_pending_interject_skips_history_regroup(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    container = QWidget()
    layout = QVBoxLayout(container)
    card = MessageCard(parent=container, role="user")
    layout.addWidget(card)
    win = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
    win.chat_layout = layout
    messages = MagicMock()
    monkeypatch.setattr(method_module("_reconcile_injected_interject_cards"), "engine_messages", messages)
    try:
        assert win._reconcile_injected_interject_cards([{"role": "user", "content": "历史"}]) is False
        messages.group_messages_for_display.assert_not_called()
    finally:
        container.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
