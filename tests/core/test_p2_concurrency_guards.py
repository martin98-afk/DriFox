# -*- coding: utf-8 -*-
"""P2 并发守卫回归：
- ensure_session_runner 并发 get-or-create 只建一个 runner/引擎；
- _handle_runner_event 终态事件带 worker 消息快照时先合并再落盘；
- _ui_target_engine 按 UI 绑定会话 runner 引擎定向；
- 子代理管理器 _default_session_id 优先窗口当前会话。
"""
from __future__ import annotations

import threading
from types import SimpleNamespace


def _make_backend_with_session():
    from plugins.conversation_engine.core.conversation.backend import ChatBackend
    from plugins.conversation_engine.core.conversation.chat_session import SessionManager

    b = ChatBackend(window_id="p2-test")
    sm = SessionManager()
    b._session_manager = sm
    s = sm.create_new_session()
    return b, s


def test_ensure_session_runner_is_thread_safe_single_instance():
    b, s = _make_backend_with_session()
    created = []

    def factory(session):
        created.append(session.session_id)
        return SimpleNamespace(session=session)

    b._session_engine_factory = factory
    sid = s.session_id
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(b.ensure_session_runner(sid))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(created) == 1, "并发 get-or-create 只能建一个引擎（防孤儿引擎/回调覆盖）"
    assert all(r is results[0] for r in results)
    assert b._session_runners[sid] is results[0]
    # 清理单例服务里的运行时
    try:
        from plugins.conversation_engine.core.conversation.service import ConversationService

        ConversationService.get_instance().forget_session(sid)
    except Exception:
        pass


def test_runner_event_terminal_merges_worker_snapshot():
    b, s = _make_backend_with_session()
    sid = s.session_id
    b._ui_session_id = "some-other-session"  # 非当前 UI 会话（走无头收尾分支）
    b._session_runners[sid] = SimpleNamespace(session=s)
    b._history_manager = None  # 不落盘，只验证内存合并

    snapshot = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "最终回复"},
    ]
    b._handle_runner_event(sid, "stream_finished", (snapshot,))

    msgs = list(s.messages or [])
    assert any(m.get("role") == "assistant" and m.get("content") == "最终回复" for m in msgs), (
        "终态事件带 worker 快照时须先合并，不能把最后回复丢掉"
    )


def test_ui_target_engine_prefers_bound_session_runner():
    b, s = _make_backend_with_session()
    eng_runner, eng_chat = object(), object()
    b._ui_session_id = "sid-x"
    b._session_runners["sid-x"] = SimpleNamespace(engine=eng_runner)
    b._chat_engine = eng_chat
    assert b._ui_target_engine() is eng_runner

    b._session_runners.pop("sid-x")
    assert b._ui_target_engine() is eng_chat


def test_manager_default_session_id_prefers_active_session():
    import importlib.util
    from pathlib import Path

    p = Path(__file__).resolve().parents[2] / "plugins" / "system-subagent" / "manager.py"
    spec = importlib.util.spec_from_file_location("test_p2_default_sid_manager", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mgr = mod.SubAgentManager(agent_manager=None, tool_executor=None, get_llm_config=lambda: {})

    mgr._active_session_id = lambda: "sess-cur"
    assert mgr._default_session_id() == "sess-cur"

    mgr._active_session_id = None
    mgr._current_session_id = "sess-fallback"
    assert mgr._default_session_id() == "sess-fallback"
