"""验证图片预算按压缩结果保留前缀，不因流式处理改变顺序或计数。"""

import base64
from collections import OrderedDict

import pytest

from plugins.conversation_engine.core.workers import model_exchange
from plugins.session_storage.utils import image_utils


@pytest.fixture
def batch(monkeypatch):
    monkeypatch.setattr(model_exchange._VisionBatch, "_IMAGE_LIMIT", 8)
    monkeypatch.setattr(model_exchange._VisionBatch, "_TOTAL_LIMIT", 12)
    return model_exchange._VisionBatch()


def test_exact_limit_uses_compressed_size_and_keeps_order(batch, monkeypatch, tmp_path):
    called = []

    def compress(mime, data):
        called.append(f"data:{mime};base64,{data}")
        return "data:image/jpeg;base64,YQ=="

    monkeypatch.setattr(image_utils, "compress_image_payload", compress)
    batch.add_encoded("image/gif", "QUJDREVG")
    batch.add_encoded("image/png", "Z" * 12)
    batch.add_encoded("image/png", "YQ==")
    batch.add_encoded("image/png", "Z" * 12)
    assert batch.uris == ["data:image/gif;base64,QUJDREVG", "data:image/jpeg;base64,YQ=="]
    assert called == ["data:image/png;base64," + "Z" * 12]
    assert batch.compressed == 1
    assert batch.omitted == 2

    with pytest.raises(OSError):
        batch.add_file(str(tmp_path / "missing.png"), "image/png")
    assert batch.omitted == 2
    batch.add_file(__file__, "image/png")
    assert batch.omitted == 3


def test_over_budget_first_image_is_still_sent(batch, monkeypatch):
    monkeypatch.setattr(image_utils, "compress_image_payload", lambda mime, data: None)
    batch.add_encoded("image/png", "A" * 16)
    batch.add_encoded("image/jpeg", "YQ==")
    assert batch.uris == ["data:image/png;base64," + "A" * 16]
    assert batch.omitted == 1 and not batch.compressed


def test_smaller_trailing_image_cannot_jump_the_queue(batch):
    batch.add_encoded("image/jpeg", "A" * 8)
    batch.add_encoded("image/png", "B" * 8)
    batch.add_encoded("image/gif", "YQ==")
    assert batch.uris == ["data:image/jpeg;base64," + "A" * 8]
    assert batch.omitted == 2


def test_file_fallback_matches_original_mime_and_padding(batch, monkeypatch, tmp_path):
    from tools.eol_guard import write_text_keep_eol

    monkeypatch.setattr(image_utils, "compress_image_bytes", lambda raw: None)
    path = tmp_path / "broken.webp"
    write_text_keep_eol(path, "abcdefg")
    batch.add_file(str(path), "image/webp")
    assert batch.uris == ["data:image/webp;base64,YWJjZGVmZw=="]
    assert not batch.omitted and not batch.compressed


@pytest.mark.parametrize("data", ["ab!", "a" * 7, "错误", "AA==", "AA== trailing", "A" * 11 + "!"])
def test_failed_payload_compression_preserves_input(data, monkeypatch):
    monkeypatch.setattr(image_utils, "_COMPRESS_CACHE", OrderedDict())
    monkeypatch.setattr(image_utils, "_DEFAULT_LIMIT", 1)
    assert image_utils.compress_image_payload("image/jpeg", data) is None
    assert not image_utils._COMPRESS_CACHE


def test_separated_body_uses_same_bytes_and_cache(monkeypatch):
    monkeypatch.setattr(image_utils, "_COMPRESS_CACHE", OrderedDict())
    monkeypatch.setattr(image_utils, "_DEFAULT_LIMIT", 1)
    raw = bytes(range(251)) * 1024
    data = base64.b64encode(raw).decode()
    data = data[:3] + "\n " + data[3:]
    uri = "data:image/gif;base64," + data
    calls = []

    def compressed(source, limit, size):
        assert source == raw
        calls.append(size)
        return "data:image/jpeg;base64,QQ=="

    monkeypatch.setattr(image_utils, "_compress_bytes", compressed)
    result = image_utils.compress_image_payload("image/gif", data)
    assert result == image_utils.compress_data_uri(uri, max_bytes=1)
    assert calls == [len(data)]
