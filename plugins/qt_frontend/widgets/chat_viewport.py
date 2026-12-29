"""正式会话的全高消息视口。标题、输入框和插件卡片仍由原布局分配空间。"""

from weakref import ref

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QBrush, QColor, QLinearGradient, QPainter
from PyQt5.QtWidgets import QApplication, QGraphicsOpacityEffect, QWidget, QWidgetItem


def reading_bounds(host, origin=0):
    """可阅读区的上、下沿。传入滚动值时返回消息列坐标，默认返回视口坐标。"""
    view = host.__dict__.get("_chat_viewport")
    end = origin + host.chat_scroll_area.viewport().height()
    if view is None:
        return origin, end
    return origin + view.top, end - view.bottom


def restored_offset(host, offset, height):
    """占位比实际消息高时，阅读点落在卡外就显示这条消息的最后一屏。"""
    view = host.__dict__.get("_chat_viewport")
    top = view.top if view is not None else 0
    if offset + height > top:
        return offset
    _, bottom = reading_bounds(host)
    return min(top, bottom - height)


class _SurfaceFade(QWidget):
    """纯色消息列保持原生滚动，不让透明度效果把不透明底色一起淡掉。"""

    def __init__(self, host):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()
        self.lower()

    def set_gradient(self, gradient, top_end, bottom_start):
        self._gradient = gradient
        self._top_end = top_end
        self._bottom_start = bottom_start
        self.update()

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.fillRect(0, 0, self.width(), self._top_end, self._gradient)
        painter.fillRect(0, self._bottom_start, self.width(), self.height() - self._bottom_start, self._gradient)
        painter.end()


class ChatViewport(QWidgetItem):
    """Qt 给出的 rect 是可阅读区。仅将滚动控件延伸到上下两端，避免每帧先缩后放。

    首尾留白跟随消息滚动，不能用 viewportMargins 裁掉。沿用原有容器高度与
    滚动上界的关系，流式贴底、离底阅读和懒加载仍由原逻辑负责。
    """

    TOP_FADE = 33
    BOTTOM_FADE = 43
    BOTTOM_GAP = 22

    def __init__(self, host):
        area = host.chat_scroll_area
        super().__init__(area)
        self._host = ref(host)
        self.top = self.bottom = self.search_gap = 0
        # 遮罩只挂在视口上，不能挂在可能长达数十万像素的历史消息列上。
        viewport = area.viewport()
        self._fade = QGraphicsOpacityEffect(viewport)
        self._fade.setOpacity(1.0)
        self._fade.setEnabled(False)
        viewport.setGraphicsEffect(self._fade)
        self._solid_fade = _SurfaceFade(host)
        self._fade_geometry = None
        area.verticalScrollBar().rangeChanged.connect(self.sync_fade)
        area.lower()
        # 右边只留原生滚动条的命中宽度。滚动条能一直拖到输入框旁的底端。
        root = host.layout()
        # 原生窗口按钮会盖住顶部的滑块，保留这段命中区给标题操作。
        self._before = QWidget(area)
        self._before.setFixedHeight(0)
        area.addScrollBarWidget(self._before, Qt.AlignmentFlag.AlignTop)
        self._right_margin = root.contentsMargins().right()
        self._gutter = 0
        self._composer_pad = 0
        index = root.indexOf(area)
        stretch = root.stretch(index)
        root.takeAt(index)
        root.insertItem(index, self)
        root.setStretch(index, stretch)
        host._session_bar.viewport_item = self
        self._sync_margins()

    def set_welcome_layout(self, active):
        host = self._host()
        if host is None:
            return
        root = host.layout()
        scrollbar = host.chat_scroll_area.verticalScrollBar()
        host.chat_scroll_area._stretch_short_chat = not active
        self._gutter = 0 if active else scrollbar.sizeHint().width()
        margins = root.contentsMargins()
        margins.setRight(self._right_margin + self._gutter)
        root.setContentsMargins(margins)
        self._composer_pad = 0
        if active:
            host._bottom_input_layout.setContentsMargins(10, 3, 10, 4)
            host._position_bottom_toolbar()
        else:
            self._sync_composer(host, host.width())

    def _sync_composer(self, host, width):
        # 输入框与整个对话区居中，右侧留白包含滚动条。面板自身另有 6px 底距。
        pad = max(14, min(34, round(width * 0.04)))
        if self._composer_pad != pad:
            self._composer_pad = pad
            host._bottom_input_layout.setContentsMargins(pad, 3, max(0, pad - self._gutter), 10)
            host._position_bottom_toolbar()

    def sync_fade(self):
        """实底只画两条同色渐变。透明背景仅衰减消息的 alpha，让壁纸原样透出。"""
        host = self._host()
        if host is None:
            return
        area = host.chat_scroll_area
        viewport = area.viewport()
        height = viewport.height()
        enabled = bool(self.top or self.bottom) and height > 0 and area.verticalScrollBar().maximum() > 0
        color = host._session_bar._base_color
        self._fade.setEnabled(enabled and color is None)
        self._solid_fade.setVisible(enabled and color is not None)
        if not enabled:
            return
        geometry = (height, self.top, self.bottom, color)
        if self._fade_geometry == geometry:
            return
        self._fade_geometry = geometry
        # 窗口较矮或输入卡片展开时，渐变带最多各占可读区的一半。
        half = max(0, height - self.top - self.bottom) // 2
        top_end = self.top + min(half, self.TOP_FADE)
        # 以输入框的边线为准，扣除视口下沿 2px 并计入输入区内上边距。
        edge = min(height, area.height() - self.bottom + host._bottom_input_layout.contentsMargins().top())
        bottom_start = edge - min(half, self.BOTTOM_FADE)
        gradient = QLinearGradient(0, 0, 0, height)
        tint = QColor(color) if color is not None else QColor(0, 0, 0)

        def stop(y, opacity):
            tint.setAlpha(255 - opacity if color is not None else opacity)
            gradient.setColorAt(min(1.0, max(0.0, y / height)), tint)

        if self.top:
            stop(0, 0)
            stop(top_end * 0.43, 28)
            stop(top_end * 0.58, 61)
        stop(top_end, 255)
        stop(bottom_start, 255)
        if self.bottom:
            stop(edge, 79)
            stop(bottom_start + (height - bottom_start) * 0.75, 26)
            stop(height, 15)
        if color is None:
            self._fade.setOpacityMask(QBrush(gradient))
        else:
            self._solid_fade.set_gradient(gradient, top_end, bottom_start)

    def set_search_gap(self, height):
        self.search_gap = height
        self._sync_margins()

    def _sync_margins(self):
        host = self._host()
        if host is None:
            return
        layout = host.chat_layout
        margins = layout.contentsMargins()
        top = self.top + max(self.TOP_FADE, self.search_gap + 8) if self.top else 0
        bottom = self.bottom + self.BOTTOM_GAP if self.bottom else 2
        if margins.top() != top or margins.bottom() != bottom:
            layout.setContentsMargins(margins.left(), top, margins.right(), bottom)

    def setGeometry(self, a0):
        host = self._host()
        if host is None:
            return
        rect = a0
        area = host.chat_scroll_area
        if host._welcome_layout_active:
            bounds = rect
        else:
            # 同步缩放或输入区重排时，QBoxLayout 的旧 geometry 可能已被 invalidate。
            # 以宿主实际内容矩形计算全高，防止这时把输入区预留量写成零。
            bounds = host.contentsRect().marginsRemoved(host.layout().contentsMargins())
            bounds.adjust(0, 0, self._gutter, 0)
            self._sync_composer(host, bounds.width())
        top = max(0, rect.top() - bounds.top())
        bottom = max(0, bounds.bottom() - rect.bottom())
        changed = (top, bottom) != (self.top, self.bottom)
        follow = changed and min(self.bottom, bottom) > 0 and host._should_follow_bottom() and host._is_view_at_bottom()
        self.top, self.bottom = top, bottom
        super().setGeometry(bounds)
        bar = area.verticalScrollBar()
        reading_height = max(1, area.viewport().height() - top - bottom)
        if hasattr(bar, "set_reading_height"):
            bar.set_reading_height(reading_height, floating=not host._welcome_layout_active)
        self._sync_margins()
        if changed:
            self._before.setFixedHeight(min(top, host._session_bar.sizeHint().height()))
            if follow:
                # 托盘收起时，旧容器可能比新留白多出一帧。先让滚动区结算新高度，
                # 与正文落高走相同的 LayoutRequest 路径，再交给原有贴底逻辑。
                host.chat_layout.activate()
                QApplication.sendEvent(area, QEvent(QEvent.Type.LayoutRequest))
                host._schedule_bottom_snap()
            button = getattr(host, "_scroll_to_bottom_button", None)
            if button is not None and not button.isHidden():
                button._reposition()
            host._question_edge.set_viewport_insets(top, bottom)

        self._solid_fade.setGeometry(area.viewport().geometry().translated(area.pos()))
        self.sync_fade()
