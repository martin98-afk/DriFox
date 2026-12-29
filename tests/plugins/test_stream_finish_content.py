"""流式结束时只检测是否有内容，仍保留推理片段的优先级。"""

import pytest

from tests.plugins.test_stream_sink_content_batch import _Ctx, _load


@pytest.mark.parametrize(
    ("chunks", "fallback", "valid"),
    [([], "", False), ([], "推理", True), (["", ""], "旧推理", False), (["", "新推理"], "", True), ([" "], "", True)],
)
def test_finish_reasoning_only(chunks, fallback, valid):
    mod = _load()
    ctx = _Ctx()
    ctx.reasoning_chunks = chunks
    ctx.reasoning_content = fallback
    events = [mod.StreamEvent(type="finish", finish_reason="stop")]
    sink = mod.OpenAIChatStreamSink()
    if valid:
        assert sink.consume(events, ctx) == (False, False)
    else:
        with pytest.raises(mod.StreamInterruptedError, match="空响应"):
            sink.consume(events, ctx)
