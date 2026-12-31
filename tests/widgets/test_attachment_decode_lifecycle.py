"""缩略图只保留可见区域，附件切换版本后丢弃迟到的结果。"""

import base64
import os
import struct

import pytest
from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QImage, QPainter, QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets import attachment_preview, image_gallery
from plugins.qt_frontend.widgets.attachment_thumbnails import _read_thumbnail
from plugins.qt_frontend.widgets.image_annotations import _compose_image
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox


def _save(path, width=320, height=180, color=Qt.red):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(color)
    assert image.save(str(path))
    return image


def test_inline_thumbnail_keeps_no_full_base64_copies(tmp_path):
    path = tmp_path / "大图.bmp"
    _save(path, 1600, 1200)
    uri = "data:image/bmp;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    uri = uri[:131070] + " \n" + uri[131070:]
    expected = _read_thumbnail(str(path), None, 2.0)

    class MeasuredURI(str):
        # 只检查这条 URI 的临时副本，避免把后台线程或首次导入的分配算进来。
        def __getitem__(self, key):
            result = super().__getitem__(key)
            assert len(result) < 2 * 1024 * 1024
            return result

        def split(self, *args, **kwargs):
            result = super().split(*args, **kwargs)
            assert all(len(part) < 2 * 1024 * 1024 for part in result)
            return result

    actual = _read_thumbnail(None, MeasuredURI(uri), 2.0)
    assert actual == expected
    assert actual.devicePixelRatio() == expected.devicePixelRatio() == 2


def test_thumbnail_accepts_unpadded_legacy_base64(tmp_path):
    path = tmp_path / "旧截图.bmp"
    _save(path, 86, 31)
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    assert encoded.endswith("=")
    uri = "data:image/bmp;base64," + encoded.rstrip("=")
    assert _read_thumbnail(None, uri, 1.0) == _read_thumbnail(str(path), None, 1.0)
    assert image_gallery.read_preview_image(None, uri) == QImage(str(path))


@pytest.mark.parametrize("orientation", [2, 3, 5, 6, 7, 8])
def test_phone_jpeg_orientation_matches_in_thumbnails_and_gallery(tmp_path, orientation):
    path = tmp_path / "手机照片.jpg"
    image = QImage(640, 320, QImage.Format_RGB32)
    image.fill(Qt.red)
    painter = QPainter(image)
    painter.fillRect(320, 0, 320, 320, Qt.blue)
    painter.end()
    assert image.save(str(path))
    # 合成只有方向标签的 EXIF，覆盖镜像、颠倒和 90° 旋转，不依赖外部图片。
    metadata = b"Exif\0\0II" + struct.pack("<HIHHHIHHI", 42, 8, 1, 0x112, 3, 1, orientation, 0, 0)
    raw = path.read_bytes()
    jpeg = raw[:2] + b"\xff\xe1" + struct.pack(">H", len(metadata) + 2) + metadata + raw[2:]
    path.write_bytes(jpeg)
    uri = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")

    original = image_gallery.read_preview_image(str(path), None)
    assert original.size() == (QSize(320, 640) if orientation >= 5 else QSize(640, 320))
    assert image_gallery.read_preview_image(None, uri) == original
    thumb = _read_thumbnail(str(path), None, 1.0)
    assert thumb.size() == (QSize(40, 80) if orientation >= 5 else QSize(160, 80))
    assert _read_thumbnail(None, uri, 1.0) == thumb
    assert (thumb.pixelColor(5, 5).red() > 128) == (original.pixelColor(5, 5).red() > 128)


@pytest.mark.parametrize("dpr", [1.0, 1.25, 2.0])
def test_wide_thumbnail_preserves_visible_pixels_and_center(tmp_path, dpr):
    path = tmp_path / "横幅.png"
    image = _save(path, 1001, 21)
    for x in range(image.width()):
        for y in range(image.height()):
            image.setPixel(x, y, 0xFF000000 + (x * 12345 + y * 23456) % 0xFFFFFF)
    assert image.save(str(path))
    expected = image.scaledToHeight(int(80 * dpr), Qt.SmoothTransformation)
    actual = _read_thumbnail(str(path), None, dpr)
    assert actual.width() <= 180 * dpr + 6
    assert actual.devicePixelRatio() == dpr
    trim, remainder = divmod(expected.width() - actual.width(), 2)
    assert not remainder and actual.width() >= 180 * dpr
    assert actual == expected.copy(trim, 0, actual.width(), expected.height())


def test_very_thin_image_is_cropped_before_enlargement(tmp_path, monkeypatch):
    path = tmp_path / "分隔条.png"
    image = _save(path, 2048, 8)
    for y in range(8):
        for x in range(1022, 1026):
            image.setPixel(x, y, 0xFF0000FF)
    assert image.save(str(path))
    scale = QImage.scaledToHeight

    def bounded_scale(source, height, mode):
        assert source.width() * height <= 32767 * source.height()
        return scale(source, height, mode)

    monkeypatch.setattr(QImage, "scaledToHeight", bounded_scale)
    actual = _read_thumbnail(str(path), None, 2.0)
    assert 360 <= actual.width() <= 366
    assert actual.pixelColor(actual.width() // 2, 80).blue() == 255
    assert actual.pixelColor(10, 80).red() == 255


@pytest.mark.parametrize("ratio,clipboard", [(1, False), (1, True), (2, True)])
def test_composing_without_marks_shares_pixels_until_write(ratio, clipboard):
    image = QImage(512, 288, QImage.Format_RGB32)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.blue)
    composed = _compose_image(image, [], keep_pixel_ratio=clipboard)
    assert composed.cacheKey() == image.cacheKey()
    assert composed.devicePixelRatio() == ratio
    composed.fill(Qt.red)
    assert image.pixelColor(0, 0).blue() == 255


@pytest.mark.parametrize("failure", ["replace", "delete", "transient"])
def test_failed_or_outdated_input_preview_can_recover(qtbot, monkeypatch, tmp_path, failure):
    path = tmp_path / "草稿.png"
    first = _save(path)
    started = []
    monkeypatch.setattr(attachment_preview._PreviewRead, "start", lambda job: started.append(job))
    owner = QWidget()
    qtbot.addWidget(owner)
    preview = attachment_preview.AttachmentPreview(str(path), 80, 8, owner)
    owner.show()
    assert len(started) == 1
    if failure == "replace":
        replacement = tmp_path / "新图.png"
        _save(replacement, color=Qt.blue)
        os.replace(replacement, path)
    elif failure == "delete":
        path.unlink()
    monkeypatch.setattr(attachment_preview, "load_preview_image", lambda _: None if failure == "transient" else first)
    started[0]._run()
    assert preview.pixmap() is None
    if failure == "delete":
        assert len(started) == 1
        _save(path, color=Qt.blue)
    if failure != "replace":
        preview.refresh()
    assert len(started) == 2
    monkeypatch.setattr(attachment_preview, "load_preview_image", QImage)
    started[1]._run()
    assert preview.pixmap().toImage() == QImage(str(path))


def test_hidden_gallery_skips_queued_decode_and_reopens_same_page(qtbot, monkeypatch):
    pending, decoded = [], []

    def queue(job, slot):
        job.finished.connect(slot)
        pending.append(job)

    def decode(path, data):
        decoded.append(path)
        result = QImage(120, 80, QImage.Format_RGB32)
        result.fill(Qt.green)
        return result

    monkeypatch.setattr(image_gallery.PreviewRead, "start", queue)
    monkeypatch.setattr(image_gallery, "read_preview_image", decode)
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.show()
    image = QPixmap(100, 60)
    image.fill(Qt.blue)
    gallery = [image_gallery.PreviewImage(pixmap=image), image_gallery.PreviewImage(path="2.png")]
    view = ImageLightbox(image, owner, gallery=gallery)
    view.show()
    assert view.step(1)
    view.hide()
    view.show()
    assert view.step(1)
    pending.pop(0)._run()
    assert not decoded and view.index == 0
    pending.pop(0)._run()
    assert decoded == ["2.png"] and view.index == 1
    view.close()
