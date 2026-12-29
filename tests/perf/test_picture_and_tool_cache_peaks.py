"""用独立输入复查附件、预览及插件字节码的瞬时分配。"""

import base64
import hashlib
import json
import tracemalloc
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5.QtGui import QImage

from plugins.extension_host.loaders import _code_cache as cache
from plugins.qt_frontend.widgets import image_gallery as gallery
from plugins.qt_frontend.widgets.conversation.helpers import image_path_to_data_uri
from plugins.session_storage.store import session_repository as store

pytestmark = pytest.mark.perf
_MIB = 1024 * 1024


def _measure(label, operation):
    if tracemalloc.is_tracing():
        pytest.skip("已有全局分配跟踪")
    timings, peaks = [], []
    result = None
    for _ in range(6):
        tracemalloc.start()
        try:
            start = perf_counter()
            result = operation()
            timings.append((perf_counter() - start) * 1000)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    print(f"{label} median={median(timings[1:]):.2f} ms peak={max(peaks) / _MIB:.3f} MiB")
    assert max(peaks) < 2 * _MIB
    assert result is not None
    return result


def test_picture_save_and_read(tmp_path):
    path = tmp_path / "input.bmp"
    image = QImage(2048, 1536, QImage.Format_RGB32)
    image.fill(0xFF12EF32)
    assert image.save(str(path))
    raw = path.read_bytes()
    uri = "data:image/bmp;base64," + base64.b64encode(raw).decode("ascii")
    name = hashlib.sha1(raw).hexdigest()[:16] + ".bin"
    folders = iter(tmp_path / str(i) for i in range(6))
    _measure("新目录落盘", lambda: store._persist_inline_image(uri, next(folders), {}))
    for i in range(6):
        assert (tmp_path / str(i) / name).read_bytes() == raw
    assert _measure("重复保存", lambda: store._persist_inline_image(uri, tmp_path / "0", {}))[0] == name
    assert _measure("内嵌原图预览", lambda: gallery.read_preview_image(None, uri)) == image
    with path.open("ab") as stream:
        stream.truncate(30 * _MIB)
    jpeg = _measure("30 MiB 附件", lambda: image_path_to_data_uri(str(path)))
    assert jpeg and jpeg.startswith("data:image/jpeg;base64,")
    assert QImage.fromData(base64.b64decode(jpeg.split(",", 1)[1])).size() == image.size()


def test_repeated_gallery_selection():
    uri = "data:image/png;base64," + "A" * (12 * _MIB)
    first = {"type": "image_url", "image_url": {"url": uri}}
    second = {"type": "image_url", "image_url": {"url": "data:image/gif;base64,QQ=="}}
    host = SimpleNamespace(_message_batch=[[{"role": "assistant", "content": [first] * 12 + [second]}]])
    items, index = _measure("画廊打开", lambda: gallery.build_session_gallery(host, None, uri))
    assert index == 0 and items and len(items) == 2


@pytest.mark.parametrize("count", [1, 64])
def test_full_code_cache(tmp_path, monkeypatch, count):
    path = tmp_path / "cache.json"
    monkeypatch.setattr(cache, "_cache_path", lambda: path)
    entries = {f"{i:032x}": base64.b64encode(bytes([i]) * (6 * _MIB // count)).decode("ascii") for i in range(count)}
    assert _measure(f"8 MiB 编译缓存 {count} 项", lambda: cache._write_entries(entries))
    assert json.loads(path.read_bytes())["entries"] == entries


def test_direct_attachment_send(tmp_path, monkeypatch):
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin

    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    path = tmp_path / "local.png"
    raw = bytes(range(256)) * (7 * 4096)
    path.write_bytes(raw)
    sessions = iter(str(i) for i in range(6))

    class Host(AttachmentInputMixin):
        _current_session_id = ""

    host = Host()

    def send():
        host._current_session_id = next(sessions)
        return host._encode_image_attachments_to_multimodal("text", [str(path)], "vision")

    result = _measure("7 MiB 图片发送准备", send)
    assert result
    ref = result[1]["image_ref"]
    assert ref["session_id"] == "5"
    assert (tmp_path / "screenshots" / "persisted" / "5" / ref["file"]).read_bytes() == raw
