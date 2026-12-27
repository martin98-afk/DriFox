"""长历史续写和工具卡重绘。计时与 tracemalloc 分开，时间只作本机比较。"""

import gc
import random
import statistics
import time
import tracemalloc

import pytest

pytestmark = pytest.mark.perf
MIB = 1024 * 1024


def _median_ms(callback):
    callback()
    samples = []
    for _ in range(9):
        started = time.perf_counter()
        callback()
        samples.append((time.perf_counter() - started) * 1000)
    return statistics.median(samples)


def test_save_light_history(tmp_path, monkeypatch):
    from plugins.session_storage.store.session_store import SessionStore
    from plugins.session_storage.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    repo = store.session_repo
    assert repo is not None
    try:
        rng = random.Random(17)
        history = [
            {"role": "assistant", "content": str(i), "reasoning_content": rng.randbytes(64 * 1024).hex()}
            for i in range(128)
        ]
        tail = [{"role": "user", "content": str(i)} for i in range(3)]
        assert repo.save({"session_id": "long", "messages": history + tail})
        loaded = repo.get("long")
        assert loaded
        messages = loaded["messages"]
        assert sum("_x_ref" in m for m in messages) == len(history)

        def append():
            messages.append({"role": "user", "content": str(len(messages))})
            assert repo.save({"session_id": "long", "messages": messages})

        tracemalloc.start()
        try:
            append()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        median = _median_ms(append)
        print(f"light save {median:.3f} ms, extra peak {peak / MIB:.3f} MiB")
        reopened = repo.get_full_messages("long")
        assert len(reopened) == len(messages)
        for i, original in enumerate(history):
            assert reopened[i]["reasoning_content"] == original["reasoning_content"]
        assert peak < 2 * MIB
    finally:
        store.close()


def _tool(i, size):
    return f'name: probe\nargs: {{"path":"sample.py"}}\nresult: {i}{"x" * size}\nsuccess: true\ntool_call_id: call_{i}'


def test_tool_render_cache_heap(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _render_tool_block_content as render

    render(_tool(0, 100))
    render.cache_clear()
    gc.collect()
    tracemalloc.start()
    try:
        for i in range(64):
            html = render(_tool(i, 192 * 1024))
            assert f"call_{i}" in html
        html = None
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        print(f"tool HTML retained {retained / MIB:.3f} MiB, peak {peak / MIB:.3f} MiB")
        assert retained < 6 * MIB
    finally:
        tracemalloc.stop()
        render.cache_clear()


def test_repaint_many_tools(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _inject_tool_blocks, _render_tool_block_content

    md = "".join(f"<tool>\n{_tool(i, 32 * 1024)}\n</tool>" for i in range(48))

    def repaint():
        html = _inject_tool_blocks(md, compact=True, lazy_body=True)
        assert "call_0" in html and "call_47" in html

    try:
        print(f"48 tool shells {_median_ms(repaint):.3f} ms")
    finally:
        _render_tool_block_content.cache_clear()


def test_large_tool_arguments(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _render_tool_block_content as render

    payload = "中英 example {result: 1} " * 4800
    content = f'name: probe\nargs: {{"data":"{payload}"}}\nresult: done\nsuccess: true\ntool_call_id: call_large'

    def render_shell():
        assert "call_large" in render.__wrapped__(content, compact=True)

    print(f"large args {_median_ms(render_shell):.3f} ms")


def test_markdown_cache_heap(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _render_markdown_to_html_cached as render
    from plugins.qt_frontend.widgets.card_render_core import clear_global_render_cache

    render("warm")
    clear_global_render_cache()
    gc.collect()
    tracemalloc.start()
    try:
        for i in range(32):
            html = render(f"第{i}段\n\n```text\n" + "x" * (144 * 1024) + "\n```")
            assert f"第{i}段" in html
        html = None
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        print(f"Markdown HTML retained {retained / MIB:.3f} MiB, peak {peak / MIB:.3f} MiB")
        assert retained < 11 * MIB
    finally:
        tracemalloc.stop()
        clear_global_render_cache()


def test_large_tool_previews(qapp):
    from plugins.conversation_engine.core.conversation.message_content import content_to_markdown
    from plugins.qt_frontend.widgets.render_helpers import _render_diff_preview, _summarize_diff

    result = "<body>日志片段</body>\n" * 64000
    block = {"type": "tool_result", "name": "probe", "tool_call_id": "large", "result": result}
    diff = "--- a/foo.txt\n+++ b/foo.txt\n" + "+sample change\n" * 64000

    def preview():
        assert result[:300] in content_to_markdown([block])

    def diff_preview():
        assert _summarize_diff(diff)["added"] == 64000
        assert "省略 63501 行" in _render_diff_preview(diff)

    for label, callback in (("result", preview), ("diff", diff_preview)):
        median = _median_ms(callback)
        tracemalloc.start()
        try:
            callback()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        print(f"{label} preview {median:.3f} ms, extra peak {peak / MIB:.3f} MiB")
        assert peak < 2 * MIB


def test_release_idle_session(qapp, monkeypatch):
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.conversation_engine.core.conversation.message_content import _get_consolidate_cache
    from plugins.foundation.infra.token_estimator import clear_session_token_caches, count_messages_tokens

    # 避免可选编码器下载或初始化字典影响堆采样，只测消息引用的释放。
    monkeypatch.setattr("plugins.foundation.infra.token_estimator._get_encoder", lambda _: None)
    entries = _get_consolidate_cache()["_entries"]
    entries.clear()
    clear_session_token_caches()
    tracemalloc.start()
    try:
        # 模拟保存后切出并释放，会话对象保留，随后不再发送消息。
        session = ChatSession(messages=[{"role": "user", "content": str(i) + "x" * (64 * 1024)} for i in range(128)])
        session._messages_loader = lambda sid: []
        assert count_messages_tokens(session.messages) > 0
        assert count_messages_tokens(session.get_context_messages()) > 0
        # 追加会替换规范化列表。旧列表也不能被上次 token 估算留住。
        session.messages.append({"role": "assistant", "content": "ok"})
        assert count_messages_tokens(session.get_context_messages()) > 0
        assert session.release_messages() == 129
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        print(f"idle session retained {retained / MIB:.3f} MiB, peak {peak / MIB:.3f} MiB")
        assert retained < MIB
    finally:
        tracemalloc.stop()
        entries.clear()
        clear_session_token_caches()


def test_repeated_consolidate_after_replacement():
    from plugins.conversation_engine.core.conversation.message_content import consolidate_messages, invalidate_consolidate_cache

    messages = [{"role": "user", "content": str(i)} for i in range(1600)]
    invalidate_consolidate_cache(messages)
    first = consolidate_messages(messages)

    def read_history():
        assert consolidate_messages(messages) == first

    print(f"consolidate 1600 {_median_ms(read_history):.3f} ms")
