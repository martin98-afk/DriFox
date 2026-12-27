"""离线回放插件登记、窗口订阅和会话快照合并。只对输出做断言。"""

import tracemalloc
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, action, setup=lambda: None):
    samples = []
    result = None
    for _ in range(13):
        setup()
        start = perf_counter_ns()
        result = action()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples[2:]):.3f}")
    return result


def test_workspace_pages(qapp):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    try:
        for i in range(500):
            registry.register_workspace_page("demo", str(i), f"页面 {i}", object, order_hint=i % 7)
        registry.register_workspace_page("other", "0", "替换", object, order_hint=0)
        pages = _measure("workspace-500", registry.get_workspace_pages)
        assert pages is not None
        assert [p.page_id for p in pages] == [str(i) for i in sorted(range(500), key=lambda i: i % 7)]
        assert pages[0].plugin_name == "other"
    finally:
        registry.reset()


def test_event_lifecycle():
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    class Listener:
        calls = 0

        def receive(self, payload):
            self.calls += 1

    listeners = [Listener() for _ in range(300)]
    bus = UIEventBus()

    def register():
        for listener in listeners:
            bus.subscribe("update", listener.receive, "demo")

    def retire():
        for listener in listeners:
            bus.unsubscribe("update", listener.receive)

    _measure("unsubscribe-300", retire, register)
    assert not bus.subscriptions()
    register()
    _measure("publish-300", lambda: bus.publish("update"))
    assert all(listener.calls == 13 for listener in listeners)
    _measure("publish-empty-10000", lambda: [bus.publish("absent") for _ in range(10000)])


@pytest.mark.parametrize("size", [0, 16384])
def test_merge_tool_history(size):
    from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages

    incoming = []
    current = []
    for i in range(500):
        user = {"role": "user", "_turn_id": str(i), "content": f"请读取 {i}"}
        call = {"role": "assistant", "tool_calls": [{"id": str(i), "function": {"name": "read"}}]}
        result = {"role": "tool", "tool_call_id": str(i), "content": str(i) + "x" * size}
        reply = {"role": "assistant", "content": f"答复 {i}"}
        incoming.extend((user, call, result, reply))
        current.extend((user.copy(), call.copy(), result.copy(), dict(reply, elapsed=i)))
    current.append({"role": "user", "content": "插话", "_turn_id": "extra"})

    def merge():
        return merge_worker_messages(incoming, current)

    assert _measure(f"merge-2000-tool-{size}", merge) == current
    tracemalloc.start()
    try:
        merge()
        print(f"merge-2000-tool-{size} peak_kib={tracemalloc.get_traced_memory()[1] / 1024:.1f}")
    finally:
        tracemalloc.stop()
