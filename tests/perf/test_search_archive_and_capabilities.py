"""独立测量稀疏能力声明、分块消息查找和归档校验的增量分配。"""

import gc
import sys
import tracemalloc
from importlib.machinery import SourceFileLoader
from importlib.util import cache_from_source
from pathlib import Path
from statistics import median
from time import perf_counter

import orjson
import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.foundation.utils.utils import serialize_for_json
from plugins.qt_frontend.utils import preheat
from plugins.qt_frontend.widgets.message_search import MessageSearchIndex, searchable_message_text
from plugins.session_storage.store.archive_codec import read_session_archive
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = []
    for _ in range(6):
        gc.collect()
        start = perf_counter()
        result = run()
        samples.append(1000 * (perf_counter() - start))
        del result
    gc.collect()
    tracemalloc.start()
    try:
        result = run()
        held, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"{label} median={median(samples[1:]):.3f}ms held={held / 1e6:.3f}MB peak={peak / 1e6:.3f}MB")
    return result


def test_sparse_capability_readers():
    # 复用同一消费方和共同声明，模拟许多相互独立的服务订阅。
    keys = [frozenset(("session.read", f"service.peer-{i}:run")) for i in range(3000)]

    def build():
        registry = CapabilityRegistry()
        return [registry.build_pool(plugin="consumer", host=None, surface="tool", declared=ids) for ids in keys]

    pools = _measure("3000 sparse service views", build)
    registry = pools[0]._registry
    assert len(registry._service_users) == len(keys) + 1
    registry.register("session.read", lambda _: "updated", surface="tool")
    assert all(pool["session.read"] == "updated" for pool in pools)
    registry.clear()


def test_mixed_message_scan():
    text = "中文🐾 LoG text 渲染器 " * 2048
    content = [{"text": text}, {"image": "not text"}, text] * 96
    message = {"role": "tool", "content": content}

    def scan(value):
        index = MessageSearchIndex("log")
        index.add_batch(0, [value])
        return len(index)

    old = _measure("joined scan", lambda: scan({"content": searchable_message_text(message)}))
    assert _measure("multipart scan", lambda: scan(message)) == old == 2048 * 192


def test_archive_list_validation():
    messages = [{"role": "assistant", "content": "会话测试" * 2048} for _ in range(1000)]

    def whole():
        orjson.dumps(messages)
        return messages

    assert _measure("whole validation", whole) is messages
    assert _measure("batch validation", lambda: serialize_for_json(messages)) is messages


@pytest.mark.skipif(sys.dont_write_bytecode, reason="禁用字节码时不做预热")
def test_cold_widget_bytecode(tmp_path, monkeypatch):
    # 只比较本批新增的四个大模块，原先已经预编译的 main_widget 不计入收益。
    monkeypatch.setattr(sys, "pycache_prefix", None)
    root = Path(preheat.__file__).parents[1] / "widgets"
    names = ("card_render_core", "card_viewers", "tab_panel", "message_card")
    inputs = {name: (root / f"{name}.py").read_text(encoding="utf-8") for name in names}
    cold, background, warm = [], [], []

    def load(sources):
        start = perf_counter()
        for source in sources:
            code = SourceFileLoader(source.stem, str(source)).get_code(source.stem)
            assert code is not None and code.co_filename == str(source)
        return 1000 * (perf_counter() - start)

    for i in range(5):
        sources = []
        for name, text in inputs.items():
            source = tmp_path / f"{name}_{i}.py"
            write_text_keep_eol(source, text)
            sources.append(source)
        cold.append(load(sources))
        for source in sources:
            Path(cache_from_source(str(source))).unlink()
        start = perf_counter()
        preheat._compile_chat_source(*sources)
        background.append(1000 * (perf_counter() - start))
        assert all(Path(cache_from_source(str(source))).is_file() for source in sources)
        warm.append(load(sources))
    print(
        f"get_code median cold={median(cold):.2f}ms warm={median(warm):.2f}ms "
        f"separate compiler={median(background):.2f}ms"
    )


def test_large_archive_rows(tmp_path):
    from compression import zstd

    path = tmp_path / "large.jsonl.zst"
    row = {"role": "tool", "content": "result" * 1_000_000}
    with zstd.open(path, "wb") as stream:
        stream.write(b"{}\n")
        for _ in range(3):
            stream.write(orjson.dumps(row, option=orjson.OPT_APPEND_NEWLINE))

    def strip_lines():
        with zstd.open(path, "rb") as stream:
            header = orjson.loads(stream.readline())
            messages = []
            for line in stream:
                line = line.strip()
                messages.append(orjson.loads(line))
            header["messages"] = messages
            return header

    expected = {"messages": [row] * 3}
    assert _measure("strip lines", strip_lines) == expected
    assert _measure("read archive", lambda: read_session_archive(path)) == expected
