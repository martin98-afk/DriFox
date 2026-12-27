"""长参数和短参数保持相同进度与恢复行为。"""

import pytest

from tests.plugins.test_stream_sink_content_batch import _Ctx, _load


@pytest.mark.parametrize("stop", ("finish", "eof", "cancel", "error"))
def test_interleaved_argument_tails(monkeypatch, stop):
    mod = _load()
    ctx = _Ctx()
    sink = mod.OpenAIChatStreamSink()
    event = mod.StreamEvent
    monkeypatch.setattr(mod, "should_emit_progress", lambda previous, *_: not previous)
    prefixes = ['{"text":"' + "🦊" * 1001, '{"text":"' + "x" * 1002]
    suffixes = [r'中文\n\u4e00"}' + "\r\n", '🦊"} ']
    ids = ("a", "b")

    def events():
        for i, key in enumerate(ids):
            yield event(type="tool_call_begin", tool_call_id=key, name="probe", index=i)
            yield event(type="tool_args_delta", text=prefixes[i], index=i)
        for offset in range(max(map(len, suffixes))):
            for i, text in enumerate(suffixes):
                yield event(type="tool_args_delta", text=text[offset : offset + 1], index=i)
        if stop == "error":
            raise OSError("断流")
        if stop != "eof":
            ctx.is_cancelled = stop == "cancel"
            yield event(type="finish", finish_reason="tool_calls")

    if stop == "error":
        with pytest.raises(OSError, match="断流"):
            sink.consume(events(), ctx)
    else:
        assert sink.consume(events(), ctx) == (stop != "cancel", False)
    calls = ctx.tool_calls_buffer if stop in ("cancel", "error") else ctx.current_tool_calls
    assert list(calls) == list(ids)
    assert [calls[k]["function"]["arguments"] for k in ids] == [prefixes[i] + suffixes[i] for i in range(2)]
    assert [args[2]["_args_len"] for name, args in ctx.emitted if name == "tool_args_updated"] == list(
        map(len, prefixes)
    )


def test_long_write_snapshot_available_before_progress(monkeypatch):
    mod = _load()
    ctx = _Ctx()
    monkeypatch.setattr(mod, "should_emit_progress", lambda previous, *_: not previous)
    raw = '{"path":"x","content":"' + "a" * 1000
    pieces = [raw, "中", "🦊", r"\n", 'tail"}']
    snapshots = []

    def emit(signal_name, *args):
        if signal_name == "tool_args_updated":
            text = ctx.tool_calls_buffer["a"]["function"]["arguments"]
            assert len(text) == args[2]["_args_len"]
            snapshots.append(text)

    ctx.emit = emit
    events = [mod.StreamEvent(type="tool_call_begin", tool_call_id="a", name="write", index=0)]
    events.extend(mod.StreamEvent(type="tool_args_delta", text=piece, index=0) for piece in pieces)
    assert mod.OpenAIChatStreamSink().consume(events, ctx) == (True, False)
    assert snapshots == [raw, "".join(pieces)]
