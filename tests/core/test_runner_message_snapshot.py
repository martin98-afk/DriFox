"""异步保存快照要隔离修改，并保留插件对象自己的复制行为。"""

import copy
from collections import defaultdict
from types import SimpleNamespace
from typing import cast

from plugins.conversation_engine.core.conversation.backend import ChatBackend


def _enqueue(messages):
    captured = []
    backend = SimpleNamespace(
        _history_manager=SimpleNamespace(writes_message_log=True),
        get_session_project=lambda sid: "",
        _queue_runner_session_persist=lambda hm, snapshot, event: captured.append(snapshot),
    )
    session = SimpleNamespace(session_id="test", messages=messages)
    ChatBackend._persist_runner_session(cast(ChatBackend, backend), session, asynchronous=True)
    return captured[0]["messages"]


def test_snapshot_preserves_shared_payload_and_separates_later_writes():
    shared = {"text": "已完成", "scores": [True, None, 2, 0.75], "blob": bytearray(b"abc")}
    messages = [
        {"role": "user", "content": [shared], "extra": defaultdict(list, {1: shared})},
        {"role": "assistant", "params": (shared,), "tool_calls": [{"function": {"name": "read"}}]},
    ]
    expected = copy.deepcopy(messages)
    snapshot = _enqueue(messages)
    shared["blob"][0] = 0
    shared["scores"].clear()
    messages[1]["tool_calls"][0]["function"]["name"] = "write"
    assert snapshot == expected
    assert snapshot[0]["content"][0] is snapshot[1]["params"][0] is snapshot[0]["extra"][1]
    assert snapshot[0]["extra"].default_factory is list


def test_snapshot_keeps_cycles_and_calls_custom_copier_once():
    calls = []

    class Payload(dict):
        def __deepcopy__(self, memo):
            calls.append(1)
            return {"original": copy.deepcopy(self["parent"], memo)}

    message: dict[str, object] = {"role": "assistant", "content": "结果"}
    extra = Payload(parent=message)
    message["links"] = [extra, message]
    snapshot = _enqueue([message, {"extension": extra}])
    assert calls == [1]
    assert snapshot[0] is not message
    assert snapshot[0]["links"][1] is snapshot[0]
    assert snapshot[0]["links"][0] is snapshot[1]["extension"]
    assert snapshot[1]["extension"]["original"] is snapshot[0]
