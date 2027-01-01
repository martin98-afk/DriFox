"""正式会话的全高消息视口。标题、输入框和插件卡片仍由原布局分配空间。"""

from weakref import ref

from PyQt5.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PyQt5.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPaintEvent, QPixmap, QRegion
from PyQt5.QtWidgets import QApplication, QGraphicsOpacityEffect, QWidget, QWidgetItem

from ..utils.scroll_tuning import ScrollIdleTimer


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


class _ViewportFade(QGraphicsOpacityEffect):
    """透明视口局部刷新时，避免 Qt 为小块渐隐重绘整列可见消息。"""

    _MAX_SURFACE_PIXELS = 4 * 1024 * 1024  # 32 位像素约 16 MiB
    _MAX_ALIGNMENT = 16

    def __init__(self, area):
        super().__init__(area.viewport())
        self._dirty = None
        self._mask_key = None
        self._opaque_rows = (0, 0)
        self._surface = None
        self._release_timer = ScrollIdleTimer(self, 250)
        self._release_timer.timeout.connect(self._release_surface)
        self.enabledChanged.connect(self._release_surface)
        area.installEventFilter(self)

    def _release_surface(self):
        self._release_timer.stop()
        self._surface = None

    def set_gradient(self, gradient, top_end, bottom_start):
        self._opaque_rows = (top_end, bottom_start)
        self.setOpacityMask(QBrush(gradient))

    def eventFilter(self, a0, a1):
        # 效果画笔不公开系统裁剪区。透明视口的父滚动区先收到本轮绘制范围。
        if isinstance(a1, QPaintEvent):
            viewport = self.parent()
            self._dirty = (
                a1.region().translated(-viewport.pos()) if self.isEnabled() and isinstance(viewport, QWidget) else None
            )
        elif a1 is not None and a1.type() in (QEvent.Type.Hide, QEvent.Type.Resize):
            self._release_surface()
        return False

    def draw(self, painter):
        # 范围仅供紧随其后的这次绘制使用。直接抓取视口时沿用 Qt 合成。
        dirty, self._dirty = self._dirty, None
        viewport = self.parent()
        if painter is None or dirty is None or not isinstance(viewport, QWidget):
            super().draw(painter)
            return
        bounds = viewport.rect()
        ratio = viewport.devicePixelRatioF()
        step = ratio.as_integer_ratio()[1]
        region = dirty.intersected(bounds)
        rect = region.boundingRect()
        # 非常规缩放若要向左上扩展过多才能对齐，就保留原生绘制。
        if rect.isEmpty() or step > self._MAX_ALIGNMENT:
            super().draw(painter)
            return

        # 分数缩放时原点对齐物理像素，保持文字与整屏绘制的栅格一致。
        if step > 1 and (rect != bounds or region.rectCount() > 1):
            # 多处同时刷新时保留中间的空洞，避开未变的卡片。视口相对整窗
            # 可能偏半个像素，每块分别给系统裁剪边界留一圈余量。
            aligned = QRegion()
            for part in region.rects():
                part.adjust(-1, -1, 1, 1)
                part.adjust(-(part.x() % step), -(part.y() % step), 0, 0)
                aligned |= QRegion(part)
            region = aligned.intersected(bounds)
            rect = region.boundingRect()
        # 右侧小控件刷新无需分配从 x=0 到右缘的整行。左侧保留少量空白，
        # 避免 Qt 在画布边界使用不同的文字栅格化。16 是所有支持的对齐步长的公倍数。
        left = max(0, rect.x() - self._MAX_ALIGNMENT)
        count = region.rectCount()
        full = rect == bounds and count == 1
        bands = None
        height = rect.height()
        if count == 2 and height >= 128:
            # 顶部和页脚同时更新时，中间往往隔着整屏未变的消息。两块沿用
            # 原始横坐标与遮罩纵坐标，顺序复用同一张短画布。
            first, last = region.rects()
            if (last.top() - first.bottom() - 1) * 2 > height:
                bands = (first, last)
                height = max(first.height(), last.height())
        size = QSize(rect.right() + 1 - left, height) * ratio
        surface = self._surface if full else None
        if surface is None or surface.size() != size or surface.paintingActive():
            surface = QPixmap(size)
        if surface.isNull():
            super().draw(painter)
            return
        surface.setDevicePixelRatio(ratio)
        if bands:
            for band in bands:
                self._draw_region(painter, viewport, surface, QRegion(band), band, left)
            return
        self._draw_region(painter, viewport, surface, region, rect, left)
        # 连续滚动只复用分配，下一帧仍会清空并绘制最新内容。每个可见视口
        # 最多留一张约 16 MiB 的画布，停滚 250 ms 或隐藏时归还。
        if full and size.width() * size.height() <= self._MAX_SURFACE_PIXELS:
            self._surface = surface
            self._release_timer.start()

    def _draw_region(self, painter, viewport, surface, region, rect, left):
        target = rect.topLeft()
        rect = rect.translated(-left, 0)
        ratio = surface.devicePixelRatioF()
        surface.fill(Qt.GlobalColor.transparent)
        layer = QPainter(surface)
        viewport.render(layer, QPoint(rect.x(), 0), region, QWidget.RenderFlag.DrawChildren)
        pixels = QRect(QPoint(), QSize(rect.right() + 1, rect.height()) * ratio)
        pixels.setLeft(round(rect.x() * ratio))
        # 整屏滚动只混合上下两条渐变。中间完全不透明，文字和图片不用再过一次遮罩。
        top, bottom = self._opaque_rows
        if rect.top() < top or rect.bottom() >= bottom:
            layer.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            if bottom > top and rect.top() < bottom and rect.bottom() >= top:
                middle = QRegion(rect.x(), top - rect.y(), rect.width(), bottom - top)
                layer.setClipRegion(QRegion(rect.x(), 0, rect.width(), rect.height()) - middle)
            if rect.top() == 0:
                layer.fillRect(rect, self.opacityMask())
            else:
                layer.scale(1 / ratio, 1 / ratio)
                source = QRect(0, round(rect.y() * ratio), 1, pixels.height())
                layer.drawPixmap(pixels, self._mask_column(viewport.rect(), ratio), source)
        layer.end()
        if ratio.is_integer():
            painter.drawPixmap(target, surface, pixels)
        else:
            # 例如 150% 缩放时，Qt 从逻辑尺寸反推目标矩形可能将半像素边界
            # 舍入到另一侧，导致局部刷新的文字错开一列。直接一比一复制物理像素。
            painter.save()
            painter.scale(1 / ratio, 1 / ratio)
            destination = QRect(QPoint(round(target.x() * ratio), round(target.y() * ratio)), pixels.size())
            painter.drawPixmap(destination, surface, pixels)
            painter.restore()

    def _mask_column(self, bounds, ratio):
        # 纵向渐变从视口顶端栅格化一列，避免从局部起点插值产生舍入色差。
        gradient = self.opacityMask()
        key = (bounds.height(), ratio, gradient)
        if self._mask_key == key:
            return self._column
        mask = QPixmap(1, (bounds.size() * ratio).height())
        mask.fill(Qt.GlobalColor.transparent)
        brush = QPainter(mask)
        brush.scale(ratio, ratio)
        brush.fillRect(bounds, gradient)
        brush.end()
        self._mask_key = key
        self._column = mask
        return mask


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
        self._fade = _ViewportFade(area)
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
            self._fade.set_gradient(gradient, top_end, bottom_start)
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
        # 全屏对话没有标题遮挡，仍需为打开的消息搜索栏留出空间。
        search = self.search_gap + 8 if self.search_gap else 0
        top = self.top + max(self.TOP_FADE, search) if self.top else search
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
