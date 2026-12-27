"""模拟工作台、文件树和菜单重复绘制同组图标。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QRect, Qt
from PyQt5.QtGui import QImage, QPainter

from plugins.qt_frontend.utils.app_icon import AppIcon


@pytest.mark.perf
def test_tinted_toolbar_paint(qapp):
    icons = [key.icon(color="#5599ed") for key in (AppIcon.FOLDER, AppIcon.SEARCH, AppIcon.SYNC, AppIcon.MORE)]
    target = QImage(800, 32, QImage.Format_ARGB32_Premultiplied)
    target.setDevicePixelRatio(2.0)
    samples = []
    for _ in range(60):
        target.fill(Qt.transparent)
        painter = QPainter(target)
        start = perf_counter()
        for i in range(24):
            icons[i % len(icons)].paint(painter, QRect(i * 16, 0, 16, 16))
        painter.end()
        samples.append(1000 * (perf_counter() - start))
    assert any(target.pixelColor(i, j).alpha() > 0 for i in range(32) for j in range(32))
    print(f"绘制 24 个主题图标 中位 {median(samples[5:]):.3f} ms  最大 {max(samples[5:]):.3f} ms")
