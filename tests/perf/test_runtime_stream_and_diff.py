"""离线回放插件扫描、热重载、流式事件和长消息增量补丁。时间不作为 CI 阈值。"""

import threading
from importlib import import_module
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _measure(label, action):
    result = None
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        result = action()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples[2:]):.3f}")
    return result


def test_runtime_scans(plugin_reload_host, monkeypatch):
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry
    from plugins.extension_host.loaders import runtime_component_loader as runtime

    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    for i in range(256):
        (root / f"plugin-{i}").mkdir(parents=True)
    entry = root / "plugin-0/loop_policies/main.py"
    entry.parent.mkdir()
    write_text_keep_eol(entry, "class Policy:\n    id = 'benchmark'\ndef register(reg): reg.register(Policy())\n")
    monkeypatch.setattr(runtime, "_plugin_roots", lambda: [root])
    registry = LoopPolicyRegistry()
    loader = runtime.RuntimeComponentLoader("loop_policies", registry)
    watcher = runtime._RuntimeWatcher(loader, "loop_policies")
    try:
        _measure("scan_now 256 directories", watcher.scan_now)
        assert "benchmark" in registry.policies()
        # 为热更新构造未受影响的来源，不计磁盘写入和其它插件的首次导入。
        for i in range(1, 2001):
            name = f"peer-{i}"
            loader._modules[name] = {name: object()}
            loader._occupied_by_source[f"plugin:{name}"] = {name}
        assert _measure("reload with 2000 peers", lambda: loader.reload_plugin("plugin-0"))
        assert "benchmark" in registry.policies()
    finally:
        loader.unload_plugin("plugin-0")


def test_stream_patches(qapp):
    from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, diff_message, render_message

    ctx = RenderCtx(streaming=True)
    cache = BlockCache()
    blocks = [{"type": "text", "text": "已定型"} for _ in range(500)]
    blocks.append({"type": "text", "text": "增长中"})
    initial = render_message(blocks, ctx, cache=cache, live_index=500, live_html="增长", char_count=True)

    def update():
        current = render_message(
            blocks, ctx, cache=cache, live_index=500, live_html="增长中", char_count=True, previous=initial
        )
        patch, tools = diff_message(initial, current)
        assert patch.is_empty and tools.is_empty
        assert current.total_blocks == 501 and current.content[-2].html == "增长中"

    def replay():
        for _ in range(50):
            update()

    _measure("50 live updates with 500 stable blocks", replay)


def test_long_text_after_tool():
    from plugins.qt_frontend.widgets.render import RenderCtx
    from plugins.qt_frontend.widgets.render.block_render import block_key

    ctx = RenderCtx(streaming=True, tool_fingerprints=frozenset({"call"}))
    blocks = [{"type": "text", "text": f"{i} " + "长回复里的正文 " * 2048} for i in range(32)]
    expected = [block_key(block, ctx, True) for block in blocks]

    def replay():
        for _ in range(40):
            assert [block_key(block, ctx, True) for block in blocks] == expected

    _measure("40 checks of 32 long text blocks after a tool", replay)


def test_stream_events():
    from plugins.conversation_engine.core.workers.stream_sink_context import StreamSinkContext

    mod = import_module("plugins.system-stream-sinks.stream_sinks.openai_chat")
    sink = mod.OpenAIChatStreamSink()
    events = [mod.StreamEvent(type="content_delta", text="片段")] * 8000
    events.append(mod.StreamEvent(type="finish", finish_reason="stop"))

    def run():
        worker = SimpleNamespace(
            _stream_lock=threading.Lock(),
            _is_cancelled=False,
            _response_chunks=[],
            _reasoning_chunks=[],
            _chunks_total_len=0,
            _last_ttft_ms=1.0,
            _waiting_tool_params={},
            _mem_diag_enabled=False,
        )
        ctx = StreamSinkContext(worker)
        ctx.bind()
        emitted = []
        worker._emit_with_callback = lambda name, signal, text: emitted.append(text)
        assert sink.consume(events, ctx) == (False, False)
        assert "".join(emitted) == worker._response_content_blocks[0]["text"] == "片段" * 8000
        assert worker._chunks_total_len == 16000

    _measure("8000 stream events", run)
