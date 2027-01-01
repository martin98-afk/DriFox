# -*- coding: utf-8 -*-
"""验证：空闲期 PluginChanged 入队 → 下一次对话 worker.run() 第一轮补注入。

复现用户报告场景：
1. 无对话进行时插件变更 hook 触发，输出进 backend._hook_message_queue
2. 用户发起新对话 → 新 worker run()
3. 断言：PluginChanged 消息进入实际请求与 session messages
"""

import queue
from types import SimpleNamespace

from tests.runtime_probe import drive, model_probe


def _make_worker(hook_queue):
    executor = SimpleNamespace(_backend=SimpleNamespace(_hook_message_queue=hook_queue))
    msgs = [{"role": "user", "content": "你好"}]
    w = model_probe(msgs, msgs, {"模型名称": "gpt-4o"}, session_id="sess_test", tool_resources=executor)

    def model(messages, use_cache=True):
        assert use_cache is False
        w._seen_api_messages = w._serialize_for_api(messages).messages
        w._response_chunks.append("好的")
        return False, False

    w._make_api_call = model
    return w


def test_idle_plugin_changed_injected_next_conversation():
    """空闲时入队的 PluginChanged 消息 → 下次对话 run() 第一轮注入。"""
    hook_q = queue.Queue()
    hook_q.put(
        {
            "role": "user",
            "content": "<system-reminder><plugin-changed-hook>插件 X 已更新</plugin-changed-hook></system-reminder>",
            "_hook_event": "PluginChanged",
        }
    )
    w = _make_worker(hook_q)

    errors = []
    w._owner.error_occurred.connect(errors.append, mode="direct")
    drive(w)
    assert not errors

    # 队列被消费
    assert hook_q.empty(), f"队列应被消费，剩余 {hook_q.qsize()} 条"
    # 注入进 session messages（持久化路径）
    session_msgs = w._owner._current_session_messages
    # 历史和模型输入都只能投递一次，还要保留本轮用户原文。
    for messages in (session_msgs, w._seen_api_messages):
        assert sum("plugin-changed-hook" in str(m.get("content", "")) for m in messages) == 1
        assert any(m.get("content") == "你好" for m in messages)
