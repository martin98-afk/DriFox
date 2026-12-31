# -*- coding: utf-8 -*-
"""openai_chat sink content 批处理阈值回归（T2-B：30→120 字）。

背景（2026-11-18 T-A 诊断）：3 万字符流式 14s 中喂入节拍占 89%
（批数 × Windows 时钟下限 15.6ms/拍），批体积 30→120 字使批数降 4 倍。

保护面：
1. 首段正文和思考各自立即发射，后续才按 120/20 字或 80ms 批处理
2. 批聚合完整有序：多批拼接 == 输入全文（含 markdown 围栏跨批，切点任意
   时下游 UI append_chunk 增量注入本就容忍）
3. 80ms 保底发射与字数阈值解耦：慢流（<120 字/80ms）不滞留
"""

import importlib.util
import threading
import time
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parent.parent.parent / "plugins" / "system-stream-sinks"
_MODULE_PATH = _PLUGIN / "stream_sinks" / "openai_chat.py"


def _load():
    spec = importlib.util.spec_from_file_location("openai_chat_sink_batch_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Tracker:
    def record_usage(self, usage):
        pass


class _Ctx:
    """最小状态口（属性名对齐 SinkContext 契约，同 test_stream_sink_ttft.py）。"""

    DEFERRED_PREVIEW_TOOLS = set()

    def __init__(self):
        self.stream_lock = threading.Lock()
        self.response = None
        self.current_response = None
        self.stream = True
        self.response_content_blocks = []
        self.current_tool_calls = {}
        self.tool_calls_buffer = {}
        self.tool_calls_index_to_id = {}
        self.response_chunks = []
        self.chunks_total_len = 0
        self.reasoning_content = ""
        self.reasoning_chunks = []
        self.last_usage = None
        self.cache_tracker = _Tracker()
        self.waiting_tool_params = {}
        self.previewed_tool_call_ids = set()
        self.last_progress_len = {}
        self.last_progress_ts = {}
        self.last_est_len = {}
        self.last_line_est = {}
        self.is_cancelled = False
        self.streaming_rss_base = 0.0
        self.mem_total_chunks_logged = 0
        self.last_ttft_ms = 0.0
        self.llm_req_t0 = time.monotonic()
        self.mem_diag_enabled = False
        self.accumulated_tokens = 0
        self.max_param_retry_count = 3
        self.tool_start_callback = None
        self.token_update_callback = None
        self.emitted = []

    def emit(self, signal_name, *args):
        self.emitted.append((signal_name, args))

    def get_reasoning_content(self):
        return self.reasoning_content

    def extract_thought_signature(self, tc):
        return ""


def _content_batches(ctx) -> list:
    return [args[0] for name, args in ctx.emitted if name == "content_received"]


@pytest.fixture(scope="module")
def mod():
    return _load()


def test_threshold_119_deferred_then_flushed(mod):
    """恰 119 字（<120）：同步 consume 内不触发字数发射，结束冲刷一次性发出。"""
    text = "A" * 119
    ctx = _Ctx()

    def events():
        yield mod.StreamEvent(type="content_delta", text="首")
        yield mod.StreamEvent(type="content_delta", text=text)
        assert _content_batches(ctx) == ["首"]
        yield mod.StreamEvent(type="finish", finish_reason="stop")

    mod.OpenAIChatStreamSink().consume(events(), ctx)
    assert _content_batches(ctx) == ["首", text]


def test_first_visible_deltas_precede_next_network_read(mod):
    ctx = _Ctx()

    def events():
        for kind, signal in [("reasoning_delta", "reasoning_content_received"), ("content_delta", "content_received")]:
            yield mod.StreamEvent(type=kind, text="")
            yield mod.StreamEvent(type=kind, text=" ")
            yield mod.StreamEvent(type=kind, text="首")
            assert "".join(a[0] for name, a in ctx.emitted if name == signal) == " 首"
            yield mod.StreamEvent(type=kind, text="段")
        yield mod.StreamEvent(type="finish", finish_reason="stop")

    mod.OpenAIChatStreamSink().consume(events(), ctx)
    assert "".join(_content_batches(ctx)) == " 首段"
    assert "".join(ctx.reasoning_chunks) == " 首段"


def test_threshold_120_emits_immediately(mod):
    """恰 120 字（==120）：达阈值立即发射一批，不再等待。"""
    text = "A" * 120
    ctx = _Ctx()
    events = [
        mod.StreamEvent(type="content_delta", text=text),
        mod.StreamEvent(type="finish", finish_reason="stop"),
    ]
    mod.OpenAIChatStreamSink().consume(events, ctx)
    batches = _content_batches(ctx)
    assert "".join(batches) == text
    assert batches[0] == text, f"120 字应作为整批立即发射: {batches}"


def test_threshold_121_single_chunk_emits_whole(mod):
    """单 chunk 121 字：累加后 ≥120 即整批发射（批不硬截断 chunk）。"""
    text = "A" * 121
    ctx = _Ctx()
    events = [
        mod.StreamEvent(type="content_delta", text=text),
        mod.StreamEvent(type="finish", finish_reason="stop"),
    ]
    mod.OpenAIChatStreamSink().consume(events, ctx)
    batches = _content_batches(ctx)
    assert "".join(batches) == text
    assert batches == [text], f"单 chunk 121 字应整批发射（阈值是累加后判定，非截断）: {[len(b) for b in batches]}"


def test_threshold_cross_chunk_split(mod):
    """跨 chunk 聚合：60+60=120 达阈值整批发；再 10 字结束冲刷。"""
    ctx = _Ctx()
    events = [
        mod.StreamEvent(type="content_delta", text="首"),
        mod.StreamEvent(type="content_delta", text="A" * 60),
        mod.StreamEvent(type="content_delta", text="B" * 60),
        mod.StreamEvent(type="content_delta", text="C" * 10),
        mod.StreamEvent(type="finish", finish_reason="stop"),
    ]
    mod.OpenAIChatStreamSink().consume(events, ctx)
    batches = _content_batches(ctx)
    assert "".join(batches) == "首" + "A" * 60 + "B" * 60 + "C" * 10
    assert batches == ["首", "A" * 60 + "B" * 60, "C" * 10], f"120 阈值应在前两 chunk 聚合后触发: {[len(b) for b in batches]}"


def test_multi_batch_ordering_and_completeness(mod):
    """300 字多 delta 多批：发射序列拼接 == 输入全文（完整 + 有序）。"""
    parts = ["甲" * 50, "乙" * 100, "丙" * 150]
    full = "".join(parts)
    ctx = _Ctx()
    events = [mod.StreamEvent(type="content_delta", text=p) for p in parts]
    events.append(mod.StreamEvent(type="finish", finish_reason="stop"))
    mod.OpenAIChatStreamSink().consume(events, ctx)
    batches = _content_batches(ctx)
    assert "".join(batches) == full, "批聚合必须无损有序"


def test_fence_cross_batch_integrity(mod):
    """围栏内容 >120 字跨批：sink 只保证文本流完整，切点任意合法（下游容忍）。"""
    code = "\n".join(f"line_{i} = {i}  # 注释内容填充长度" for i in range(12))
    payload = "```python\n" + code + "\n```"
    assert len(payload) > 120
    # 按 40 字一片喂入，模拟网络 chunk 任意切点
    pieces = [payload[i : i + 40] for i in range(0, len(payload), 40)]
    ctx = _Ctx()
    events = [mod.StreamEvent(type="content_delta", text=p) for p in pieces]
    events.append(mod.StreamEvent(type="finish", finish_reason="stop"))
    mod.OpenAIChatStreamSink().consume(events, ctx)
    batches = _content_batches(ctx)
    assert "".join(batches) == payload, "围栏跨批后文本流必须逐字节一致"


def test_slow_stream_80ms_flush_independent(mod, monkeypatch):
    """首段不等批次，后续不足 120 字的内容在到达时间阈值的下一次增量时发射。"""
    from types import SimpleNamespace

    clock = [time.monotonic()]
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    ctx = _Ctx()

    def events():
        yield mod.StreamEvent(type="content_delta", text="首")
        yield mod.StreamEvent(type="content_delta", text="短句")
        assert _content_batches(ctx) == ["首"]
        clock[0] += 0.09
        yield mod.StreamEvent(type="content_delta", text="。")
        assert _content_batches(ctx) == ["首", "短句。"]
        yield mod.StreamEvent(type="finish", finish_reason="stop")

    mod.OpenAIChatStreamSink().consume(events(), ctx)
    assert _content_batches(ctx) == ["首", "短句。"]


def test_edit_progress_updates_before_2000_chars_and_across_parallel_calls(mod, monkeypatch):
    ctx = _Ctx()
    monkeypatch.setattr(mod, "should_emit_progress", lambda *args: True)
    events = [
        mod.StreamEvent(type="tool_call_begin", tool_call_id="a", name="write", index=0),
        mod.StreamEvent(type="tool_call_begin", tool_call_id="b", name="edit", index=1),
    ]
    for index, chunk in [
        (0, '{"path":"x",'),
        (1, '{"edits":[{"start_line":10,"end_line":12,'),
        (0, r'"content":"a\n'),
        (1, r'"text":"a\nb'),
        (0, r"b\nc"),
        (1, '"}]}'),
        (0, '"}'),
    ]:
        events.append(mod.StreamEvent(type="tool_args_delta", index=index, text=chunk))
    mod.OpenAIChatStreamSink().consume(events, ctx)
    updates = [
        (args[0], args[-1].get("_add_lines"), args[-1].get("_del_lines"))
        for event, args in ctx.emitted
        if event == "tool_args_updated" and args[-1].get("_status")
    ]
    assert updates == [("a", None, None), ("b", 0, 3), ("a", 1, 0), ("b", 2, 3), ("a", 3, 0)]


def test_long_write_flushes_throttled_tail(mod, monkeypatch):
    ctx = _Ctx()
    monkeypatch.setattr(mod, "should_emit_progress", lambda prev, *args: not prev)
    events = [mod.StreamEvent(type="tool_call_begin", tool_call_id="w", name="write")]
    for chunk in ['{"content":"' + "a" * 2048, r"\nb\n", r'c\n"}', "  \n", ""]:
        events.append(mod.StreamEvent(type="tool_args_delta", tool_call_id="w", text=chunk))
    mod.OpenAIChatStreamSink().consume(events, ctx)
    updates = [args[-1] for event, args in ctx.emitted if event == "tool_args_updated"]
    assert [p["_add_lines"] for p in updates] == [1, 3]


@pytest.mark.parametrize(
    "chunks",
    [
        ['{"path":"file",}'],
        ['{"path":"file","content":"partial'],
        ['{"path":"file"}', ' {"path":"another"}'],
        ['{"path":"file","content":"', "x" * 2048, '"}'],
        [],
    ],
)
def test_finished_call_always_delivers_full_arguments(mod, chunks):
    ctx = _Ctx()
    events = [mod.StreamEvent(type="tool_call_begin", tool_call_id="w", name="write", index=0)]
    events.extend(mod.StreamEvent(type="tool_args_delta", index=0, text=text) for text in chunks)
    events.append(mod.StreamEvent(type="finish", finish_reason="tool_calls"))
    assert mod.OpenAIChatStreamSink().consume(events, ctx) == (True, False)
    assert ctx.current_tool_calls["w"]["function"]["arguments"] == ("".join(chunks) or "{}")
    assert not ctx.waiting_tool_params and not ctx.tool_calls_buffer


def test_new_call_id_takes_precedence_over_reused_index(mod):
    ctx = _Ctx()
    events = [
        mod.StreamEvent(type="tool_call_begin", tool_call_id="a", name="read", index=0),
        mod.StreamEvent(type="tool_args_delta", index=0, text='{"path":"a"}'),
        mod.StreamEvent(type="tool_call_begin", tool_call_id="b", name="read", index=0),
        mod.StreamEvent(type="tool_args_delta", index=0, text='{"path":"b"}'),
        mod.StreamEvent(type="finish", finish_reason="tool_calls"),
    ]
    assert mod.OpenAIChatStreamSink().consume(events, ctx) == (True, False)
    assert {k: v["function"]["arguments"] for k, v in ctx.current_tool_calls.items()} == {
        "a": '{"path":"a"}',
        "b": '{"path":"b"}',
    }


@pytest.mark.parametrize(
    ("name", "body", "expected"),
    [
        ("edit", {"oldString": "a\nold\nz", "newString": "a\nnew\nz"}, (1, 1)),
        ("edit", {"oldString": "old", "newString": ""}, (1, 1)),
        ("edit", {"oldString": "a", "newString": "A", "replaceAll": True}, (2, 2)),
        ("edit", {"edits": [{"start_line": 1, "end_line": 3, "text": "a\nnew\nz"}]}, (1, 1)),
        ("write", {"content": "a\nnew\nz\na\n"}, (1, 1)),
        ("write", {"content": "a\n" + "n" * 1500 + "\nz\na\n"}, (1, 1)),
        (
            "multi_edit",
            {"edits": [{"oldString": "ol", "newString": "OL"}, {"oldString": "d", "newString": "D"}]},
            (1, 1),
        ),
    ],
)
def test_snapshot_progress_matches_real_tool_diff(mod, tmp_path, monkeypatch, name, body, expected):
    import json
    from importlib import import_module
    from types import SimpleNamespace

    from plugins.model_backend.inference.stream_sink_context import StreamSinkContext
    from plugins.tool_backend.execution.resources import ToolResources
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    ft = import_module("plugins.system-core.tools.file_tools")
    registry = ToolRegistry()

    class Register:
        def register(self, *args, **kwargs):
            registry.register(*args, **kwargs, source="plugin:system-core")

    ft.register(Register())
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
    executor = ToolResources.__new__(ToolResources)
    executor._backend = SimpleNamespace(_window_id="w", get_session_workdir=lambda sid: str(tmp_path))
    executor._window_state = {}
    executor._window_state_lock = threading.Lock()
    worker = SimpleNamespace(tool_resources=executor, session_id="s")
    ctx = _Ctx()
    ctx.make_line_counter = StreamSinkContext(worker).make_line_counter
    tool_ctx = {
        "session_id": "s",
        "window_id": "w",
        "workdir": str(tmp_path),
        "services": {"window_state": {"get": executor.window_state_get, "set": executor.window_state_set}},
    }
    path = tmp_path / "demo.txt"
    original = b"a\nold\nz\na\n"
    path.write_bytes(original)
    assert ft._read_impl(tool_ctx, path=path.name).success
    args = {"path": path.name, **body}
    raw = json.dumps(args)
    events = [mod.StreamEvent(type="tool_call_begin", tool_call_id="t", name=name)]
    events.extend(mod.StreamEvent(type="tool_args_delta", tool_call_id="t", text=char) for char in raw)
    monkeypatch.setattr(mod, "should_emit_progress", lambda *args: True)
    mod.OpenAIChatStreamSink().consume(events, ctx)
    updates = [args[-1] for event, args in ctx.emitted if event == "tool_args_updated"]
    assert path.read_bytes() == original
    assert ctx.current_tool_calls["t"]["function"]["arguments"] == raw
    assert updates[-1]["_snapshot_lines"] == expected
    if "content" in body or "start_line" in body.get("edits", [{}])[0]:
        progress = [(u.get("_add_lines", 0), u.get("_del_lines", 0)) for u in updates[:-1]]
        assert (1, 0) in progress and (1, 1) in progress
        assert all(plus <= 1 and minus <= 1 for plus, minus in progress)
    if name == "multi_edit":
        counts = [(u.get("_add_lines", 0), u.get("_del_lines", 0)) for u in updates[:-1]]
        assert (1, 1) in counts
        assert set(counts) == {(0, 0), (1, 1)}
    if body.get("replaceAll"):
        assert (updates[-2]["_add_lines"], updates[-2]["_del_lines"]) == expected
    worker.session_id = "another"
    assert ctx.make_line_counter(name).snapshot_lines(args) is None
    result = registry.get(name).impl(tool_ctx, **args)
    assert result.success, result.error
    changed = result.diff.splitlines()[2:]
    assert (sum(s.startswith("+") for s in changed), sum(s.startswith("-") for s in changed)) == expected


def test_body_recorded_before_callbacks_and_tool_markers(mod, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(mod, "time", SimpleNamespace(time=lambda: 0.0, monotonic=time.monotonic))
    ctx = _Ctx()
    observed = []
    emit = ctx.emit

    def observe(name, *args):
        observed.append((name, [block.copy() for block in ctx.response_content_blocks]))
        emit(name, *args)

    ctx.emit = observe
    usage_bodies = []
    ctx.cache_tracker.record_usage = lambda usage: usage_bodies.append([b.copy() for b in ctx.response_content_blocks])
    events = [
        mod.StreamEvent(type="content_delta", text="前"),
        mod.StreamEvent(type="usage", usage={"total_tokens": 2}),
        mod.StreamEvent(type="content_delta", text="文"),
        mod.StreamEvent(type="tool_call_begin", tool_call_id="t", name="read", index=0),
        mod.StreamEvent(type="content_delta", text="后"),
        mod.StreamEvent(type="content_delta", text="文"),
    ]
    assert mod.OpenAIChatStreamSink().consume(events, ctx) == (True, False)
    before = {"type": "text", "text": "前文"}
    marker = {"type": "tool_call_marker", "tool_call_id": "t"}
    # 与旧的逐包追加结果比较，工具标记的规范化规则由 append_text_block 决定。
    final = mod.append_text_block(mod.append_text_block([before.copy(), marker.copy()], "后"), "文")
    assert observed == [
        ("content_received", [{"type": "text", "text": "前"}]),
        ("content_received", [before]),
        ("tool_call_started", [before, marker]),
        ("content_received", final),
    ]
    assert usage_bodies == [[{"type": "text", "text": "前"}]]
    assert _content_batches(ctx) == ["前", "文", "后文"]
    assert ctx.response_chunks == ["前", "文", "后", "文"] and ctx.chunks_total_len == 4


@pytest.mark.parametrize("exit_mode", ["cancel", "transport_error", "callback_error"])
def test_partial_body_survives_early_exit_exactly_once(mod, monkeypatch, exit_mode):
    from types import SimpleNamespace

    monkeypatch.setattr(mod, "time", SimpleNamespace(time=lambda: 0.0, monotonic=time.monotonic))
    ctx = _Ctx()

    def events():
        yield mod.StreamEvent(type="content_delta", text="保留")
        yield mod.StreamEvent(type="content_delta", text="🦊")
        if exit_mode == "transport_error":
            raise OSError("offline")
        ctx.is_cancelled = exit_mode == "cancel"
        yield mod.StreamEvent(type="finish", finish_reason="stop")

    def fail(*args):
        if len(ctx.response_chunks) > 1:
            raise OSError("callback")

    sink = mod.OpenAIChatStreamSink()
    if exit_mode == "cancel":
        assert sink.consume(events(), ctx) == (False, False)
        assert _content_batches(ctx) == ["保留", "🦊"]
    else:
        if exit_mode == "callback_error":
            ctx.emit = fail
        with pytest.raises(OSError):
            sink.consume(events(), ctx)
        assert _content_batches(ctx) == (["保留"] if exit_mode == "transport_error" else [])
    assert ctx.response_content_blocks == [{"type": "text", "text": "保留🦊"}]
    assert ctx.response_chunks == ["保留", "🦊"]


def test_sparse_text_and_reasoning_are_delivered_before_next_packet(mod, monkeypatch):
    from types import SimpleNamespace

    clock = [time.monotonic()]
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    ctx = _Ctx()

    def events():
        for kind, signal in [("reasoning_delta", "reasoning_content_received"), ("content_delta", "content_received")]:
            for char in "甲乙丙":
                clock[0] += 0.015
                yield mod.StreamEvent(type=kind, text=char)
                assert [args[0] for name, args in ctx.emitted if name == signal][-1] == char
        yield mod.StreamEvent(type="finish", finish_reason="stop")

    mod.OpenAIChatStreamSink().consume(events(), ctx)
