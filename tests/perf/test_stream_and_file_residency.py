"""离线对照。只测场景内 Python 分配量或 HTML 大小，不把它们当成进程 RSS。"""

import base64
import sys
import tracemalloc
from importlib import import_module
from statistics import median
from timeit import repeat

import pytest

from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message
from plugins.qt_frontend.widgets.render import cache as cache_module
from plugins.qt_frontend.widgets.render.blocks import KIND_TEXT, BlockRender
from plugins.qt_frontend.widgets.render.cache import SegmentPrefix

pytestmark = pytest.mark.perf
_MIB = 1024**2
engine = import_module("plugins.system-core.tools._file_edit_v2")
ft = import_module("plugins.system-core.tools.file_tools")


def _memory(action):
    if tracemalloc.is_tracing():
        pytest.skip("需要独立的 tracemalloc 计数器")
    tracemalloc.start(1)
    try:
        result = action()
        current, peak = tracemalloc.get_traced_memory()
        return result, current, peak
    finally:
        tracemalloc.stop()


def test_file_versions(tmp_path, monkeypatch):
    # 模拟不同版本的日志。构造输入的临时分配只影响峰值。
    body = b"".join(f"{i:08d} action=read completed elapsed={i % 233}ms\n".encode() for i in range(25000))
    path = tmp_path / "log"

    def populate():
        store = engine.Store()
        for i in range(16):
            raw = bytes([i]) + body
            store.issue((), path, raw, [(1, 500)])
            store.fingerprint(raw)
        return store

    with monkeypatch.context() as local:
        local.setattr(engine, "_pack", lambda raw: raw)
        reference, before, _ = _memory(populate)
    actual, after, _ = _memory(populate)
    assert len(reference.refs) == len(actual.refs) == 16 and actual.size == reference.size
    for a, b in zip(actual.refs, reference.refs, strict=True):
        assert actual.find((), path, a) == reference.find((), path, b)
    print(f"16 versions retained {before / _MIB:.2f} -> {after / _MIB:.2f} MiB")
    assert after < before * 0.60


def test_image_peak(tmp_path):
    path = tmp_path / "image.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 32768)

    def whole():
        raw = path.read_bytes()
        return base64.b64encode(raw).decode("utf-8")

    def chunks():
        with path.open("rb") as stream:
            return ft._encode_image(stream, stream.read(12))[0]

    reference, _, before = _memory(whole)
    result, _, after = _memory(chunks)
    print(f"image peak {before / _MIB:.2f} -> {after / _MIB:.2f} MiB")
    assert result == reference and after < before * 0.85


def test_page_validation_peak():
    raw = b"print('data')\r\n" * 250000 + "🦊".encode()
    assert len(raw) < engine.MAX_BYTES
    _, _, before = _memory(lambda: bool(engine.decode(raw)))
    valid, _, after = _memory(lambda: engine.editable_utf8(raw))
    print(f"UTF-8 check peak {before / _MIB:.2f} -> {after / _MIB:.2f} MiB")
    assert valid and after < before * 0.1


def test_stream_revisions(monkeypatch):
    def rewrite():
        cache = BlockCache()
        ctx = RenderCtx(streaming=True)
        result = None
        for i in range(100):
            blocks = [{"type": "text", "text": "文本" * 10000 + str(i)}, {"type": "text", "text": "尾"}]
            result = render_message(blocks, ctx, cache=cache)
        return result, sum(sys.getsizeof(item.html) for item in cache._items.values())

    with monkeypatch.context() as local:
        local.setattr(cache_module, "_SWEEP_BYTES", sys.maxsize)
        reference, before = rewrite()
    actual, after = rewrite()
    print(f"100 rewrites HTML {before / _MIB:.2f} -> {after / _MIB:.2f} MiB")
    assert reference == actual and after < before / 4


def test_stream_prefix_reuse():
    cache = BlockCache()
    keys = tuple(str(i) for i in range(800))
    for key in keys:
        cache.put(key, BlockRender(KIND_TEXT, key, key))
    prefix = SegmentPrefix("正文", False, (), 0, keys, 0)

    def walk():
        cache._recent = None
        return cache.resume(prefix, (), 0)

    def reuse():
        return cache.resume(prefix, (), 0)

    assert walk() == reuse()
    before, after = [median(repeat(run, number=500, repeat=5)) for run in (walk, reuse)]
    print(f"800 paragraphs x500 {1000 * before:.2f} -> {1000 * after:.2f} ms")
