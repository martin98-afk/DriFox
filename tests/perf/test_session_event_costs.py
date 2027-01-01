"""会话流、活动条和插件清理的独立开销。"""

import tracemalloc
from statistics import median
from timeit import repeat
from types import SimpleNamespace

import pytest

from drifox_zero.capabilities.injection import BoundResource
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.session_events import events as ev
from plugins.session_backend.core.conversation.service import ConversationService
from plugins.qt_frontend.widgets.activity_strip import ActivityStrip

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = repeat(run, number=1, repeat=9)
    print(f"{label} median_ms={median(samples[2:]) * 1000:.3f}")


def test_publish_chunks():
    service = ConversationService()
    received = []
    sub = service.subscribe("s", lambda sid, event: received.append(event["seq"]))
    payload = {"text": "片段"}

    def publish():
        received.clear()
        for _ in range(10000):
            service.publish("s", ev.STREAM_CHUNK, payload)
        assert len(received) == 10000 and received[-1] - received[0] == 9999
        assert service.activity("s") is None

    _measure("stream", publish)
    sub.unsubscribe()


def test_strip_lookup():
    # 首个后台任务入栏时，真实面板会自动选择第一行，活动条随即取消选中。
    panel = SimpleNamespace(active_index=0)
    panel.set_active_index = lambda index: setattr(panel, "active_index", index)
    strip = ActivityStrip(panel)
    ids = [str(i) for i in range(1000)]
    panel.add_tab = lambda **kw: int(kw["session_id"])
    strip._render = lambda *args: None
    for sid in ids:
        strip.apply(sid, SimpleNamespace(title=sid))
    assert panel.active_index == -1

    def lookup():
        assert [strip.index_of(sid) for sid in ids] == list(range(len(ids)))

    _measure("strip", lookup)


def test_subscription_turnover():
    registry = CapabilityRegistry()
    signal = object()
    slots = [object() for _ in range(1500)]

    def churn():
        for slot in slots:
            registry.track_subscription("p", signal, slot)
        for slot in slots:
            registry.forget_subscription("p", signal, slot)
        assert not registry._plugin_subs

    _measure("unsubscribe", churn)
    registry.clear()


def test_resource_memory():
    registry = CapabilityRegistry()
    ctx = SimpleNamespace(plugin="p", registry=registry, surface="ui", check_access=lambda: None)
    tracemalloc.start()
    try:
        for _ in range(4096):
            BoundResource(ctx, "window.events", str)
        print("resources_bytes", tracemalloc.get_traced_memory()[0])
    finally:
        tracemalloc.stop()
        registry.clear()
    assert not registry._effects
