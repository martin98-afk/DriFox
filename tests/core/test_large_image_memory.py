"""大图附件/历史恢复必须保持输出，并限制缓存和临时分配。"""

import base64
import hashlib
import sys
from collections import OrderedDict
from io import BytesIO

import pytest
from PIL import Image

from plugins.qt_frontend.widgets.conversation.helpers import image_path_to_data_uri
from plugins.session_storage.utils import image_utils as images


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(images, "_COMPRESS_CACHE", OrderedDict())


def test_large_attachment_and_history_keep_same_jpeg(tmp_path, monkeypatch):
    source = tmp_path / "large.bmp"
    with Image.new("RGB", (2048, 1536), (15, 23, 42)) as image:
        image.save(source)
    raw = source.read_bytes()
    old = "data:image/bmp;base64," + base64.b64encode(raw).decode("ascii")
    expected = images.compress_data_uri(old)
    assert expected.startswith("data:image/jpeg;base64,")
    images._COMPRESS_CACHE.clear()
    encode = base64.b64encode

    def bounded(data):
        assert len(data) < len(raw)
        return encode(data)

    monkeypatch.setattr(base64, "b64encode", bounded)
    assert images.persisted_image_uri(source, "image/bmp") == expected
    assert image_path_to_data_uri(str(source)) == expected


def test_qt_large_attachment_preserves_scale_and_format(tmp_path):
    source = tmp_path / "panorama.png"
    with Image.new("RGB", (4096, 256), (60, 120, 45)) as image:
        stream = BytesIO()
        image.save(stream, format="PNG")
    source.write_bytes(stream.getvalue().ljust(20 * 1024 * 1024, b"\0"))
    uri = image_path_to_data_uri(str(source))
    assert uri and uri.startswith("data:image/jpeg;base64,")
    with Image.open(BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as result:
        assert result.size == (2048, 128)


def test_failed_compression_keeps_original_mime_and_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(images, "_DEFAULT_LIMIT", 4)
    source = tmp_path / "old.gif"
    source.write_bytes(b"broken")
    assert images.persisted_image_uri(source, "image/gif") == "data:image/gif;base64,YnJva2Vu"
    assert not images._COMPRESS_CACHE


@pytest.mark.parametrize("cut", [None, 7, 131072, 131073])
def test_digest_across_base64_chunks_and_legacy_whitespace(cut):
    raw = bytes(range(255)) * 2048
    encoded = base64.b64encode(raw).decode("ascii")
    if cut is not None:
        encoded = encoded[:cut] + "\n " + encoded[cut:]
    header = "data:image/png;base64,"
    assert images._decoded_digest(header + encoded, len(header)) == hashlib.sha1(raw).hexdigest()[:16]


def test_cache_honors_bytes_and_recency(monkeypatch):
    one = "x" * 100
    monkeypatch.setattr(images, "_COMPRESS_CACHE_BYTES", 2 * sys.getsizeof(one))
    images._remember("a", one)
    images._remember("b", one)
    assert images._cached("a") == one
    images._remember("c", one)
    images._remember("d", one * 5)
    assert list(images._COMPRESS_CACHE) == ["a", "c"]


def test_thresholds_do_not_share_compressed_results(monkeypatch):
    monkeypatch.setattr(images, "_compress_impl", lambda uri, limit: str(limit))
    uri = "data:image/png;base64,QUJD"
    assert images.compress_data_uri(uri, 1) == "1"
    assert images.compress_data_uri(uri, 2) == "2"
