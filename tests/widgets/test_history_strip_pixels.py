"""行带映射要与按行设置 DPR 后在原位置绘图逐像素一致。"""

from collections import Counter

import pytest
from PyQt5.QtCore import QPointF, QRect
from PyQt5.QtGui import QImage, QPainter

from plugins.qt_frontend.widgets.history_scene import RasterScene, RowCache


@pytest.mark.parametrize("ratio", [1.0, 1.25, 1.5, 1.75, 2.0, 3.0])
@pytest.mark.parametrize("fmt", [QImage.Format_ARGB32_Premultiplied, QImage.Format_RGBA8888_Premultiplied])
def test_history_strips_match_source(qapp, ratio, fmt):
    width, height = 237, 397
    image = QImage(width, height, fmt)
    image.fill(0x80102040)
    for y in range(height):
        image.setPixel(y % width, y, 0xFF7040DA)
        image.setPixel(width - 1, y, 0xFFABCDEF)
    pixels = image.constBits()
    assert pixels is not None
    data = pixels.asstring(image.sizeInBytes())
    scene = RasterScene(memoryview(data), width, height, fmt, incremental=True)
    users = Counter({strip: 2 for _, _, strip in scene.commands})

    def render(clip, *, original=False, cache=None):
        target = QImage(width + 64, height + 64, QImage.Format_ARGB32_Premultiplied)
        target.setDevicePixelRatio(ratio)
        target.fill(0xFF123456)
        painter = QPainter(target)
        try:
            painter.translate(7, 9)
            painter.setClipRect(clip)
            if original:
                for y, end, _ in scene.commands:
                    part = image.copy(0, y, width, end - y)
                    part.setDevicePixelRatio(ratio)
                    painter.drawImage(QPointF(0, y / ratio), part)
            else:
                scene.paint(painter, clip, width, ratio, cache)
        finally:
            painter.end()
        return target

    for clip in (QRect(0, 0, width, height), QRect(5, int(128 / ratio) - 7, 32, 84)):
        expected = render(clip, original=True)
        for cache in (None, RowCache(users), RowCache(users, adaptive=True)):
            assert render(clip, cache=cache) == expected
            assert render(clip, cache=cache) == expected
            if cache is not None:
                assert cache.used <= cache.budget
                cache.clear()
                assert not cache.rows and not cache.images


def test_large_strip_preserves_native_pixels_and_multi_frame_decode():
    from plugins.qt_frontend.widgets.history_scene import _Strip, codec

    pixels = bytes(range(256)) * 2048
    encoded = codec.compress(pixels, level=1)
    assert _Strip(encoded).decompress(len(pixels)) == pixels
    # 即使尺寸提示不完整，也不能交给 Qt 截断后的字节。
    assert _Strip(encoded).decompress(len(pixels) - 8) == pixels
    if hasattr(codec, "ZstdDecompressor"):
        both = encoded + codec.compress(b"end", level=1)
        assert _Strip(both).decompress(len(pixels) + 3) == pixels + b"end"
        with pytest.raises(codec.ZstdError):
            _Strip(encoded[:-1]).decompress(len(pixels))


def test_adaptive_scroll_reuses_only_recent_rows_and_respects_limits():
    from plugins.qt_frontend.widgets.history_scene import _Strip, codec

    size = 512 * 1024
    resources = [_Strip(codec.compress(bytes([n]) * size)) for n in range(20)]
    users = Counter(resources)
    cache = RowCache(users, adaptive=True)
    for row in resources:
        cache.read(row, size)
    assert not cache.rows and cache.used == 0
    for row in resources:
        cache.read(row, size)
    assert cache.budget == cache.used == 8 * 1024 * 1024
    for row in resources[-10:]:
        assert cache.read(row, size)[1][0] == resources.index(row)
    assert cache.hits == 10
    cache.clear()
    assert cache.budget == 2 * 1024 * 1024
    assert not cache.rows and not cache.images and cache.used == 0
    cache.read(resources[-1], size)
    assert not cache.rows

    small = RowCache(users, budget=size, adaptive=True)
    for row in resources * 2:
        small.read(row, size)
    assert small.peak == small.budget == size
    small.clear()
    assert small.budget == size
