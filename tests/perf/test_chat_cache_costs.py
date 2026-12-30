"""离屏测量插件资源检查、聊天模板与工具循环检测。"""

import json
from statistics import median
from timeit import repeat

import pytest

pytestmark = pytest.mark.perf


def test_chat_cache_costs(tmp_path, monkeypatch):
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.card_viewers import _fence_assets_for_skeleton

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    registry._plugin_paths["bench"] = str(tmp_path)
    for i in range(12):
        name = f"render{i}.js"
        (tmp_path / name).touch()
        registry.register_fence_renderer("bench", f"chart{i}", lambda c, ctx: "", assets={"js": name})
    assert len(_fence_assets_for_skeleton()[2]) == 12
    messages = []
    for i in range(3):
        args = json.dumps({"text": "a" * 65536, "index": i})
        call = {"function": {"name": "write", "arguments": args}}
        messages.append({"role": "assistant", "tool_calls": [call]})

    def detect():
        return OpenAIChatWorker._detect_repetitive_tool_loop(messages)

    assert detect() is None
    original = OpenAIChatWorker._compute_tool_call_signature
    calls = []

    def spy(items):
        calls.append(items)
        return original(items)

    with monkeypatch.context() as patch:
        patch.setattr(OpenAIChatWorker, "_compute_tool_call_signature", staticmethod(spy))
        assert detect() is None
        assert len(calls) == 2
        calls.clear()
        assert OpenAIChatWorker._detect_repetitive_tool_loop(messages[:2]) is None
        assert not calls
    for func in (_fence_assets_for_skeleton, detect):
        samples = repeat(func, number=200, repeat=7)
        print(func.__name__, round(median(samples) * 5000, 2), "us")


def test_template_turnover():
    from collections import OrderedDict

    from plugins.qt_frontend.widgets.render.web_skeleton import WebSkeleton, cache_skeleton

    cache = OrderedDict()
    total = 0
    for i in range(48):
        # 脚本会压缩，使用同样大小的主文档验证真实驻留上限。
        html = f'<style>/*{"x" * 300000}*/</style><div id="content-placeholder"></div><script>// {i:02}</script>'
        page = WebSkeleton(html)
        total += page.payload_bytes
        cache_skeleton(cache, (i,), page, 48)
    retained = sum(item.payload_bytes for item in cache.values())
    print(f"template payload {total} -> {retained} bytes")
    assert 0 < retained <= 8 * 1024 * 1024 < total
    assert page.inline_html == html
