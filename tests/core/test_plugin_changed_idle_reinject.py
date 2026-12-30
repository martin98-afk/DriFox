# -*- coding: utf-8 -*-
"""验证：空闲期 PluginChanged 入队 → 下一次对话 worker.run() 第一轮补注入。

复现用户报告场景：
1. 无对话进行时插件变更 hook 触发，输出进 backend._hook_message_queue
2. 用户发起新对话 → 新 worker run()
3. 断言：PluginChanged 消息注入 API 缓存与 session messages
"""

import queue
from types import SimpleNamespace

import pytest

from tests.runtime_probe import drive,model_probe


def _make_worker(hook_queue):
    executor=SimpleNamespace(_backend=SimpleNamespace(_hook_message_queue=hook_queue))
    msgs=[{"role":"user","content":"你好"}]
    w=model_probe(msgs,msgs,{"模型名称":"gpt-4o"},session_id="sess_test",tool_resources=executor)
    def model(messages,**kwargs):
        w._seen_api_messages=list(w._api_messages_cache)
        w._response_chunks.append("好的")
        return False,False
    w._make_api_call=model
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

    drive(w)

    # 队列被消费
    assert hook_q.empty(), f"队列应被消费，剩余 {hook_q.qsize()} 条"
    # 注入进 session messages（持久化路径）
    session_msgs = w._owner._current_session_messages
    assert any("plugin-changed-hook" in str(m.get("content", "")) for m in session_msgs), (
        f"PluginChanged 消息应进 session messages，实际: {[m.get('content', '')[:50] for m in session_msgs]}"
    )
    # 注入进 API 缓存（LLM 请求路径）
    api_cache = w._seen_api_messages
    assert api_cache is not None and any(
        "plugin-changed-hook" in str(m.get("content", "")) for m in api_cache
    ), f"PluginChanged 消息应进 API 缓存，实际: {api_cache}"
