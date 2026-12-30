"""Render both Codex assets through the Qt path used by provider icons."""

from pathlib import Path

import pytest
from PyQt5.QtGui import QIcon


@pytest.mark.parametrize("icon_dir", ["icons", "icons_light"])
@pytest.mark.parametrize("size", [15, 24])
def test_codex_icon_has_intact_background_and_glyph(qapp, icon_dir, size):
    root = Path(__file__).resolve().parents[2]
    path = root / "plugins/system-providers/providers" / icon_dir / "openai-codex.svg"
    pixmap = QIcon(str(path)).pixmap(size, size)
    assert not pixmap.isNull()
    image = pixmap.toImage()
    mid = size // 2
    for x, y in ((mid, 0), (0, mid), (size - 1, mid), (mid, size - 1)):
        assert image.pixelColor(x, y).getRgb() == (255, 255, 255, 255)
    center = image.pixelColor(mid, mid)
    assert center.alpha() == 255 and center.blue() > center.red()
