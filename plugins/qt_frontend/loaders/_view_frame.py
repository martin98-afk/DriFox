"""子进程按照设备像素绘制，宿主只接收限长、定格式的像素。"""

import time
from collections.abc import Buffer
from math import sqrt

from PyQt5.QtCore import QRect, QSize, Qt
from PyQt5.QtGui import QColor, QFont, QImage, QPalette
from PyQt5.QtWidgets import QApplication, QWidget

from drifox_zero.loaders._service_worker import encode
from drifox_zero.loaders.process_service import _Worker

_MAX_AXIS = 4096
_MAX_PIXELS = 4 * 1024 * 1024
_FORMAT = QImage.Format_ARGB32_Premultiplied
_TAG = "qt-argb32-v1"
# 光标只允许 Qt 的标准形状。拒绝隐藏、位图和自定义光标。
_CURSORS = frozenset(range(int(Qt.CursorShape.LastCursor) + 1)) - {int(Qt.CursorShape.BlankCursor)}


def _style_name():
    style = QApplication.style()
    return style.objectName() if style is not None else ""


def appearance():
    """白名单传递外观，避免调用通用卡片上下文导致项目、会话或宿主对象出现在子进程。"""
    from ..qt import isDarkTheme
    from ..utils.design_tokens import Colors, _get_global_font, get_ui_font_size, scale_font_size
    from ..utils.theme_manager import theme_manager

    colors = theme_manager.get_current_colors()
    palette = QApplication.palette()
    font = QApplication.font()

    return {
        "is_dark": isDarkTheme(),
        "font_family": _get_global_font(),
        "font_size": scale_font_size(get_ui_font_size()),
        "colors": {
            "text_primary": colors.get("text_primary", Colors.TEXT_PRIMARY),
            "text_secondary": colors.get("text_secondary", Colors.TEXT_SECONDARY),
        },
        "_qt": {
            "style": _style_name(),
            "font": font.toString(),
            "pixels": font.pixelSize(),
            "palette": [
                [palette.color(group, QPalette.ColorRole(role)).rgba() for role in range(QPalette.NColorRoles)]
                for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled)
            ],
        },
    }


def apply_appearance(style):
    from ..qt import Theme, setTheme

    dark = style["is_dark"]
    setTheme(Theme.DARK if dark else Theme.LIGHT, save=False)
    qt = style["_qt"]
    if qt["style"] and _style_name() != qt["style"]:
        QApplication.setStyle(qt["style"])
    font = QFont()
    if font.fromString(qt["font"]):
        if qt["pixels"] > 0:
            font.setPixelSize(qt["pixels"])
        QApplication.setFont(font)
    palette = QApplication.palette()
    for group, row in zip((QPalette.Active, QPalette.Inactive, QPalette.Disabled), qt["palette"], strict=True):
        for role, value in enumerate(row):
            palette.setColor(group, QPalette.ColorRole(role), QColor.fromRgba(value))
    QApplication.setPalette(palette)


def destination(size: QSize, source: QSize) -> QRect:
    """固有尺寸超过面板时等比缩小。空白边缘不属于控件，绘制和命中共用一个矩形。"""
    if source.width() > size.width() or source.height() > size.height():
        source = source.scaled(size, Qt.AspectRatioMode.KeepAspectRatio)
    return QRect(
        (size.width() - source.width()) // 2, (size.height() - source.height()) // 2, source.width(), source.height()
    )


def render(widget, ratio):
    width, height = widget.width(), widget.height()
    if not (1 <= width <= 16777215 and 1 <= height <= 16777215):
        raise ValueError("视图没有可绘制区域")
    scale = min(max(1, ratio), _MAX_AXIS / max(width, height), sqrt(_MAX_PIXELS / (width * height)))
    image = QImage(max(1, int(width * scale)), max(1, int(height * scale)), _FORMAT)
    if image.isNull():
        raise MemoryError("分配插件画面失败")
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    # 嵌入控件不绘制顶层窗口的默认底色。显式 autoFillBackground 和样式表仍由 Qt 处理。
    widget.render(image, flags=QWidget.DrawChildren)
    return image


def layout_metrics(widget, target):
    minimum = widget.minimumSizeHint().expandedTo(widget.minimumSize())
    preferred = widget.sizeHint().expandedTo(minimum)
    cursor = int((target or widget).cursor().shape())
    if cursor not in _CURSORS:
        cursor = int(Qt.CursorShape.ArrowCursor)
    return (
        widget.width(),
        widget.height(),
        minimum.width(),
        minimum.height(),
        preferred.width(),
        preferred.height(),
        cursor,
    )


def send_frame(channel, image, metrics):
    header = [_TAG, image.width(), image.height(), *metrics]
    channel.sendall(encode([True, header]))
    # constBits 在 sendall 返回前由 image 持有，避免经过 Base64 和 JSON 字符串。
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    channel.sendall(memoryview(bits))


def read_frame(channel, header, deadline):
    _, w, h, width, height, min_w, min_h, hint_w, hint_h, cursor = header
    if (
        not all(type(n) is int and n > 0 for n in (w, h, width, height))
        or not all(type(n) is int and 0 <= n <= 16777215 for n in (min_w, min_h, hint_w, hint_h))
        or type(cursor) is not int
        or cursor not in _CURSORS
        or max(width, height) > 16777215
        or max(w, h) > _MAX_AXIS
        or w * h > _MAX_PIXELS
        or abs(w * height - h * width) > max(width, height)
    ):
        raise ValueError("独立 UI 画面尺寸无效")
    image = QImage(w, h, _FORMAT)
    if image.isNull():
        raise MemoryError("分配插件画面失败")
    bits = image.bits()
    if bits is None or not isinstance(bits, Buffer):
        raise MemoryError("无法写入插件画面")
    bits.setsize(image.sizeInBytes())
    view = memoryview(bits)
    while view:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("独立 UI 画面接收超时")
        channel.settimeout(left)
        count = channel.recv_into(view)
        if not count:
            raise EOFError("独立 UI 画面传输中断")
        view = view[count:]
    return image, QSize(width, height), QSize(min_w, min_h), QSize(hint_w, hint_h), Qt.CursorShape(cursor)


class ViewWorker(_Worker):
    def _receive(self, deadline):
        result = super()._receive(deadline)
        # 仍在 Supervisor 的调用锁内，换代、回退或健康检查不能插入帧头与像素之间。
        if isinstance(result, list) and result and result[0] == _TAG:
            if len(result) != 10:
                raise ValueError("独立 UI 画面描述无效")
            return read_frame(self.channel, result, deadline)
        return result
