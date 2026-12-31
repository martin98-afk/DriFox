"""流式复用必须与直接计算图片字典字符串的指纹一致。"""

import pytest

from plugins.qt_frontend.widgets.render import RenderCtx
from plugins.qt_frontend.widgets.render.block_render import block_key
from plugins.qt_frontend.widgets.render.blocks import KIND_IMAGE, fingerprint


@pytest.mark.parametrize("kind", ["image_url", "input_image", "image"])
def test_image_key_tracks_same_length_edits_and_reordering(kind):
    image = {"url": "first", "detail": "low"}
    block = {"type": kind, "image_url": image}

    def check(compact=False):
        ctx = RenderCtx(compact=compact)
        expected = (KIND_IMAGE, fingerprint("image", str(image), compact))
        for completed in (False, False, True, True):
            assert block_key(block, ctx, completed) == expected
        return expected

    keys = [check()]
    image["url"] = "other"
    keys.append(check())
    image["detail"] = "max"
    keys.append(check())
    image["url"] = image.pop("url")
    keys.extend([check(), check(True)])
    assert len(set(keys)) == len(keys)


@pytest.mark.parametrize("tail", ["AAAA", "中文", "'", '"', "\\", "\n", "\x00", "\x7f"])
def test_image_key_with_large_payload(tail):
    url = "data:image/png;base64," + "A" * (256 * 1024) + tail
    for image in [{"url": url}, {"detail": "high", "url": url}, {"url": url, "detail": "低"}, {"url": url, "data": {}}]:
        block = {"type": "image_url", "image_url": image}
        for compact in (True, False):
            expected = (KIND_IMAGE, fingerprint("image", str(image), compact))
            ctx = RenderCtx(compact=compact)
            assert block_key(block, ctx, True) == expected
            assert block_key(block, ctx, True) == expected


def test_nested_metadata_keeps_tracking_in_place_changes():
    image = {"url": "abc", "extra": {"label": "a"}}
    block = {"type": "image_url", "image_url": image}
    ctx = RenderCtx()
    first = block_key(block, ctx, False)
    image["extra"]["label"] = "b"
    assert first != block_key(block, ctx, False)
