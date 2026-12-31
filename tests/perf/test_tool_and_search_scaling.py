"""工具插件加载、原生工具卡解析与长会话搜索。只校验结果，时间用于同机对照。"""

from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run):
    value = run()
    samples = []
    for _ in range(11):
        start = perf_counter_ns()
        value = run()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples):.3f}")
    return value


def test_tool_catalog(monkeypatch):
    from plugins.tool_backend import toolkit

    def schema(i):
        params = {
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {"type": "string", "description": "工作区路径"},
                "limit": {"type": "integer", "minimum": 1, "default": 20},
                "flags": {"type": "array", "items": {"enum": ["local", "preview"]}},
            },
        }
        return {"type": "function", "function": {"name": f"probe_{i}", "parameters": params}}

    schemas = [schema(i) for i in range(1000)]

    def register():
        registry = toolkit.ToolRegistry()
        with registry.notify_batch():
            for item in schemas:
                assert registry.register(item["function"]["name"], item, source="plugin:bench", danger="safe")
        return registry

    registry = _measure("register 1000", register)
    monkeypatch.setattr(toolkit.ToolRegistry, "_instance", registry)
    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: None)
    for attr in ("_CACHE_RESULT", "_CACHE_TIMESTAMP", "_CACHE_REGISTRY_REF", "_CACHE_AGENT_REF", "_CACHE_VERSION"):
        monkeypatch.setattr(toolkit, attr, getattr(toolkit, attr))

    def snapshot():
        toolkit._invalidate_schema_cache(0)
        return toolkit.get_builtin_tools_schema()

    assert _measure("first snapshot 1000", snapshot) == schemas
    assert _measure("warm snapshot 1000", toolkit.get_builtin_tools_schema) == schemas


def test_native_tool_history(qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import parse_blocks

    for lines in (1, 800):
        result = "构建完成，0 errors, 0 warnings.\n" * lines
        source = "\n".join(
            f'<tool>\nname: read\nargs: {{"step":{i}}}\nresult: {result}success: false\ntool_call_id: c{i}\n</tool>'
            for i in range(48)
        )
        blocks, spans = _measure(f"48 native tools x {lines}", lambda: parse_blocks(source, with_spans=True))
        assert len(spans) == 1 and len(blocks) == 48
        assert all(b["result"] == result.strip() and not b["success"] for b in blocks)
        assert [b["tool_call_id"] for b in blocks] == [f"c{i}" for i in range(48)]


def test_markdown_paragraph(qapp):
    from plugins.qt_frontend.widgets.card_markdown import new_card_markdown

    text = "".join(f"{line}  这段 **Markdown** 正文只有普通段落和行内 `code`。\n" for line in range(600))
    parser = new_card_markdown()
    html = _measure("600 lines markdown", lambda: parser.reset().convert(text))
    assert html.count("<strong>Markdown</strong>") == 600
    assert html.count("<code>code</code>") == 600
    assert html.count("<br>") == 599


def test_native_cached_prose(qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import parse_blocks

    text = "这段 **Markdown** 正文只有普通段落和行内 `code`。\n"
    text *= 3000
    blocks, spans = _measure("cached native paragraphs", lambda: parse_blocks(text, with_spans=True))
    assert blocks and spans == [("text", True, 0, len(text), blocks)]


def test_history_search(tmp_path, monkeypatch):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    try:
        # 旧主题集中在会话开头，之后是大量无关轮次。分别覆盖稀疏、密集和末尾命中。
        history = [
            {"role": "user", "content": f"新记录 {i}" + ("稀有主题" if i < 3 else "") + ("早期主题" if i < 240 else "")}
            for i in range(10000)
        ]
        assert store.save_session({"session_id": "long", "messages": history, "message_count": len(history)})
        for query, last in (("稀有主题", 2), ("早期主题", 239), ("新记录", 9999)):

            def search(query=query):
                return store.search_session_content(query, session_ids=["long"], limit=1)

            hits = _measure(f"search {query}", search)
            assert hits is not None and len(hits) == 1 and hits[0]["message_index"] == last
    finally:
        store.close()
