"""9 MiB 图片跨持久化边界时，避免完整原图、base64 和解码副本同时驻留。"""

import base64
import hashlib
import tracemalloc
from collections import OrderedDict

import pytest
from PIL import Image

from plugins.session_storage.store import session_repository as store
from plugins.session_storage.utils import image_utils as images


@pytest.mark.perf
def test_large_image_peak(tmp_path, monkeypatch):
    if tracemalloc.is_tracing():
        pytest.skip("已有全局分配跟踪，不能重置其它测量的峰值")
    monkeypatch.setattr(images, "_COMPRESS_CACHE", OrderedDict())
    monkeypatch.setattr(store, "_REVIVE_CACHE", OrderedDict())
    folder = tmp_path / "screenshots" / "persisted" / "s"
    folder.mkdir(parents=True)
    file = folder / "test.bmp"
    with Image.new("RGB", (2048, 1536), (15, 23, 42)) as bmp:
        bmp.save(file)
    raw = file.read_bytes()
    name = hashlib.sha1(raw).hexdigest()[:16] + ".bin"
    file.rename(folder / name)
    uri = "data:image/bmp;base64," + base64.b64encode(raw).decode("ascii")
    expected = images.compress_data_uri(uri)
    images._COMPRESS_CACHE.clear()
    ref = {"session_id": "s", "file": name, "meta": "image/bmp;base64"}
    data = [{"content": [{"type": "image_ref", "image_ref": ref}]}]
    tracemalloc.start()
    try:
        actual = store.revive_vision_image_refs(data, tmp_path)[0]["content"][0]["image_url"]["url"]
        revive_peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.reset_peak()
        original = [{"content": [{"type": "image_url", "image_url": {"url": uri}}]}]
        restored = images.revoke_vision_blocks(original, "s", str(tmp_path))
        revoke_peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert actual == expected
    assert restored == 1 and original[0]["content"][0]["image_ref"] == ref
    print(f"revive_peak={revive_peak / 2**20:.2f} MiB revoke_peak={revoke_peak / 2**20:.2f} MiB")
    assert revive_peak < 2 * len(raw)
    assert revoke_peak < 2 * 1024 * 1024
