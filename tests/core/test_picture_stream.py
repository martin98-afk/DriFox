"""大图保存与预览的兼容性，覆盖跨块、旧值和文件消失。"""

import base64
import binascii
import hashlib
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from PyQt5.QtGui import QImage

from plugins.qt_frontend.widgets import image_gallery as gallery
from plugins.storage_backend.store import session_repository as store
from plugins.storage_backend.utils import image_utils as images


@pytest.mark.parametrize("cut", [0, 3, 7, 8, 15, 17, 26])
def test_decode_across_legacy_delimiters(monkeypatch, cut):
    monkeypatch.setattr(images, "_DIGEST_CHUNK", 8)
    raw = bytes(range(37))
    encoded = base64.b64encode(raw).decode("ascii")
    encoded = encoded[:cut] + "\n \t!?*" + encoded[cut:]
    assert b"".join(images.iter_decoded_image("data:," + encoded, 6)) == raw
    # 尾部填充后仍有字符时，分块解码须与当前解释器的整串解码行为一致。
    malformed = encoded + "AQID"
    try:
        expected = base64.b64decode(malformed)
    except binascii.Error:
        with pytest.raises(binascii.Error):
            b"".join(images.iter_decoded_image(malformed, 0))
    else:
        assert b"".join(images.iter_decoded_image(malformed, 0)) == expected


def test_save_reuses_only_published_files(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_IMAGE_STEMS", OrderedDict())
    raw = bytes(range(256)) * 1025
    url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    name = hashlib.sha1(raw).hexdigest()[:16] + ".png"
    first = tmp_path / "first"
    second = tmp_path / "second"
    for folder in (first, first, second):
        assert store._persist_inline_image(url, folder, {}) == (name, "image/png;base64")
        assert (folder / name).read_bytes() == raw
    (first / name).unlink()
    store._persist_inline_image(url, first, {})
    assert (first / name).read_bytes() == raw
    assert not list(tmp_path.rglob("*.tmp"))
    assert all(isinstance(k, bytes) and len(k) == 32 for k in store._IMAGE_STEMS)


def test_failed_final_group_does_not_publish_partial_data(tmp_path):
    broken = "data:image/png;base64," + "A" * (128 * 1024 + 1)
    block = {"type": "image_url", "image_url": {"url": broken}}
    messages = [{"content": [block]}]
    store._persist_vision_image_blocks_impl(messages, "s", tmp_path)
    assert messages[0]["content"][0] is block
    assert not any(item.is_file() for item in tmp_path.rglob("*"))


def test_preview_preserves_pixels_and_public_key(tmp_path):
    path = tmp_path / "preview.bmp"
    image = QImage(513, 319, QImage.Format_RGB32)
    image.fill(0xFF0ABC78)
    assert image.save(str(path))
    uri = "data:image/bmp;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    uri = uri[:131070] + " \n旧" + uri[131070:]
    assert gallery.read_preview_image(None, uri) == image
    assert gallery.PreviewImage(data_uri=uri).key == "data:" + hashlib.sha1(uri.encode()).hexdigest()


def test_inline_gallery_reuses_identical_content_without_rehash(monkeypatch):
    uri = "data:image/png;base64," + "A" * (512 * 1024)
    other = "data:image/png;base64,QQ=="
    blocks = [{"type": "input_image", "image_url": url} for url in (other, uri, uri[:-1] + "A")]
    host = SimpleNamespace(_message_batch=[[{"role": "assistant", "content": blocks}]])
    monkeypatch.setattr(gallery, "_data_digest", lambda _: pytest.fail("内部比较不需要完整摘要"))
    items, index = gallery.build_session_gallery(host, None, uri)
    assert items and [item.data_uri for item in items] == [other, uri]
    assert index == 1


@pytest.mark.parametrize("kind", ["png", "jpg", "gif", "webp"])
def test_direct_attachment_matches_uri_storage(tmp_path, monkeypatch, kind):
    from plugins.storage_backend.utils import attachments as dependencies
    from plugins.qt_frontend.widgets.conversation import helpers

    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    path = tmp_path / f"原图.{kind}"
    raw = bytes(range(255)) * 1025
    path.write_bytes(raw)
    uri = helpers.image_path_to_data_uri(str(path))
    assert uri
    original = helpers.persist_original_attachment(str(path), "sent")
    assert original
    expected = [{"content": [{"type": "image_url", "image_url": {"url": uri}}]}]
    store._persist_vision_image_blocks_impl(expected, "sent", tmp_path)
    assert original == expected[0]["content"][0]
    assert (tmp_path / "screenshots" / "persisted" / "sent" / original["image_ref"]["file"]).read_bytes() == raw


def test_storage_failure_still_sends_image(tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin

    def fail(*args):
        raise OSError("read only")

    monkeypatch.setattr(store, "persist_image_chunks", fail)
    monkeypatch.setattr(store, "_persist_vision_image_blocks_impl", fail)
    path = tmp_path / "small.png"
    path.write_bytes(b"abc")
    result = AttachmentInputMixin()._encode_image_attachments_to_multimodal("文本", [str(path)], "vision", session_id="sent")
    assert result == [
        {"type": "text", "text": "文本"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}},
    ]


def test_direct_attachment_respects_threshold_and_aborted_stream(tmp_path):
    from plugins.qt_frontend.widgets.conversation import helpers

    def failed():
        yield b"partial"
        raise OSError("incomplete")

    with pytest.raises(OSError):
        store.persist_image_chunks(failed(), "image/png", "s", tmp_path)
    assert not list((tmp_path / "screenshots" / "persisted" / "s").iterdir())
    path = tmp_path / "threshold.png"
    with path.open("wb") as stream:
        stream.truncate(8 * 1024 * 1024)
    assert helpers.persist_original_attachment(str(path), "s") is None


def test_attachment_service_rejects_foreign_destination(tmp_path, monkeypatch):
    from plugins.qt_frontend.dependencies import attachments
    from plugins.storage_backend.utils import attachments as impl

    monkeypatch.setattr(impl, "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    uri = "data:image/png;base64,YWJj"
    assert attachments.inline_block(uri, "../other")["type"] == "image_url"
    outside = tmp_path / "other"
    outside.mkdir()
    try:
        (tmp_path / "screenshots").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert attachments.inline_block(uri, "sent")["type"] == "image_url"
    assert not list(outside.iterdir())
