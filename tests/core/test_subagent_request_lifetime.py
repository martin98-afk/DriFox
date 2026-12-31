"""子任务启动不应重复序列化历史，失败也要解除本轮发送缓存。"""

from types import SimpleNamespace

import pytest

from plugins.runtime_bridge.execution.delegation import SubAgentExecutor
from plugins.runtime_bridge.execution.runtime_child import run_child


@pytest.mark.parametrize("failed", [False, True])
def test_child_serializes_text_once_and_releases_it_on_completion(failed):
    def create_session(config, services):
        def start():
            reply = services.complete(config["messages"], [])
            services.emit({"type": "assistant", **reply})
            services.close("")

        return SimpleNamespace(start=start, dispose=lambda: None)

    task = SubAgentExecutor("child", "build", "offline", {}, None, max_iterations=1)
    task._runtime_driver = SimpleNamespace(create_session=create_session)
    history = [{"role": "user", "content": "问题"}]
    prepared = []
    revoked = []

    def serialize(rows):
        prepared.append(list(rows))
        return SimpleNamespace(messages=rows.copy())

    def request(rows, *args):
        assert task._api_messages_cache == rows
        if failed:
            raise RuntimeError("offline failure")
        return "完成", [], ""

    task._serialize_for_api = serialize
    task._make_api_call = request
    task._revoke_vision_after_send = revoked.append
    if failed:
        with pytest.raises(RuntimeError, match="offline failure"):
            run_child(task, history, [], {})
    else:
        assert run_child(task, history, [], {}) == "完成"
    assert prepared == [history]
    assert revoked == [history]
    assert task._api_messages_cache is None
    assert task._api_cache_has_vision_refs is None


@pytest.mark.parametrize("initial", [False, True, None])
def test_child_appending_vision_blocks_never_enables_text_only_shortcut(initial):
    task = SubAgentExecutor("child", "build", "offline", {}, None)
    task._serialize_for_api = lambda rows: SimpleNamespace(messages=rows.copy())
    task._api_messages_cache = []
    task._api_cache_has_vision_refs = initial
    rows = [
        {"role": "user", "content": "问题"},
        {"role": "user", "content": [{"type": "image_ref", "image_ref": {"file": "image.png"}}]},
    ]
    task._append_to_api_cache(rows)
    assert task._api_messages_cache == rows
    assert task._api_cache_has_vision_refs is (None if initial is None else True)
