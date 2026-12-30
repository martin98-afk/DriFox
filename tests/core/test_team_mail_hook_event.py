# -*- coding: utf-8 -*-
"""团队任务邮件 _hook_event 打标与首问预览跳过测试（子任务 #A）

覆盖两个修复维度：
- R1 源头打标：非流式任务邮件（_process_team_task → _on_send_clicked）以
  hook_event="TeamMail" 写入 session.messages（带 _hook_event 字段）
- R3 防御：get_team_first_question 跳过 "📨 **来自" 前缀（兼容未打标旧记录）
  与 _hook_event 标记（含 TeamMail 场景）两种邮件，取真实用户首问

数据层会话通过 store.save_session 直写 SQLite（绕开 HistoryManager.save_session
内部 consolidate_messages id 复用缓存，避免跨测试脏命中）。
"""

import pytest

from plugins.session_storage.store.session_store import SessionStore


@pytest.fixture
def store(tmp_path):
    """用临时目录构造全新 SessionStore（重置单例，避免污染真实数据库）。"""
    SessionStore._instance = None
    s = SessionStore(str(tmp_path))
    assert s.is_initialized, "SessionStore 应初始化成功"
    yield s
    try:
        s.close()
    except Exception:
        pass
    SessionStore._instance = None
    from plugins.session_storage.utils.db_manager import DatabaseManager

    try:
        DatabaseManager._instance = None
    except Exception:
        pass


@pytest.fixture
def hm(store, tmp_path, monkeypatch):
    """构造 HistoryManager，归档目录重定向到临时目录避免污染真实数据。"""
    from plugins.session_storage.utils.history_manager import HistoryManager

    monkeypatch.setattr("plugins.conversation_engine.core.conversation.backend.get_session_storage", lambda: store)
    manager = HistoryManager()
    manager.archive_dir = tmp_path / "archived"
    manager.archive_dir.mkdir(parents=True, exist_ok=True)
    yield manager
    manager.flush()


def _full_session(
    session_id: str,
    title: str,
    messages: list,
    team_run_id: str = "",
    team_name: str = "",
    agent_name: str = "",
) -> dict:
    """构造可直写 SQLite 的完整会话记录（messages 由调用方自定义）。"""
    last_ts = messages[-1].get("timestamp", "") if messages else ""
    return {
        "session_id": session_id,
        "title": title,
        "project": "默认项目",
        "messages": messages,
        "system_prompt": "",
        "compaction_state": {},
        "compaction_cache": {},
        "message_count": len(messages),
        "user_edited_title": False,
        "worktree_path": "",
        "preview": messages[0].get("content", "") if messages else "",
        "context_usage": 0,
        "team_run_id": team_run_id,
        "team_name": team_name,
        "agent_name": agent_name,
        "last_time": last_ts,
    }


def _light(
    session_id: str, title: str, last_time: str, team_run_id: str = "", team_name: str = "", agent_name: str = ""
) -> dict:
    """构造内存轻量记录（与 _to_lightweight_entry 字段结构一致）。"""
    return {
        "session_id": session_id,
        "saved_at": last_time,
        "title": title,
        "project": "默认项目",
        "last_time": last_time,
        "message_count": 1,
        "preview": "",
        "user_edited_title": False,
        "worktree_path": "",
        "team_run_id": team_run_id,
        "team_name": team_name,
        "agent_name": agent_name,
    }


def _seed(hm, sessions: list, lights: list):
    """写入 SQLite 并注入内存轻量记录，_history_loaded 置 True 避免懒加载覆盖。"""
    for s in sessions:
        hm._session_store.save_session(s)
    hm._history_loaded = True
    hm._history_sessions = list(lights)
    hm._cache_dirty = True


def _mail_msg(ts: str, body: str = "请完成登录功能", sender: str = "leader@w0", **extra) -> dict:
    """构造任务邮件消息（默认无 _hook_event，模拟未打标旧记录）。"""
    msg = {
        "role": "user",
        "content": f"📨 **来自 [{sender}] 的任务邮件：**\n\n{body}",
        "timestamp": ts,
    }
    msg.update(extra)
    return msg


# ═══════════════════════════════════════════════════════════════
# R1 源头打标：add_user_message 支持 _hook_event 字段
# ═══════════════════════════════════════════════════════════════


class TestAddUserMessageHookEvent:
    """ChatSession.add_user_message 支持 _hook_event 写入（None 时不写）。"""

    def test_with_hook_event_writes_field(self):
        """传 _hook_event="TeamMail" → 消息带 _hook_event 字段。"""
        from plugins.conversation_engine.core.conversation.chat_session import ChatSession

        s = ChatSession()
        s.add_user_message("你好", _hook_event="TeamMail")
        assert s.messages[-1]["_hook_event"] == "TeamMail"
        assert s.messages[-1]["role"] == "user"
        assert s.messages[-1]["content"] == "你好"

    def test_without_hook_event_no_field(self):
        """不传 _hook_event → 消息不带该字段（历史行为不变）。"""
        from plugins.conversation_engine.core.conversation.chat_session import ChatSession

        s = ChatSession()
        s.add_user_message("你好")
        assert "_hook_event" not in s.messages[-1]

    def test_with_params_and_hook_event(self):
        """params 与 _hook_event 可共存，互不影响。"""
        from plugins.conversation_engine.core.conversation.chat_session import ChatSession

        s = ChatSession()
        s.add_user_message("你好", params={"a": 1}, _hook_event="TeamMail")
        assert s.messages[-1]["params"] == {"a": 1}
        assert s.messages[-1]["_hook_event"] == "TeamMail"


# ═══════════════════════════════════════════════════════════════
# R1 源头打标：非流式任务邮件走 _on_send_clicked(hook_event="TeamMail")
# ═══════════════════════════════════════════════════════════════


class TestProcessTeamTaskHookEvent:
    """_process_team_task 非流式路径以 hook_event="TeamMail" 调用 _on_send_clicked。"""

    def test_non_stream_mail_passes_hook_event(self):
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._window_id = "w1"
        win._get_team_manager.return_value = MagicMock()
        mail = {"id": "m1", "body": "请完成登录功能", "from_agent": "leader", "from_window": "w0"}

        OpenAIChatToolWindow._process_team_task(win, mail)

        win._on_send_clicked.assert_called_once()
        args, kwargs = win._on_send_clicked.call_args
        assert kwargs.get("hook_event") == "TeamMail", "非流式任务邮件必须带 hook_event='TeamMail'"
        assert "📨 **来自 [leader@w0] 的任务邮件：**" in args[0]
        assert "请完成登录功能" in args[0]

    def test_preset_question_no_hook_event(self):
        """预设问题路径不传 hook_event（None）→ 行为不变。"""
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        OpenAIChatToolWindow.send_preset_question(win, "你好")
        win._on_send_clicked.assert_called_once()
        _args, kwargs = win._on_send_clicked.call_args
        assert kwargs.get("hook_event") is None
        assert kwargs.get("user_text") == "你好"

    def test_background_member_mail_passes_engine_hook_event(self, monkeypatch):
        """会话化：后台成员走 send_to_session 时必须传引擎认的 _hook_event。

        send_to_session 的 **extra 原样进 engine.send_message，而引擎 pop 的是
        _hook_event；传 hook_event 会被静默忽略 → _mail_was_responded 永假 →
        邮件回滚 pending 后立刻重跑（死循环）。
        """
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        captured = {}

        def _fake_send(sid, content, **kwargs):
            captured.update(sid=sid, content=content, kwargs=kwargs)
            return "req-1"

        tm = MagicMock()
        win = SimpleNamespace(
            _window_id="w1",
            _current_session_id="leader-sid",
            _team_mail_ctx={},
            backend=SimpleNamespace(send_to_session=_fake_send),
        )
        win._get_team_manager = lambda: tm
        mail = {"id": "m1", "body": "请完成登录功能", "from_agent": "leader", "from_window": "w0"}

        from PyQt5.QtCore import QTimer

        win._team_processing_sessions = {"member-sid"}
        win.backend.session_snapshot = lambda sid: {"queued": 1}
        win._delayed_team_mail_lock_guard = OpenAIChatToolWindow._delayed_team_mail_lock_guard.__get__(win)
        callbacks = []
        monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callbacks.append(callback))
        OpenAIChatToolWindow._process_team_task(win, mail, "member-sid")
        assert len(callbacks) == 1
        callbacks.pop()()
        assert "member-sid" in win._team_mail_ctx
        tm.mark_mail_pending.assert_not_called()

        assert captured["sid"] == "member-sid"
        assert captured["kwargs"].get("_hook_event") == "TeamMail", (
            f"后台成员邮件必须传引擎识别的 _hook_event，实际 {captured['kwargs']}"
        )
        assert "hook_event" not in captured["kwargs"], "不得再传引擎不识别的 hook_event 键"


class TestActionQueueBackgroundSendHookEvent:
    """动作队列定向后台会话：hook_event / ephemeral 必须随消息透传。"""

    def test_background_send_forwards_hook_event(self):
        from types import SimpleNamespace

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        captured = {}

        def _fake_send(sid, text, **kwargs):
            captured.update(sid=sid, text=text, kwargs=kwargs)
            return "rid-1"

        win = SimpleNamespace(
            backend=SimpleNamespace(send_to_session=_fake_send),
            _action_session_matches=lambda payload: False,
            _session_in_window=lambda sid: True,
        )
        payload = {
            "text": "⏰ 定时任务触发：检查进度",
            "expected_session_id": "member-sid",
            "hook_event": "SessionSend",
            "ephemeral": False,
        }
        OpenAIChatToolWindow._handle_action_send(win, payload)

        assert captured["sid"] == "member-sid"
        assert captured["kwargs"].get("_hook_event") == "SessionSend", (
            f"后台定向发送必须把 hook_event 转成 _hook_event，实际 {captured['kwargs']}"
        )
        assert captured["kwargs"].get("_ephemeral") is False


# ═══════════════════════════════════════════════════════════════
# R3 防御：get_team_first_question 跳过邮件内容
# ═══════════════════════════════════════════════════════════════


class TestFirstQuestionSkipsMail:
    """首问预览跳过任务邮件：兼容未打标（📨 前缀）与打标（_hook_event）两种场景。"""

    def test_skips_mail_without_hook_event(self, hm):
        """旧记录无 _hook_event 但以 '📨 **来自' 开头 → 跳过，取真实用户首问。"""
        _seed(
            hm,
            [
                _full_session(
                    "s1",
                    "a",
                    [
                        _mail_msg("2026-01-01 00:00:00", body="请完成登录功能"),
                        {"role": "user", "content": "团队目标是什么", "timestamp": "2026-01-01 00:00:01"},
                    ],
                    "run-1",
                    "dev",
                    "build",
                ),
                _full_session(
                    "s2",
                    "b",
                    [{"role": "user", "content": "hello", "timestamp": "2026-01-01 00:00:03"}],
                    "run-1",
                    "dev",
                    "plan",
                ),
            ],
            [
                _light("s1", "a", "2026-01-01 00:00:01", "run-1", "dev", "build"),
                _light("s2", "b", "2026-01-01 00:00:03", "run-1", "dev", "plan"),
            ],
        )

        assert hm.get_team_first_question("run-1") == "团队目标是什么"

    def test_skips_mail_with_hook_event(self, hm):
        """打标场景：邮件带 _hook_event='TeamMail' → 跳过（与 R1 新写入路径一致）。"""
        _seed(
            hm,
            [
                _full_session(
                    "s1",
                    "a",
                    [
                        _mail_msg("2026-01-01 00:00:00", body="请完成登录功能", _hook_event="TeamMail"),
                        {"role": "user", "content": "真实首问", "timestamp": "2026-01-01 00:00:01"},
                    ],
                    "run-1",
                    "dev",
                    "build",
                ),
                _full_session(
                    "s2",
                    "b",
                    [{"role": "user", "content": "hello", "timestamp": "2026-01-01 00:00:03"}],
                    "run-1",
                    "dev",
                    "plan",
                ),
            ],
            [
                _light("s1", "a", "2026-01-01 00:00:01", "run-1", "dev", "build"),
                _light("s2", "b", "2026-01-01 00:00:03", "run-1", "dev", "plan"),
            ],
        )

        assert hm.get_team_first_question("run-1") == "真实首问"

    def test_mail_only_session_returns_empty(self, hm):
        """会话只有邮件消息（无真实用户消息）→ 首问为空串。"""
        _seed(
            hm,
            [
                _full_session(
                    "s1",
                    "a",
                    [
                        _mail_msg("2026-01-01 00:00:00", body="请完成登录功能"),
                        _mail_msg("2026-01-01 00:00:01", body="请继续", sender="plan@w2"),
                    ],
                    "run-1",
                    "dev",
                    "build",
                ),
            ],
            [
                _light("s1", "a", "2026-01-01 00:00:01", "run-1", "dev", "build"),
            ],
        )

        assert hm.get_team_first_question("run-1") == ""


class TestBuildSessionRecordTitleSkipsMail:
    """S-2：_build_session_record 生成 title 时跳过未打标任务邮件（📨 前缀）。

    与 get_team_first_question 的 R3 防御对齐：旧数据无 _hook_event 的
    邮件文本不污染会话 title。
    """

    def test_title_skips_mail_without_hook_event(self, hm):
        """邮件在前、真实用户消息在后 → title 取真实首问。"""
        record = hm._build_session_record(
            merged_messages=[
                {
                    "role": "user",
                    "content": "📨 **来自 [leader@w0] 的任务邮件：**\n\n请完成登录功能",
                    "timestamp": "2026-01-01 00:00:00",
                },
                {"role": "user", "content": "真实首问：实现登录", "timestamp": "2026-01-01 00:00:01"},
            ],
        )
        assert record["title"] == "真实首问：实现登录"

    def test_title_mail_with_hook_event_skipped(self, hm):
        """邮件带 _hook_event='TeamMail' → 跳过（原有 _hook_event 逻辑）。"""
        record = hm._build_session_record(
            merged_messages=[
                {
                    "role": "user",
                    "content": "📨 **来自 [leader@w0] 的任务邮件：**\n\n请完成登录功能",
                    "timestamp": "2026-01-01 00:00:00",
                    "_hook_event": "TeamMail",
                },
                {"role": "user", "content": "真实首问：实现登录", "timestamp": "2026-01-01 00:00:01"},
            ],
        )
        assert record["title"] == "真实首问：实现登录"

    def test_title_mail_only_falls_back(self, hm):
        """只有邮件消息 → title 回落 '新对话'。"""
        record = hm._build_session_record(
            merged_messages=[
                {
                    "role": "user",
                    "content": "📨 **来自 [leader@w0] 的任务邮件：**\n\n请完成登录功能",
                    "timestamp": "2026-01-01 00:00:00",
                },
            ],
        )
        assert record["title"] == "新对话"


class TestPreSendWorkerHookEventPassthrough:
    """S-3：engine 透传链路 —— InputPreparation 打标写入 session。

    验证 worker 内部 `if self._hook_event:` 分支：
    - hook_event='TeamMail' → session.add_user_message 收到 _hook_event
    - hook_event=None → 不写 _hook_event 字段（历史行为不变）
    """

    @staticmethod
    def _make_worker(hook_event):
        from unittest.mock import MagicMock

        from plugins.conversation_engine.core.engines.ui.engine import InputPreparation

        return InputPreparation(
            hook_mgr=None, session=MagicMock(), user_text="你好", content_to_store="你好",
            user_prompt_ctx=None, pre_user_ctx=None, post_user_ctx=None, llm_config={},
            adapter=MagicMock(), current_agent=None, window_workdir=".", agent_manager=MagicMock(),
            tool_executor=MagicMock(), hook_event=hook_event,
        )

    def test_run_passes_hook_event_to_add_user_message(self):
        """hook_event='TeamMail' → add_user_message 收到 _hook_event 字段。"""
        from unittest.mock import patch

        worker = self._make_worker("TeamMail")
        with patch("plugins.tool_runtime.toolkit.get_builtin_tools_schema", return_value=[]):
            worker.run()
        worker._session.add_user_message.assert_called_once_with(content="你好", _hook_event="TeamMail")

    def test_run_without_hook_event_omits_field(self):
        """hook_event=None → add_user_message 不写 _hook_event（历史行为不变）。"""
        from unittest.mock import patch

        worker = self._make_worker(None)
        with patch("plugins.tool_runtime.toolkit.get_builtin_tools_schema", return_value=[]):
            worker.run()
        worker._session.add_user_message.assert_called_once_with(content="你好")
