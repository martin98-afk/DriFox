# -*- coding: utf-8 -*-
"""F1 回归测试：W1 异步化波及的 hook 语义修复

覆盖：
1. W1-C1：engine.py PostAssistantMessage 调用必须显式 trigger_async=False
   （异步会让 command hook 输出经 _hook_message_queue 注入 LLM 对话，
    而旧行为是同步执行、输出仅在返回值中 → 静默丢弃）
2. W1-R2：异步回补注入前校验 session_id，会话切换后输出被丢弃
   （hook_manager 事件名编码 session_id + backend 解析校验）
"""

import ast
import textwrap
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parent.parent.parent / "plugins"


def _read_src(rel: str) -> str:
    return (SRC_ROOT / rel).read_text(encoding="utf-8")


# ──────────────────────────────────────────────
# W1-C1：PostAssistantMessage 显式同步
# ──────────────────────────────────────────────


def test_engine_post_assistant_message_trigger_async_false():
    """engine.py PostAssistantMessage 必须显式 trigger_async=False。

    回归来源：W1 给 trigger_event 默认 trigger_async=True 后，engine.py:803
    未显式传参 → command hook 走后台异步 → 完成回调 `__async__:PostAssistantMessage`
    → on_hook_finished 不匹配 _PRE_DIALOG_EVENTS → 入 _hook_message_queue
    → model_exchange._inject_pending_hook_messages 无事件名过滤 → 注入 LLM。
    旧行为：同步执行、输出只在返回值（engine 不消费）→ 不注入。
    """
    src = _read_src("hook_dispatch/conversation_hooks.py")
    # 直接检查原始源码（比 ast.unparse 更可靠，避免引号规范化干扰）
    method_src = src[src.index("def _assistant_hook") :]
    # 截取到方法体结束（下一个顶层 def 或类）
    end = method_src.find("\n    def ", 10)
    if end > 0:
        method_src = method_src[:end]
    assert "PostAssistantMessage" in method_src, "方法内应触发 PostAssistantMessage"
    assert "trigger_async=False" in method_src, (
        "PostAssistantMessage 必须显式 trigger_async=False："
        "否则 W1 默认 True 会把 command hook 输出注入 LLM 对话（C1 阻塞回归）"
    )


# ──────────────────────────────────────────────
# W1-R2：异步回补注入的 session_id 校验
# ──────────────────────────────────────────────


def test_hook_manager_async_event_encodes_session_id():
    """hook_manager 异步事件名必须编码触发时的 session_id。

    格式 `__async__:<event>:<sid>`，供 backend 回补注入前校验。
    """
    src = _read_src("hook_dispatch/core/hooks/hook_manager.py")
    lines = src.splitlines()
    tree = ast.parse(src)
    # 用 AST 拿 _execute_hook 的精确行号范围，再对原始源码切片
    target = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_execute_hook":
            target = node
            break
    assert target is not None, "未找到 _execute_hook"
    method_src = "\n".join(lines[target.lineno - 1 : target.end_lineno])
    assert "async_event" in method_src, "异步路径必须构造 async_event"
    assert "__async__:" in method_src, "异步事件名必须带 __async__ 前缀"
    assert "session_id" in method_src, "异步事件名必须编码触发时的 session_id（F1/W1-R2）"


def test_backend_on_hook_finished_parses_and_checks_session_id(monkeypatch, qapp):
    """后台回调只能投递给触发时的会话，不能污染后来绑定的窗口。"""
    from unittest.mock import Mock

    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.hook_dispatch.core.hooks.hook_manager import HookManager

    class CallbackReady(Exception):
        pass

    # 取真实入口登记的闭包，在启动延迟任务前停止。测试不创建额外聊天引擎。
    capture = Mock(side_effect=CallbackReady)
    monkeypatch.setattr(HookManager, "set_on_finished_callback", capture)
    backend = ChatBackend(window_id="hook-routing-test")
    with pytest.raises(CallbackReady):
        backend.initialize(lambda: {})
    finish = capture.call_args.args[0]
    source, current = _make_session("session-a"), _make_session("session-b")
    backend._ui_session_id = current.session_id
    persist = Mock()
    monkeypatch.setattr(backend, "_persist_runner_session", persist)
    monkeypatch.setattr(backend, "get_current_session", lambda: current)
    # 模拟解析到错误会话，必须再次核对 id 并丢弃。
    monkeypatch.setattr(backend, "_session_by_id", lambda sid: current)
    finish("__async__:SessionStart:session-a", "stale", True)
    assert source.messages == current.messages == []
    persist.assert_not_called()
    monkeypatch.setattr(backend, "_session_by_id", lambda sid: source if sid == "session-a" else None)
    finish("__async__:SessionStart:session-a", "accepted", True)
    assert len(source.messages) == 1 and source.messages[0]["_hook_event"] == "SessionStart"
    assert current.messages == []
    persist.assert_called_once_with(source, asynchronous=True)
    backend.cleanup()


@pytest.mark.parametrize("foreground", [False, True])
def test_session_start_does_not_create_empty_project_history(monkeypatch, qapp, tmp_path, foreground):
    from types import SimpleNamespace

    from plugins.hook_dispatch.core.hooks.hook_manager import HookManager
    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager
    from plugins.storage_backend.utils.history_manager import HistoryManager

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_SESSION_SQLITE", "0")
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    backend = ChatBackend(window_id="late-project-hooks")
    store = SessionStore(str(tmp_path))
    try:
        history = HistoryManager()
        history._session_store = store
        history._use_sqlite = True
        backend._history_manager = history
        callbacks = []

        class CallbackReady(Exception):
            pass

        def capture(_, callback):
            callbacks.append(callback)
            raise CallbackReady

        monkeypatch.setattr(HookManager, "set_on_finished_callback", capture)
        with pytest.raises(CallbackReady):
            backend.initialize(lambda: {})
        finish = callbacks[0]
        drafts = [_make_session(f"draft-{i}") for i in range(3)]
        started, registered = _make_session("started"), _make_session("registered")
        started.add_user_message("第一条问题")
        assert history.save_session([], session_id=registered.session_id, project="团队项目", allow_empty=True)
        sessions = {s.session_id: s for s in [*drafts, started, registered]}
        monkeypatch.setattr(backend, "_session_by_id", sessions.get)
        monkeypatch.setattr(backend, "get_current_session", lambda: sessions.get(backend._ui_session_id))
        for i, session in enumerate(sessions.values()):
            session.originating_project = f"项目-{i}"
            sid = session.session_id
            backend._ui_session_id = sid if foreground else f"next-project-{i}"
            finish(f"__async__:SessionStart:{sid}", "启动上下文", True)
            if foreground:
                backend._session_runners[sid] = SimpleNamespace(session=session)
                backend._ui_callbacks_wrapped["messages_updated"] = lambda *_: None
                bridge = backend._make_service_bridge("messages_updated", sid)
                backend._chat_engine = SimpleNamespace(_emit=lambda name, messages: bridge(messages))
                try:
                    backend._on_hook_messages_changed()
                finally:
                    backend._chat_engine = None
                    backend._session_runners.pop(sid)

        with backend._runner_persist_condition:
            assert backend._runner_persist_condition.wait_for(lambda: not backend._runner_persist_worker_running, 5)
        assert history.flush_for_exit()
        assert all(session.messages[0]["_hook_event"] == "SessionStart" for session in drafts)
        assert {row["session_id"] for row in history.get_history_list()} == {"started", "registered"}
        for sid in ("started", "registered"):
            assert store.session_repo.get(sid, full=True)["messages"][-1]["_hook_event"] == "SessionStart"
    finally:
        backend.cleanup()
        store.close()


# ──────────────────────────────────────────────
# 行为级：on_hook_finished 校验逻辑（独立模拟）
# ──────────────────────────────────────────────

from plugins.session_backend.core.conversation.backend import _inject_hook_to_session# noqa: E402
from plugins.session_backend.core.conversation.chat_session import ChatSession# noqa: E402


def _make_session(sid: str) -> ChatSession:
    s = ChatSession()
    s.session_id = sid
    return s


def test_async_inject_skips_wrong_session():
    """行为模拟：异步 hook 输出不应注入到切换后的 session。"""
    session_a = _make_session("sid-A")
    session_b = _make_session("sid-B")

    # 模拟 backend 校验逻辑：触发时为 sid-A，当前已切到 sid-B → 不注入
    async_session_id = "sid-A"
    current = session_b
    if current is not None and (not async_session_id or current.session_id == async_session_id):
        _inject_hook_to_session(current, "SessionStart", "output", "")
    assert len(session_b.messages) == 0, "会话切换后不得注入到错误 session"
    assert len(session_a.messages) == 0


def test_async_inject_accepts_matching_session():
    """行为模拟：当前 session 与触发时一致 → 正常注入。"""
    session_a = _make_session("sid-A")
    async_session_id = "sid-A"
    current = session_a
    if current is not None and (not async_session_id or current.session_id == async_session_id):
        _inject_hook_to_session(current, "SessionStart", "output", "")
    assert len(session_a.messages) == 1, "session 一致时应注入 hook 输出"
    assert session_a.messages[0]["_hook_event"] == "SessionStart"


def test_async_inject_accepts_no_sid_backward_compat():
    """行为模拟：事件名未携带 session_id（旧格式兼容）→ 允许注入当前 session。"""
    session_a = _make_session("sid-A")
    async_session_id = ""
    current = session_a
    if current is not None and (not async_session_id or current.session_id == async_session_id):
        _inject_hook_to_session(current, "SessionStart", "output", "")
    assert len(session_a.messages) == 1, "无 session_id 时保持向后兼容注入"
