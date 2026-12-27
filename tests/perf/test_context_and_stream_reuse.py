"""离屏回放长历史与超出渲染缓存容量的回复，核对结果，记录局部耗时。"""

from statistics import median
from time import perf_counter_ns

import pytest

from plugins.conversation_engine.core.context.view import ContextView
from plugins.foundation.infra.token_estimator import per_message_tokens
from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message
from tests.core.test_engine_snapshot_optimization import _make_engine_with_session

pytestmark = pytest.mark.perf


def test_sparse_context_and_usage():
    messages = [
        {"role": "assistant" if i % 2 else "user", "content": f"第{i}条消息" + "正文" * (i % 40)} for i in range(1600)
    ]
    changed = messages.copy()
    for i in range(0, len(messages), 10):
        changed[i] = {**messages[i], "content": f"测试变更{i}"}

    original_total = sum(map(per_message_tokens, messages))
    changed_total = sum(map(per_message_tokens, changed))
    engine = _make_engine_with_session(messages, "系统提示")
    session = engine._session_manager.get_current_session()
    assert session is not None
    expected = engine.get_context_usage_snapshot()
    build, update, snapshot = [], [], []
    for i in range(32):
        view = ContextView(messages=messages)
        start = perf_counter_ns()
        assert view.used_tokens == original_total
        middle = perf_counter_ns()
        view.replace_messages(changed)
        end = perf_counter_ns()
        assert view.used_tokens == changed_total
        session._messages_version = i + 1
        before = perf_counter_ns()
        usage = engine.get_context_usage_snapshot()
        after = perf_counter_ns()
        assert usage == expected
        if i >= 2:
            build.append((middle - start) / 1e6)
            update.append((end - middle) / 1e6)
            snapshot.append((after - before) / 1e6)
    print(f"1600 messages p50_ms build={median(build):.3f} sparse={median(update):.3f} usage={median(snapshot):.3f}")


def test_stream_beyond_lru(qapp):
    text = "".join(f"第{i}段 **重点** 与 `代码` 解释。\n\n" for i in range(1200))
    cache = BlockCache()
    ctx = RenderCtx(streaming=True)
    previous = render_message([{"type": "text", "text": text + "0"}], ctx, cache=cache)
    samples = []
    for i in range(1, 10):
        blocks = [{"type": "text", "text": text + str(i)}]
        start = perf_counter_ns()
        result = render_message(blocks, ctx, cache=cache, previous=previous)
        elapsed = (perf_counter_ns() - start) / 1e6
        samples.append(elapsed)
        assert result.content[:-1] == previous.content[:-1]
        previous = result
    assert len(cache) <= cache.capacity
    assert previous == render_message([{"type": "text", "text": text + "9"}], ctx)
    print(f"1200 paragraphs, updates p50_ms={median(samples):.3f} misses={cache.misses}")
