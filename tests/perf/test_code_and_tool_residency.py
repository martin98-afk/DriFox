"""离屏对比代码流解析与排版、工具回放、模型目录解码。"""

import gc
import json
import sys
import tracemalloc
from statistics import median
from time import perf_counter

import msgspec
import pytest

from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync
from plugins.qt_frontend.widgets import markdown_block_viewer as viewer
from plugins.qt_frontend.widgets._bounded_caches import _MAX_TOOL_MD_BYTES, _BoundedToolMdCache, remember_tool_markdown

pytestmark = pytest.mark.perf


def test_angle_brackets_in_stream(qapp):
    text = "".join(f"```html\n<p>{i} 🦊</p>\n```\n\n" for i in range(300))
    expected = viewer.parse_blocks(text)
    for parse in (viewer._parse_blocks_incremental, viewer._parse_viewer_blocks):
        times = []
        for _ in range(7):
            state = None
            previous = ""
            blocks = []
            start = perf_counter()
            for end in range(60, len(text) + 60, 60):
                current = text[:end]
                blocks, state = parse(current, previous, state)
                previous = current
            times.append((perf_counter() - start) * 1000)
            assert blocks == expected
        print(f"{parse.__name__} 300 个 HTML 代码块流式解析 {median(times[1:]):.2f} ms")


def test_tool_markdown_cache():
    cache = _BoundedToolMdCache()
    original = {}
    for i in range(32):
        key = str(i)
        output = f"<tool>\ndiff:\n{'+ 改动 🦊' * 20000}\ntool_call_id: {key}\n</tool>"
        cache[key] = original[key] = output

    def size(entries):
        return sum(sys.getsizeof(key) + sys.getsizeof(value) for key, value in entries.items())

    before = cache.copy()
    for key, expected in original.items():
        actual = cache.get(key)
        if actual is None:
            actual = original[key]
            remember_tool_markdown(cache, key, actual)
        assert actual == expected
    assert cache == before
    assert 0 < size(cache) <= _MAX_TOOL_MD_BYTES < size(original)
    print(f"32 个长 diff 派生缓存 {size(original)} → {size(cache)} B")


def test_indexed_model_cache():
    record = {
        "context_limit": 131072,
        "supports_vision": True,
        "supports_thinking": True,
        "cost": {"input": 0.1, "output": 0.2, "cache_read": None, "cache_write": None},
        "note": "示例模型 " * 16,
        "release_date": "2026-01-03",
        "source": "models.dev",
        "thinking_param": "reasoning_effort",
        "max_output_tokens": 8192,
    }
    models = {f"vendor/model-{i}": record for i in range(4000)}
    data = {
        "provider_models": {"a": list(models)},
        "model_capabilities": models,
        "model_capabilities_partitioned": {"a": models},
    }
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()

    def eager():
        cache = msgspec.json.decode(raw)
        sync._share_cached_capabilities(cache)
        return cache

    def indexed():
        return sync._decode_cache(raw)

    for decode in (eager, indexed):
        times = []
        for _ in range(11):
            gc.collect()
            start = perf_counter()
            loaded = decode()
            times.append((perf_counter() - start) * 1000)
            assert loaded == data
            del loaded
        gc.collect()
        tracemalloc.start()
        try:
            loaded = decode()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert loaded == data
        print(f"{decode.__name__} 4000 个模型解码 {median(times):.2f} ms，峰值 {peak} B")


def test_native_long_code_append(qtbot):
    line = "    return left < right  # 对齐工具输出🦊\n"
    initial = line * 1200
    for append in (False, True):
        block = viewer.CodeBlockWidget(initial, "python")
        qtbot.addWidget(block)
        block.resize(680, 600)
        block.show()
        qtbot.wait(40)
        text = initial
        doc = block.text_edit.document()
        assert doc is not None
        times = []
        for i in range(60):
            text += f"# {i}\n" + line * 4
            start = perf_counter()
            if append:
                block.update_content({"code": text, "lang": "python"})
            else:
                block._raw_code = text
                block._apply_highlight(text)
            doc.size()
            times.append((perf_counter() - start) * 1000)
        assert block.text_edit.toPlainText() == text
        print(f"长代码增量={append} 单批中位数 {median(times):.3f} ms，P95 {sorted(times)[56]:.3f} ms")
        block.hide()
