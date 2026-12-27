"""可靠注入与并发消息边界回归。"""

import queue
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from plugins.foundation.infra.dispatch import Worker


def _worker():
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker").OpenAIChatWorker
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
    from plugins.conversation_engine.core.engines.ui.engine import _PreSendWorker

    hook_manager = MagicMock()
    session = MagicMock()
    session.session_id = "session-1"
    adapter = MagicMock()
    adapter.build_messages.return_value = []
    worker = _PreSendWorker(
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
