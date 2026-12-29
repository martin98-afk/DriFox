"""正式会话的全高消息视口。标题、输入框和插件卡片仍由原布局分配空间。"""

from weakref import ref

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QLinearGradient, QPainter
from PyQt5.QtWidgets import QWidget, QWidgetItem

from ..utils.design_tokens import Colors, qcolor_from_token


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


class _EdgeFade(QWidget):
    """只绘制上下两段渐变。消息滚动时由 Qt 合成，装饰层不参与命中。"""

    def __init__(self, host, *, top):
        super().__init__(host)
        self._host = ref(host)
        self.top = top
        self._gradient = None
        self._key = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.lower()
        self.hide()

    def paintEvent(self, a0):
        host = self._host()
        if host is None:
            return
        color = host._session_bar._base_color
        if color is None:
            # 壁纸主题没有纯色底。只在有消息经过这一端时铺底，保留其余背景。
            bar = host.chat_scroll_area.verticalScrollBar()
            if bar.value() == (bar.minimum() if self.top else bar.maximum()):
                return
            color = qcolor_from_token(Colors.CONTENT_BG)
        key = (color.rgb(), self.height())
        if self._gradient is None or self._key != key:
            self._key = key
            self._gradient = self._make_gradient(QColor(color), self.height())
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._gradient)
        painter.end()

    def _make_gradient(self, tint, height):
        gradient = QLinearGradient(0, 0, 0, height)
        if self.top:
            stops = ((0, 250), (0.44, 230), (0.61, 203), (1, 0))
        else:
            edge = min(1.0, ChatViewport.BOTTOM_FADE / height)
            stops = ((0, 0), (edge, 176), (min(1.0, edge + 20 / height), 226), (1, 240))
        for position, alpha in stops:
            tint.setAlpha(alpha)
            gradient.setColorAt(position, tint)
        return gradient


class ChatViewport(QWidgetItem):
    """Qt 给出的 rect 是可阅读区。仅将滚动控件延伸到上下两端，避免每帧先缩后放。

    首尾留白跟随消息滚动，不能用 viewportMargins 裁掉。沿用原有容器高度与
    滚动上界的关系，流式贴底、离底阅读和懒加载仍由原逻辑负责。
    """

    TOP_FADE = 22
    BOTTOM_FADE = 40
    BOTTOM_GAP = 22

    def __init__(self, host):
        area = host.chat_scroll_area
        super().__init__(area)
        self._host = ref(host)
        self.top = self.bottom = self.search_gap = 0
        self._top_fade = _EdgeFade(host, top=True)
        self._bottom_fade = _EdgeFade(host, top=False)
        area.lower()
        # 原生滑块的全程都应可以拖到，轨道避开标题及输入区，视口仍然全高。
        self._before = QWidget(area)
        self._after = QWidget(area)
        for spacer, side in ((self._before, Qt.AlignmentFlag.AlignTop), (self._after, Qt.AlignmentFlag.AlignBottom)):
            spacer.setFixedHeight(0)
            area.addScrollBarWidget(spacer, side)

        root = host.layout()
        index = root.indexOf(area)
        stretch = root.stretch(index)
        root.takeAt(index)
        root.insertItem(index, self)
        root.setStretch(index, stretch)
        host._session_bar.viewport_item = self
        self._sync_margins()

    def refresh_theme(self):
        self._top_fade.update()
        self._bottom_fade.update()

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
        bounds = rect if host._welcome_layout_active else host.layout().contentsRect()
        top = max(0, rect.top() - bounds.top())
        bottom = max(0, bounds.bottom() - rect.bottom())
        changed = (top, bottom) != (self.top, self.bottom)
        follow = changed and min(self.bottom, bottom) > 0 and host._should_follow_bottom() and host._is_view_at_bottom()
        self.top, self.bottom = top, bottom
        super().setGeometry(bounds)
        bar = area.verticalScrollBar()
        reading_height = max(1, area.viewport().height() - top - bottom)
        if hasattr(bar, "set_reading_height"):
            bar.set_reading_height(reading_height)
        if changed:
            self._before.setFixedHeight(top)
            self._after.setFixedHeight(bottom)
            self._sync_margins()
            if follow:
                host._schedule_bottom_snap()
            button = getattr(host, "_scroll_to_bottom_button", None)
            if button is not None and not button.isHidden():
                button._reposition()
            host._question_edge.set_viewport_insets(top, bottom)

        self._top_fade.setGeometry(bounds.x(), bounds.y(), bounds.width(), top + self.TOP_FADE)
        self._bottom_fade.setGeometry(
            bounds.x(), rect.bottom() + 1 - self.BOTTOM_FADE, bounds.width(), bottom + self.BOTTOM_FADE
        )
        self._top_fade.setVisible(top > 0)
        self._bottom_fade.setVisible(bottom > 0)
