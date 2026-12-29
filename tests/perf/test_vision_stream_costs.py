"""离线回放大图指纹、截图和多图注入。输入及模型请求不计入峰值。"""

import base64
import tracemalloc
from collections import OrderedDict
from statistics import median
from time import perf_counter

import pytest
from PIL import Image

from tests.core.test_vision_injection import _make_vision_worker, _read_result_with_image, _read_result_with_path

pytestmark = pytest.mark.perf


def _measure(label, operation, repeats=5):
    if tracemalloc.is_tracing():
        pytest.skip("已有全局分配跟踪")
    timings = []
    for _ in range(repeats):
        start = perf_counter()
        operation()
        timings.append((perf_counter() - start) * 1000)
    tracemalloc.start()
    try:
        result = operation()
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"{label} median={median(timings):.3f} ms peak={peak / 2**20:.3f} MiB retained={retained / 2**20:.3f} MiB")
    return result, peak


def test_repeated_image_key():
    from plugins.qt_frontend.widgets.render import RenderCtx
    from plugins.qt_frontend.widgets.render.block_render import _block_key_uncached, block_key

    ctx = RenderCtx(streaming=True)
    image = {"url": "data:image/png;base64," + "A" * (4 << 20), "detail": "high"}
    block = {"type": "image_url", "image_url": image}
    expected = _block_key_uncached(block, ctx, True)
    assert block_key(block, ctx, True) == expected
    key, peak = _measure("image_key", lambda: block_key(block, ctx, True), 15)
    assert key == expected
    assert peak < 64 * 1024


def test_batch_and_screenshot(monkeypatch, tmp_path):
    from plugins.conversation_engine.core.workers import chat_worker
    from plugins.session_storage.store import session_repository
    from plugins.session_storage.utils import image_utils
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    monkeypatch.setattr(chat_worker, "resolve_model_capabilities", lambda cfg: {"supports_vision": True})
    monkeypatch.setattr(image_utils, "_COMPRESS_CACHE", OrderedDict())
    monkeypatch.setattr(ToolRegistry, "provides_image_tools", lambda self: {"read"})
    monkeypatch.setattr(session_repository, "_persist_vision_image_blocks_impl", lambda *args: None)

    def inject(results):
        worker = _make_vision_worker("gpt-4o")
        messages = [{"role": "user", "content": "看图"}]
        assert worker._try_inject_vision_content(results, messages)
        return messages[-1]["content"]

    frames = [_read_result_with_image(data="A" * (2 << 20))] * 24
    inject(frames[:1])
    output, peak = _measure("24_frames", lambda: inject(frames))
    assert len(output) == 5 and "已省略 20 张" in output[0]["text"]
    assert peak < 14 << 20
    path = tmp_path / "test.bmp"
    with Image.new("RGB", (2048, 1536), (15, 23, 42)) as bmp:
        bmp.save(path)
    expected = image_utils.compress_data_uri("data:image/bmp;base64," + base64.b64encode(path.read_bytes()).decode())

    def screenshot():
        image_utils._COMPRESS_CACHE.clear()
        return inject([_read_result_with_path(str(path))])

    output, peak = _measure("screenshot", screenshot)
    assert output[1]["image_url"]["url"] == expected
    assert peak < 18 << 20
