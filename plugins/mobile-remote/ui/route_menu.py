"""线路选择器。保留 QMenu 原有的键盘导航、屏幕边界处理和关闭行为。"""

import logging
import sys
from functools import partial

from PyQt5.QtCore import QPoint, QRect, QRectF, Qt
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QRegion
from PyQt5.QtWidgets import QApplication, QMenu, QWidget, QWidgetAction

from .appearance import icon, theme_colors


class _RouteRow(QWidget):
    def __init__(self, menu, action, glyph, hint, current, danger):
        super().__init__(menu)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedSize(282, 54 if hint else 37)
        self.action = action
        self.hint = hint
        self.current = current
        self.setAccessibleName("，".join(filter(None, (action.text(), hint, "当前线路" if current else ""))))
        ink, self.dim, _, _, blue, self.tint, _, _, red = menu.colors
        self.ink = red if danger else blue if current else ink
        self.glyph = icon(glyph, red if danger else blue if hint or current else self.dim, 19)
        self.check = icon("check", blue, 18) if current else None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        hover = self.parentWidget().activeAction() is self.action
        if hover or self.current:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self.tint if self.current else self.parentWidget().hover))
            painter.drawRoundedRect(self.rect().adjusted(0, 1, 0, -1), 9, 9)
        mid = self.height() // 2
        painter.drawPixmap(12, mid - 10, self.glyph)
        if self.check:
            painter.drawPixmap(self.width() - 29, mid - 9, self.check)
        font = self.font()
        font.setPixelSize(14 if self.hint else 13)
        font.setWeight(QFont.DemiBold if self.hint else QFont.Normal)
        painter.setFont(font)
        painter.setPen(QColor(self.ink))
        width = self.width() - (78 if self.current else 56)
        text = QFontMetrics(font).elidedText(self.action.text(), Qt.ElideMiddle, width)
        painter.drawText(QRect(42, mid - (20 if self.hint else 10), width, 20), Qt.AlignVCenter, text)
        if self.hint:
            font.setWeight(QFont.Normal)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor(self.dim))
            painter.drawText(QRect(42, mid + 1, width, 19), Qt.AlignVCenter, self.hint)
        painter.end()


class RouteMenu(QMenu):
    RADIUS = 14

    def __init__(self, parent, dark):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAccessibleName("切换线路")
        self.colors = theme_colors(dark)
        self.hover = "#303c4c" if dark else "#f1f5fb"
        _, _, panel, border, *_ = self.colors
        self.setStyleSheet(f"""
            QMenu {{ padding: 6px; background: {panel}; border-radius: {self.RADIUS}px; border: 1px solid {border}; }}
            QMenu::separator {{ margin: 5px 10px; height: 1px; background: {border}; }}
        """)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 样式表只画内层，窗口形状和命中范围也要随菜单高度一起裁剪。
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self.RADIUS, self.RADIUS)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def showEvent(self, event):
        super().showEvent(event)
        if sys.platform != "darwin" or QApplication.platformName() != "cocoa":
            return
        # macOS 合成时还会绘制 NSWindow 的底色。仅使用弹出后已有的窗口句柄，
        # 避免提前创建原生视图，干扰 Qt 的菜单关闭和鼠标释放。
        handle = self.windowHandle()
        if handle is None or not self.isVisible():
            return
        try:
            import objc
            from AppKit import NSColor

            view = objc.objc_object(c_void_p=int(handle.winId()))
            window = view.window() if view is not None else None
            if window is not None:
                window.setOpaque_(False)
                window.setBackgroundColor_(NSColor.clearColor())
                window.setHasShadow_(False)
        except Exception:
            logging.getLogger(__name__).debug("未能清除系统菜单底色，保留 Qt 圆角遮罩", exc_info=True)

    def option(self, title, glyph, callback, hint="", *, current=False, danger=False):
        action = QWidgetAction(self)
        action.setText(title)
        action.setDefaultWidget(_RouteRow(self, action, glyph, hint, current, danger))
        action.triggered.connect(callback)
        self.addAction(action)


def show_routes(page):
    svc = page._service
    menu = RouteMenu(page, page._dark)
    opened, _, _ = svc.tunnel.snapshot()
    running = svc.running()
    lan = running and svc.host == "0.0.0.0"
    current = ""
    if opened:
        current = "auto" if svc.tunnel.automatic is True else svc.tunnel.route
    elif lan:
        current = "lan"
    elif running and page._fixed_url and page._connection_mode in (None, "custom"):
        current = "custom"

    if page._mode != "locked":
        routes = [
            ("auto", "自动选择", "auto", "专网无设备在线时自动开启公网"),
            ("lan", "同一 Wi-Fi", "wifi", "通过可信局域网直接连接"),
            ("serve", "Tailscale Serve", "lock", "仅限同一专网内的设备"),
            ("funnel", "Tailscale Funnel", "globe", "通过公网 HTTPS 地址访问"),
        ]
        if page._fixed_url:
            routes.append(("custom", "固定 HTTPS 地址", "link", "使用高级设置中配置的地址"))
        for key, title, glyph, hint in routes:
            menu.option(title, glyph, partial(page._connect, key), hint, current=key == current)
    if lan:
        menu.addSeparator()
        for url in page._local_urls:
            menu.option(url, "link", partial(page._select_local, url), current=url == page._local_url)
        menu.option("关闭局域网访问", "monitor", partial(page._connect, "local"))
    elif opened:
        menu.addSeparator()
        menu.option("关闭当前共享", "monitor", page._close_tunnel)
    menu.addSeparator()
    if running:
        menu.option("复制本机地址", "copy", partial(page._copy, f"http://127.0.0.1:{svc.port}/"))
        menu.option("停止服务…", "power", page._stop_box.show, danger=True)
    else:
        menu.option("仅在本机开启", "monitor", partial(page._connect, "local"))

    anchor = page._switch
    menu.popup(anchor.mapToGlobal(QPoint(anchor.width() - menu.sizeHint().width(), anchor.height() + 6)))
