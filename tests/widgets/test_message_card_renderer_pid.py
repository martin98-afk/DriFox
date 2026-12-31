"""消息卡流式收尾与会话持久化回归。"""

import inspect
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.services.session_actions import persist
from plugins.storage_backend.store import message_log
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager
from plugins.storage_backend.utils.history_manager import HistoryManager


def test_finish_streaming_clears_stream_text_acc(qapp):
    """finish_streaming 落定后流式原文缓冲必须清空（parts + acc 均不残留）。"""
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


@pytest.fixture
def history(monkeypatch, tmp_path):
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setenv("LLM_SESSION_SQLITE", "0")
    store = SessionStore(str(tmp_path))
    assert store.is_initialized
    manager = HistoryManager()
    manager._session_store = store
    manager._use_sqlite = True
    try:
        yield manager
    finally:
        manager.flush_for_exit()
        store.close()


@pytest.fixture
def deferred_history(history):
    """模拟没有 append_stream_part 的旧插件，保存仍写真实 SQLite。"""
    store = history._session_store

    class LegacyStore:
        save_session = Mock(wraps=store.save_session)

        def __getattr__(self, name):
            if name == "append_stream_part":
                raise AttributeError(name)
            return getattr(store, name)

    history._session_store = LegacyStore()
    assert not history.writes_message_log
    return history


def _window(history, sid):
    authoritative = ChatSession(messages=[{"role": "user", "content": "后端正文"}])
    view = ChatSession(messages=[{"role": "user", "content": "窗口旧内容"}])
    authoritative.session_id = view.session_id = sid

    class Backend:
        history_manager = history
        persist_session = persist

        def _session_by_id(self, session_id):
            return authoritative if session_id == sid else None

        def get_current_session(self):
            return authoritative

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win.backend = Backend()
    win.session_manager = SimpleNamespace(get_current_session=lambda: view)
    win.history_manager = history
    win._session_dirty = True
    win._current_session_id = sid
    win._current_project = "默认项目"
    win._last_known_worktree = ""
    win._notify_history_data_changed = lambda: None
    return win


def _assert_saved(win, sid):
    history = win.history_manager
    assert history._wait_inflight_saves(timeout=5.0)
    assert history._pending_save_session_id is None
    assert not win._session_dirty
    # 独立读连接只能看到已提交的内容，不能从历史缓存或写连接的事务内取数。
    with closing(sqlite3.connect(history._session_store._db_path)) as reader:
        raw = reader.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0]
        messages = message_log.read_messages(reader, sid, message_log.revision(raw), 0, full=True)
    assert [m["content"] for m in messages] == ["后端正文"]


def test_auto_save_returns_flushed_id_for_async(deferred_history):
    """首次保存返回后台实际写入的 session_id，供关窗循环跳过。"""
    win = _window(deferred_history, "sess-XYZ")
    ret = win._auto_save_current_session(flush_mode="async")
    assert ret == "sess-XYZ"
    _assert_saved(win, ret)
    save = deferred_history._session_store.save_session
    save.assert_called_once()
    assert save.call_args.args[0]["session_id"] == ret


def test_auto_save_stale_read_gap_regression(deferred_history):
    """旧 pending 已被定时器消费，关窗更新时不能错过新登记的 pending。"""
    history = deferred_history
    sid = "sess-NEW"
    assert history.save_session([{"role": "user", "content": "旧正文"}], session_id=sid)
    history.flush()
    save = history._session_store.save_session
    save.reset_mock()
    win = _window(history, sid)
    stale_read = history._pending_save_session_id
    assert stale_read is None
    ret = win._auto_save_current_session(flush_mode="async")
    assert ret == sid and ret != stale_read
    _assert_saved(win, sid)
    save.assert_called_once()
    assert save.call_args.args[0]["session_id"] == ret


def test_auto_save_message_log_commits_without_pending(history):
    """日志引擎已同步提交，关窗无需额外跳过会话。"""
    assert history.writes_message_log
    win = _window(history, "sess-log")
    assert win._auto_save_current_session(flush_mode="async") is None
    _assert_saved(win, "sess-log")


def test_pending_skip_semantics(history):
    """后台取走 pending 后，extra_skip 仍保护该会话，其他非活跃正文可释放。"""
    for sid in ("sess-A", "sess-B", "sess-C", "active"):
        assert history.save_session([{"role": "user", "content": sid}], session_id=sid)
    assert history._pending_save_session_id is None
    assert history.release_messages_except({"active"}, extra_skip={"sess-B"}) == 2
    released = {s["session_id"] for s in history._history_sessions if s.get("_messages_released") and not s["messages"]}
    assert released == {"sess-A", "sess-C"}
    assert history._history_by_id["sess-B"]["messages"][0]["content"] == "sess-B"
    assert history._history_by_id["active"]["messages"][0]["content"] == "active"
