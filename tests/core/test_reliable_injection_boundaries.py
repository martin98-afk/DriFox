"""可靠注入与并发消息边界回归。"""

import queue
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from plugins.foundation.infra.dispatch import Worker


def _worker():
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.model_exchange").ModelExchange
    worker = worker_cls.__new__(worker_cls)
    Worker.__init__(worker)
    backend = SimpleNamespace(_hook_message_queue=queue.Queue(), _pre_tool_message_queue=queue.Queue(), _window_id=None)
    worker.tool_executor = SimpleNamespace(_backend=backend)
    worker.session_id = "session-1"
    worker._api_messages_cache = []
    worker._api_cache_calls = []
    worker._append_to_api_cache = lambda messages: worker._api_cache_calls.extend(messages)
    return worker


def test_pre_written_interject_is_not_appended_twice_and_pending_is_cleared():
    worker = _worker()
    live = [{"role": "user", "content": "原问题"}]
    session = [
        {"role": "user", "content": "原问题"},
        {"role": "user", "content": "插话", "_turn_id": "turn-1", "_interject_pending": True},
    ]
    worker._live_messages = live
    worker._live_session_messages = session
    worker._current_session_messages = session

    worker._append_injected_messages(
        [{"role": "user", "content": "插话", "_turn_id": "turn-1", "_interject_pending": True}],
        session,
    )

    assert [message["content"] for message in session] == ["原问题", "插话"]
    assert "_interject_pending" not in session[-1]
    assert [message["content"] for message in live] == ["原问题", "插话"]
    assert [message["content"] for message in worker._api_cache_calls] == ["插话"]


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
def test_worker_merge_keeps_stamped_hook_in_place_after_switch(event):
    from plugins.conversation_engine.core.conversation.message_content import normalize_message
    from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages

    hook = {"role": "user", "_hook_event": event, "content": "本轮改动"}
    reply = {"role": "assistant", "content": "已完成"}
    identity = {"name": "用户"}
    current = [normalize_message(dict(hook, _identity=identity))]
    # 前台补写身份后切走，后台 worker 快照仍是原始消息。连续提交不能把提醒追加到回复后。
    for _ in range(2):
        current = merge_worker_messages([hook, reply], current)
        assert current == [dict(hook, _identity=identity), reply]
    assert "_identity" not in hook


def test_worker_merge_retains_separate_identical_hook_occurrences():
    from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages

    hook = {"role": "user", "_hook_event": "PostToolUse", "content": "相同输出", "ts_ms": 100}
    first = dict(hook, _identity={"name": "用户"})
    second = dict(hook, ts_ms=101)
    reply = {"role": "assistant", "content": "已完成"}
    merged = merge_worker_messages([hook, hook.copy(), reply], [first, first.copy(), second])
    assert merged == [first, first, reply, second]


def test_two_identical_legacy_user_messages_survive_worker_merge():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    first = {"role": "user", "content": "重复输入"}
    second = {"role": "user", "content": "重复输入"}
    merged = OpenAIChatToolWindow._merge_worker_messages(
        [first, {"role": "assistant", "content": "第一条回复"}],
        [first, second],
    )

    assert [message["content"] for message in merged] == ["重复输入", "第一条回复", "重复输入"]


def test_late_user_message_without_id_is_kept_during_worker_merge():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    merged = OpenAIChatToolWindow._merge_worker_messages(
        [{"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "回复"}],
        [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "回复"},
            {"role": "user", "content": "并发输入"},
        ],
    )

    assert [message["content"] for message in merged] == ["旧问题", "回复", "并发输入"]


def test_reliable_delivery_skips_user_hooks():
    from plugins.conversation_engine.core.engines.ui.engine import InputPreparation

    hook_manager = MagicMock()
    session = MagicMock()
    session.session_id = "session-1"
    adapter = MagicMock()
    adapter.build_messages.return_value = []
    worker = InputPreparation(
        hook_mgr=hook_manager,
        session=session,
        user_text="子代理结果",
        content_to_store="子代理结果",
        user_prompt_ctx={"message": "子代理结果"},
        pre_user_ctx={"message": "子代理结果"},
        post_user_ctx={"message": "子代理结果"},
        llm_config={},
        adapter=adapter,
        current_agent=None,
        window_workdir=".",
        agent_manager=MagicMock(),
        tool_executor=MagicMock(),
        tools_provider=lambda _session_id: [],
        hook_event="SubAgentFinished",
        delivery_id="delivery-1",
        hook_injected=True,
    )

    with patch("plugins.tool_runtime.toolkit.get_builtin_tools_schema", return_value=[]):
        worker._do_hooks_and_build()

    hook_manager.trigger_event.assert_not_called()
    session.add_user_message.assert_called_once_with(
        content="子代理结果",
        _hook_event="SubAgentFinished",
        _delivery_id="delivery-1",
        _hook_injected=True,
    )


def test_injection_failure_restores_pre_written_message_state():
    worker = _worker()
    live = [{"role": "user", "content": "原问题"}]
    session = [
        {"role": "user", "content": "原问题"},
        {"role": "user", "content": "插话", "_turn_id": "turn-1", "_interject_pending": True},
    ]
    worker._live_messages = live
    worker._live_session_messages = session
    worker._current_session_messages = session

    def fail(_messages):
        raise RuntimeError("serialize failed")

    worker._append_to_api_cache = fail
    with pytest.raises(RuntimeError, match="serialize failed"):
        worker._append_injected_messages_transactional(
            [{"role": "user", "content": "插话", "_turn_id": "turn-1", "_interject_pending": True}],
            session,
        )

    assert [message["content"] for message in live] == ["原问题"]
    assert session[-1]["_interject_pending"] is True


def _mail(sid, event):
    return {
        "role": "user", "content": event, "_delivery_id": event, "_hook_injected": True,
        "_hook_event": "SubAgentMessage", "_delivery_session_id": sid,
        "_subagent_mail": {"kind": "report", "event_id": event, "body": event},
    }


def test_worker_built_after_mail_prewrite_sees_it_once_at_consumption_boundary():
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages

    worker = _worker()
    session = ChatSession()
    session.add_user_message("首条输入")
    msg = _mail(worker.session_id, "a")
    session.add_user_message(
        "a", _delivery_id="a", _hook_injected=True, _hook_event="SubAgentMessage",
        _subagent_mail={**msg["_subagent_mail"], "pending": True},
    )
    worker.tool_executor._backend._hook_message_queue.put(msg)
    worker._live_messages = list(session.get_context_messages())
    worker._live_session_messages = list(session.get_context_messages())
    assert len(worker._live_messages) == 1
    worker._inject_pending_hook_messages(worker._live_session_messages, include_team_mail=False)
    assert session.messages[-1]["_subagent_mail"]["pending"]
    assert [m["content"] for m in worker._live_messages] == ["首条输入", "a"]
    assert [m["content"] for m in worker._api_cache_calls] == ["a"]
    merged = merge_worker_messages(worker._live_session_messages, session.messages)
    assert not merged[-1]["_subagent_mail"].get("pending")
    session.set_messages(merged)
    assert [m["content"] for m in session.get_context_messages()] == ["首条输入", "a"]


def test_foreign_mail_never_disappears_even_during_another_workers_last_drain():
    first = _worker()
    second = _worker()
    second.session_id = "session-2"
    processed = []
    first_body, second_body = [], []

    def finish_second():
        processed.append(True)
        second._inject_pending_hook_messages(second_body, include_team_mail=False)

    class Interleaved(queue.Queue):
        def get_nowait(self):
            item = super().get_nowait()
            if not processed and item["_delivery_session_id"] == second.session_id:
                # A 刚取出 B 的第一条消息时，B 执行退出前最后一次排空。
                finish_second()
            return item

    q = Interleaved()
    first.tool_executor._backend._hook_message_queue = q
    second.tool_executor._backend._hook_message_queue = q
    for target, event in [(second, "b1"), (first, "a1"), (second, "b2"), (first, "a2")]:
        q.put(_mail(target.session_id, event))
    first._inject_pending_hook_messages(first_body, include_team_mail=False)
    if not processed:
        finish_second()
    assert [m["content"] for m in first_body] == ["a1", "a2"]
    assert [m["content"] for m in second_body] == ["b1", "b2"]
    assert q.empty() and q.unfinished_tasks == 0


def test_pretool_failure_preserves_routing_for_both_sessions(monkeypatch):
    worker = _worker()
    q = worker.tool_executor._backend._pre_tool_message_queue
    q.put(_mail(worker.session_id, "a"))
    q.put(_mail("session-2", "b"))
    monkeypatch.setattr(worker, "_append_to_api_cache", MagicMock(side_effect=RuntimeError("retry")))
    worker._inject_pending_pretool_messages([])
    assert q.unfinished_tasks == 2
    assert [(m["content"], m["_delivery_session_id"]) for m in q.queue] == [("a", "session-1"), ("b", "session-2")]


def test_parallel_session_workers_read_their_entire_mail_in_order():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    workers = [_worker() for _ in range(6)]
    start = Barrier(len(workers))
    shared = queue.Queue()
    for i, worker in enumerate(workers):
        worker.session_id = f"session-{i}"
        worker.tool_executor._backend._hook_message_queue = shared

    def consume(worker):
        body = []
        for n in range(16):
            for i in range(3):
                shared.put(_mail(worker.session_id, f"{worker.session_id}-{3 * n + i}"))
            start.wait(timeout=10)
            worker._inject_pending_hook_messages(body, include_team_mail=False)
        return body, worker._api_cache_calls

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        results = list(pool.map(consume, workers))
    for worker, (session, calls) in zip(workers, results):
        expected = [f"{worker.session_id}-{i}" for i in range(48)]
        assert [m["content"] for m in session] == expected
        assert [m["content"] for m in calls] == expected
    assert shared.empty() and shared.unfinished_tasks == 0
