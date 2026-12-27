"""消息卡流式收尾与会话持久化回归。"""

import inspect
import sys
import types
from pathlib import Path

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_card import MessageCard


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv)


def test_finish_streaming_clears_stream_text_acc(qapp):
    """finish_streaming 落定后流式原文缓冲必须清空（parts + acc 均不残留）。"""
    _ensure_qapp()
    card = MessageCard(role="assistant", animate_entry=False)
    try:
        card._stream_text_parts = ["x" * 1024]
        card._stream_text_acc = "x" * 1024
        card.finish_streaming()
        assert not card._stream_text_acc, "acc 未清空"
        assert not card._stream_text_parts, "parts 未清空"
    finally:
        card.cleanup()
        card.deleteLater()


def test_finish_streaming_clears_acc_history_path(qapp):
    """history=True（历史加载收尾）路径同样清零。"""
    _ensure_qapp()
    card = MessageCard(role="assistant", animate_entry=False)
    try:
        card._stream_text_parts = ["y" * 512]
        card._stream_text_acc = "y" * 512
        card.finish_streaming(history=True)
        assert not card._stream_text_acc, "acc 未清空"
        assert not card._stream_text_parts, "parts 未清空"
    finally:
        card.cleanup()
        card.deleteLater()


# ─────────────────────────────────────────────
# 6：closeEvent 释放循环跳过 pending 会话（TOCTOU）
# ─────────────────────────────────────────────


def test_close_event_pending_skip_structure():
    """源码结构断言：closeEvent 释放走 release_messages_except 权威入口 +
    双保护层（own_ids + extra_skip）。

    [MEM] 批 IV 修订：closeEvent 释放委托权威入口；async 返回值（本次交给
    后台 flush 的 pending 会话）经 extra_skip 传入——归档导入的 pending 不属
    任何窗口 SessionManager，own_ids 拦不住，必须显式传。
    """
    src = inspect.getsource(OpenAIChatToolWindow.closeEvent)
    assert "release_messages_except(" in src, "释放必须委托权威入口"
    assert "extra_skip=" in src, "必须传 extra_skip（归档导入 pending 不属任何窗口）"
    assert "_pending_flush = self._auto_save_current_session(" in src, "返回值必须捕获（extra_skip 数据源）"
    # 旧的逐会话 remove_session 释放循环必须移除（双实现并存 = 所有权未收敛）
    assert "remove_session(_sid, release_messages_only=True)" not in src, (
        "closeEvent 不得保留逐会话释放循环（所有权已收敛到 release_messages_except）"
    )
    # 释放必须在 async flush 之后（flush 先行，返回值才有意义）
    flush_pos = src.find('self._auto_save_current_session(flush_mode="async")')
    release_pos = src.find("release_messages_except(")
    assert flush_pos != -1 and release_pos != -1 and flush_pos < release_pos
    # session_manager None 守卫（与委托方法同口径）
    assert "if self.session_manager" in src


def test_auto_save_returns_flushed_id_for_async():
    """async 模式返回值 == flush 前一刻的 pending（供关窗循环跳过）。"""
    captured = {}

    class _FakeHM:
        def __init__(self):
            self._pending_save_session_id = None
            self.flushed = []

        def update_session_by_id(self, sid, messages, **kwargs):
            # 模拟 update_session → _schedule_save：保存路径内部登记新 pending
            self._pending_save_session_id = "sess-XYZ"
            return True

        def flush_async(self):
            # 模拟 flush_async 主线程段：读走并清空 pending
            captured["consumed"] = self._pending_save_session_id
            self.flushed.append(self._pending_save_session_id)
            self._pending_save_session_id = None

        def flush(self):
            pass

    class _FakeSM:
        def __init__(self, session):
            self._session = session

        def get_current_session(self):
            return self._session

    class _FakeWin:
        _session_has_history_to_save = OpenAIChatToolWindow._session_has_history_to_save
        _persistable_session_metadata = staticmethod(OpenAIChatToolWindow._persistable_session_metadata)
        _team_kwargs_for_session = OpenAIChatToolWindow._team_kwargs_for_session

        """最小窗口桩：只覆盖 _auto_save_current_session 的执行路径。"""

        def __init__(self, hm):
            self._session_obj = types.SimpleNamespace(
                session_id="sess-XYZ",
                messages=[{"role": "user", "content": "hi"}],
                is_temp=False,
                system_prompt="",
                compaction_state={},
                compaction_cache={},
            )
            self.session_manager = _FakeSM(self._session_obj)
            self.history_manager = hm
            self._session_dirty = True
            self._team_run_id = ""
            self._current_session_id = "sess-XYZ"
            self._current_project = "默认项目"
            self._last_known_worktree = ""
            self._current_provider_name = ""
            self._valid_configs = {}

    hm = _FakeHM()
    win = _FakeWin(hm)
    win._get_current_worktree_path = lambda: ""
    win._api_usage_kwargs = lambda s: {}
    win._get_team_members_snapshot_json = lambda: "[]"
    win._resolve_session_project_fallback = lambda *a, **k: ""
    win._notify_history_data_changed = lambda: None
    hm.find_index_by_session_id = lambda sid: 0
    hm.get_current_title = lambda idx: "t"

    ret = OpenAIChatToolWindow._auto_save_current_session(win, flush_mode="async")
    assert ret == "sess-XYZ", f"返回值必须是交给后台 flush 的 session_id: {ret!r}"
    assert captured["consumed"] == "sess-XYZ", "flush_async 消费的 pending 必须与返回值一致"


def test_auto_save_stale_read_gap_regression():
    """缺口回归：方法内部新设 pending 后，「提前读字段」的旧写法拿不到值。

    锁死修订动机：常态关窗时 save timer 已消费旧 pending（调用前读=None），
    而 _auto_save_current_session 内部 update_session 又登记了新 pending 并
    交给 flush_async——旧写法跳过失效，返回值方案命中。
    """

    class _FakeHM:
        def __init__(self):
            self._pending_save_session_id = None
            self.flushed = []

        def update_session_by_id(self, sid, messages, **kwargs):
            self._pending_save_session_id = "sess-NEW"
            return True

        def flush_async(self):
            self.flushed.append(self._pending_save_session_id)
            self._pending_save_session_id = None

        def flush(self):
            pass

    class _FakeSM:
        def __init__(self, session):
            self._session = session

        def get_current_session(self):
            return self._session

    class _FakeWin:
        _session_has_history_to_save = OpenAIChatToolWindow._session_has_history_to_save
        _persistable_session_metadata = staticmethod(OpenAIChatToolWindow._persistable_session_metadata)
        _team_kwargs_for_session = OpenAIChatToolWindow._team_kwargs_for_session

        def __init__(self, hm):
            self._session_obj = types.SimpleNamespace(
                session_id="sess-NEW",
                messages=[{"role": "user", "content": "hi"}],
                is_temp=False,
                system_prompt="",
                compaction_state={},
                compaction_cache={},
            )
            self.session_manager = _FakeSM(self._session_obj)
            self.history_manager = hm
            self._session_dirty = True
            self._team_run_id = ""
            self._current_session_id = "sess-NEW"
            self._current_project = "默认项目"
            self._last_known_worktree = ""
            self._current_provider_name = ""
            self._valid_configs = {}

    hm = _FakeHM()
    win = _FakeWin(hm)
    win._get_current_worktree_path = lambda: ""
    win._api_usage_kwargs = lambda s: {}
    win._get_team_members_snapshot_json = lambda: "[]"
    win._resolve_session_project_fallback = lambda *a, **k: ""
    win._notify_history_data_changed = lambda: None
    hm.find_index_by_session_id = lambda sid: 0
    hm.get_current_title = lambda idx: "t"

    # 旧写法时序：调用前读字段（save timer 已消费 → None）
    stale_read = hm._pending_save_session_id
    ret = OpenAIChatToolWindow._auto_save_current_session(win, flush_mode="async")
    assert stale_read is None, "常态关窗调用前读必为 None（缺口前提）"
    assert hm.flushed == ["sess-NEW"], "内部新设的 pending 被 flush_async 消费"
    assert ret == "sess-NEW" and ret != stale_read, (
        "返回值必须命中新 pending（旧写法拿不到 → 本用例防倒退）"
    )


def test_pending_skip_semantics(qapp):
    """行为语义：与 closeEvent 内联循环同构的释放序列，pending 命中的会话不被释放。

    注：循环逻辑内联在 closeEvent 中无法单独调用，此处以同构循环 + fake 对象
    验证语义；源码结构（先读后调 + 跳过分支）由 test_close_event_pending_skip_structure 保证。
    """
    released = []

    class _FakeHM:
        _pending_save_session_id = "sess-B"

        def remove_session(self, sid, release_messages_only=True):
            released.append(sid)

    class _S:
        def __init__(self, sid):
            self.session_id = sid

    hm = _FakeHM()
    sessions = [_S("sess-A"), _S("sess-B"), _S("sess-C")]
    # 与 closeEvent 相同的读取时机：flush 前（此处以 flush 前读取模拟）
    pending_flush = getattr(hm, "_pending_save_session_id", None)
    # flush_async 主线程段行为：清空 pending（不改变已捕获值）
    hm._pending_save_session_id = None
    for _s in sessions:
        _sid = getattr(_s, "session_id", None)
        if not _sid or not hm:
            continue
        if pending_flush and _sid == pending_flush:
            continue
        hm.remove_session(_sid, release_messages_only=True)
    assert released == ["sess-A", "sess-C"], "pending 会话必须被跳过"
