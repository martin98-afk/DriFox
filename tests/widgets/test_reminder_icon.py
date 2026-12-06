"""长驻通知在不同主题和像素比下应与原通知逐像素相同。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from qfluentwidgets import InfoBarIcon
from qfluentwidgets.components.widgets import info_bar

from app.widgets.cards import reminder_icon


def test_reminder_icon_pixels_and_svg_reuse(qapp, monkeypatch):
    original = info_bar.InfoIconWidget(InfoBarIcon.INFORMATION)
    cached = info_bar.InfoIconWidget(reminder_icon.ReminderIcon())
    accent = QColor("#3366cc")
    dark = False
    monkeypatch.setattr(info_bar, "isDarkTheme", lambda: dark)
    monkeypatch.setattr(info_bar, "themeColor", lambda: accent)
    monkeypatch.setattr(reminder_icon, "themeColor", lambda: accent)
    calls = []
    write_svg = reminder_icon.fluent_icons.writeSvg

    def track(*args, **kwargs):
        calls.append(True)
        return write_svg(*args, **kwargs)

    monkeypatch.setattr(reminder_icon.fluent_icons, "writeSvg", track)

    def pixels(widget, scale):
        image = QImage(
            round(widget.width() * scale), round(widget.height() * scale), QImage.Format_ARGB32_Premultiplied
        )
        image.setDevicePixelRatio(scale)
        image.fill(Qt.transparent)
        widget.render(image)
        return image

    try:
        for scale in (1, 1.25, 1.5, 2):
            assert pixels(original, scale) == pixels(cached, scale)
        # 原图标每次绘制都着色，缓存图标在同一主题只额外着色一次。
        assert len(calls) == 5
        before = pixels(cached, 1)
        accent = QColor("#cc8833")
        assert pixels(original, 1) == pixels(cached, 1)
        assert pixels(cached, 1) != before
        assert len(calls) == 7
        dark = True
        assert pixels(original, 1.5) == pixels(cached, 1.5)
        assert len(calls) == 9

        # 插件热加载后可替换实际绘制函数；已缓存的图标也应立即走新后端。
        draws = []
        draw_svg = reminder_icon.fluent_icons.drawSvgIcon

        def plugin_draw(source, painter, rect):
            draws.append(source)
            draw_svg(source, painter, rect)

        monkeypatch.setattr(reminder_icon.fluent_icons, "drawSvgIcon", plugin_draw)
        assert pixels(original, 2) == pixels(cached, 2)
        assert len(draws) == 2 and draws[0] == draws[1]
    finally:
        original.deleteLater()
        cached.deleteLater()
