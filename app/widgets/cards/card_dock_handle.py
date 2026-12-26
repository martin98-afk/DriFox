"""已打开插件卡片的换位把手。只在实际拖动时创建落点提示层。"""

import weakref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QColor, QHoverEvent, QKeyEvent, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PyQt5.QtWidgets import QApplication, QWidget

from app.utils.design_tokens import Animations, Colors, readable_text_on


PLUGIN_HOLD_MS = 400


def write_plugin_edit_draft(host, plugin, title, *, entry="", position=""):
    from app.plugins.plugin_edit_draft import write_plugin_edit_draft as write

    write(host, plugin, title, entry=entry, position=position)


class PluginEntryHold(QObject):
    """静止长按或按下后直接移动均可起拖。"""

    def __init__(self, owner):
        super().__init__(owner)
        self._start = self._callback = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fire)

    def press(self, point, callback):
        self._start = QPoint(point)
        self._callback = callback
        self._timer.start(PLUGIN_HOLD_MS)

    def move(self, point):
        if self._start is not None and (point - self._start).manhattanLength() >= QApplication.startDragDistance():
            self._fire()

    def cancel(self):
        self._timer.stop()
        self._start = self._callback = None

    def _fire(self):
        start, callback = self._start, self._callback
        self.cancel()
        if callback is not None and self.parent().isVisible():
            callback(start)


class _DockPreview(QWidget):
    """落点绘制和命中共用同一组矩形，不接管底下控件的鼠标事件。"""

    _labels = {
        "left": "左侧栏",
        "right": "右侧工作台",
        "full": "聊天区",
        "bottom": "底部停靠",
        "completion": "输入框上方",
        "window": "独立窗口",
        "destroy": "关闭",
        "modify": "修改",
    }

    def __init__(self, window, home="", *, allow_modify=False, allow_move=True):
        super().__init__(window)
        self._home = home
        self._allow_modify = allow_modify
        self._allow_move = allow_move
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(window.rect())
        self.target = ""
        self._areas = self._zones()
        # 只在起拖时算一次提示文字的避让区域，供缩略卡随指针移动时使用。
        self.label_region = QRegion()
        for rect in self._areas.values():
            label = QRect(0, 0, min(rect.width(), 144), 48)
            label.moveCenter(rect.center())
            self.label_region |= QRegion(label)
        self._lift = 0
        self._feedback = QVariantAnimation(self)
        self._feedback.setDuration(Animations.PRESS_MS)
        self._feedback.setEasingCurve(Animations.EASE_HOVER)
        self._feedback.setStartValue(0)
        self._feedback.setEndValue(4)
        self._feedback.valueChanged.connect(self._set_lift)
        self.show()
        self.raise_()

    def _zones(self):
        w, h = self.width(), self.height()
        side = w * 22 // 100
        center = w - 2 * side
        # 操作只命中按钮周围。上下预留独立空间，远离按钮松手即可取消。
        action_h = min(48, h // 8)
        action_w = min(156, center)
        x = (w - action_w) // 2
        zones = {}
        if self._allow_modify:
            zones["modify"] = QRect(x, h - action_h, action_w, action_h)
        if not self._allow_move:
            return zones

        # 中栏沿实际界面从上到下排列。输入框上方是通用位置，和插件来源无关。
        split = h * 2 // 3
        composer_y = split - min(112, h // 7)
        bottom_y = split
        if self._home == "window":
            window_h = min(76, h // 9)
            zones["window"] = QRect(side, split, center, window_h)
            bottom_y += window_h
        end = h - action_h if self._allow_modify else h
        zones.update(
            destroy=QRect(x, 0, action_w, action_h),
            left=QRect(0, 0, side, h),
            right=QRect(w - side, 0, side, h),
            full=QRect(side, action_h, center, composer_y - action_h),
            completion=QRect(side, composer_y, center, split - composer_y),
            bottom=QRect(side, bottom_y, center, end - bottom_y),
        )
        return zones

    def _set_lift(self, value):
        self._lift = value
        if self.target:
            center = self._areas[self.target].center()
            self.update(center.x() - 115, center.y() - 26, 230, 52)

    def point_at(self, global_pos: QPoint) -> str:
        pos = self.mapFromGlobal(global_pos)
        target = next((name for name, rect in self._areas.items() if rect.contains(pos)), "")
        if target != self.target:
            # 立即命中，只有旧/新落点重绘。动画只更新提示块，不重刷整窗 Web 内容。
            dirty = QRegion()
            for name in (self.target, target):
                if name:
                    dirty |= QRegion(self._areas[name])
            self.target = target
            self._feedback.stop()
            self._lift = 0
            if target and target not in ("destroy", "modify") and Animations.motion_enabled():
                self._feedback.start()
            self.update(dirty)
        return target

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(10, 18, 33, 118))
        font = self.font()
        font.setPixelSize(13 if self.width() < 720 else 14)
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        for name, zone in self._areas.items():
            if a0 is not None and not a0.region().intersects(zone):
                continue
            active = self.target == name
            action = name in ("destroy", "modify")
            tone = Colors.ERROR if name == "destroy" else Colors.TEXT_ACCENT
            if not action:
                edge = QColor(tone) if active else QColor(255, 255, 255, 120)
                tint = QColor(tone) if active else QColor(255, 255, 255)
                tint.setAlpha(55 if active else 18)
                painter.setBrush(tint)
                painter.setPen(QPen(edge, 2 if active else 1))
                painter.drawRoundedRect(zone.adjusted(5, 5, -5, -5), 14, 14)

            label = self._labels[name]
            space = zone.width() - 68
            if active:
                prompt = ("松开" if action else "松开移到") + label
                if metrics.horizontalAdvance(prompt) <= space:
                    label = prompt
            with_icon = action or metrics.horizontalAdvance(label) <= space
            padding = 54 if with_icon else 20
            label = metrics.elidedText(label, Qt.TextElideMode.ElideRight, max(0, zone.width() - padding - 12))
            width = zone.width() - 10 if action else metrics.horizontalAdvance(label) + padding
            height = min(38, zone.height() - (10 if action else 14))
            chip = QRect(0, 0, width, height)
            lift = self._lift if active and not action else 0
            chip.moveCenter(zone.center() - QPoint(0, lift))
            edge = QColor(255, 255, 255, 80)
            ink = QColor(245, 248, 255)
            if name == "destroy":
                ink = QColor("#ff9898")
                edge = QColor(255, 137, 137, 150)
            if active:
                ink = QColor(readable_text_on(tone))
                edge = QColor(255, 255, 255, 190)
            painter.setPen(QPen(edge, 1))
            painter.setBrush(QColor(tone) if active else QColor(20, 30, 48, 246))
            painter.drawRoundedRect(chip, 11, 11)
            if with_icon:
                icon = QRect(0, 0, 19, 14)
                icon.moveCenter(chip.center() - QPoint((metrics.horizontalAdvance(label) + 9) // 2, 0))
                self._draw_icon(painter, name, icon, ink)
            painter.setPen(ink)
            painter.drawText(chip.adjusted(28 if with_icon else 0, 0, 0, 0), Qt.AlignmentFlag.AlignCenter, label)

    @classmethod
    def _draw_icon(cls, painter, name, icon, ink):
        if name == "destroy":
            cls._draw_trash_icon(painter, icon, ink)
            return
        painter.setPen(QPen(ink, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if name == "modify":
            painter.setPen(QPen(ink, 2))
            painter.drawLine(icon.left() + 4, icon.bottom() - 2, icon.right() - 3, icon.top() + 1)
            painter.drawLine(icon.center().x(), icon.bottom(), icon.right() - 1, icon.bottom())
            return
        if name == "window":
            painter.drawRoundedRect(icon.adjusted(0, 3, -5, 0), 2, 2)
            painter.setBrush(ink)
            painter.drawRoundedRect(icon.adjusted(5, 0, 0, -3), 2, 2)
            return
        painter.drawRoundedRect(icon, 2, 2)
        cell = icon.adjusted(2, 2, -2, -2)
        if name == "left":
            cell.setWidth(5)
        elif name == "right":
            cell.setLeft(cell.right() - 4)
        elif name == "bottom":
            cell.setTop(cell.bottom() - 3)
        elif name == "completion":
            # 细线代表输入框，色块落在它上方，与底部停靠区分。
            painter.drawLine(cell.bottomLeft(), cell.bottomRight())
            cell.adjust(1, 2, -1, -3)
        painter.fillRect(cell, ink)

    @staticmethod
    def _draw_trash_icon(painter, icon: QRect, color: QColor):
        """垃圾桶图标：盖沿 + 提手 + 桶身两道竖线。"""
        painter.setPen(QPen(color, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        mid = icon.center().x()
        top = icon.top()
        painter.drawLine(mid - 4, top, mid + 4, top)
        painter.drawLine(icon.left() + 1, top + 3, icon.right() - 1, top + 3)
        body = QRect(icon.left() + 4, top + 5, icon.width() - 8, icon.height() - 5)
        painter.drawRoundedRect(body, 1, 1)
        for x in (body.left() + 3, body.right() - 3):
            painter.drawLine(x, body.top() + 3, x, body.bottom() - 2)


class _DragCard(QWidget):
    """起拖时把真实页面缩绘到小图。移动期间只平移这张图，落下时追踪实际布局。"""

    def __init__(self, host: QWidget, card: QWidget | None, title: str):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._card = weakref.ref(card) if card is not None else lambda: None
        self._host = host
        self._landing = False
        self._start = QPoint()
        self._progress = 0.0
        self._motion = Animations.motion_enabled()
        self._target = ""
        self._title = title
        self._snapshot = self._capture(card)
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(Animations.EASE_OUT)
        self._animation.valueChanged.connect(self._step)
        self._animation.finished.connect(self._finished)
        if self._motion:
            self._animation.setDuration(Animations.HOVER_MS)
            self._animation.start()
        else:
            self._progress = 1.0

    def _capture(self, card: QWidget | None) -> QPixmap:
        width = min(210, max(142, self._host.width() // 5))
        scale = width / max(1, card.width()) if card is not None else 1
        height = min(112, self._host.height() // 5, round(card.height() * scale)) if card is not None else 0
        self.setFixedSize(width + 24, height + 54)
        ratio = self.devicePixelRatioF()
        picture = QPixmap(self.size() * ratio)
        picture.setDevicePixelRatio(ratio)
        picture.fill(Qt.GlobalColor.transparent)
        p = QPainter(picture)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        surface = QRectF(12, 8, width, height + 30)
        p.setPen(Qt.PenStyle.NoPen)
        for radius in range(10, 0, -2):
            p.setBrush(QColor(5, 14, 33, 5 + (10 - radius) * 2))
            p.drawRoundedRect(surface.translated(0, 5).adjusted(-radius, -radius, radius, radius), 14, 14)
        clip = QPainterPath()
        clip.addRoundedRect(surface, 12, 12)
        p.setClipPath(clip)
        p.fillRect(surface, QColor(Colors.CONTENT_BG))
        if card is not None:
            p.save()
            p.translate(12, 38)
            p.scale(scale, scale)
            # 只请求缩略图可见的源区域，不抓全窗、不读取浏览器像素或重新加载文档。
            region = QRegion(0, 0, card.width(), min(card.height(), int(height / scale) + 1))
            QWidget.render(card, p, QPoint(), region)
            p.restore()
        p.fillRect(QRect(12, 8, width, 30), QColor(23, 33, 52))
        p.setBrush(QColor(Colors.TEXT_ACCENT))
        for x in (24, 28, 32):
            for y in (20, 24):
                p.drawEllipse(x, y, 2, 2)
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 185), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(clip)
        p.end()
        return picture

    def follow(self, global_pos: QPoint, target: str, labels: QRegion | None = None) -> None:
        if self._target != target:
            self._target = target
            self.update()
        pos = self._host.mapFromGlobal(global_pos)
        w, h = self._host.width(), self._host.height()
        x = max(0, min(pos.x() - self.width() // 2, w - self.width()))
        above = target in ("completion", "window", "bottom", "modify") or pos.y() + self.height() + 18 > h
        y = pos.y() - self.height() - 20 if above else pos.y() + 14
        y = max(0, min(y, h - self.height()))
        # 拖过聊天区时，缩略图可能刚好挡住输入框落点。优先让到相邻两列的提示之间。
        if labels is not None and labels.intersects(self.rect().translated(x, y)):
            center = (w - self.width()) // 2
            offset = min(w // 5, center)
            # 在窗口中线附近沿用上一侧，防止水平微动让预览左右来回跳。
            dx = pos.x() - w // 2
            right = self.x() >= center if abs(dx) < 40 and self.isVisible() else dx >= 0
            side = center + (offset if right else -offset)
            if not labels.intersects(self.rect().translated(side, y)):
                x = side
        self.move(x, y)
        if self.isHidden():
            self.show()

    def land(self) -> None:
        if not self._motion:
            self.hide()
            self.deleteLater()
            return
        self.raise_()
        self._start = self.pos()
        self._animation.stop()
        self._landing = True
        # 工作台展开期间会暂停页面绘制。让缩略卡随布局就位，首帧接管时再淡出。
        self._animation.setDuration(Animations.ENTER_MS + Animations.PRESS_MS)
        self._animation.setEasingCurve(Animations.EASE_IN_OUT)
        self._animation.start()

    def _step(self, progress: float):
        self._progress = progress
        if self._landing:
            card = self._card()
            if card is not None and not sip.isdeleted(card):
                center = self._host.mapFromGlobal(card.mapToGlobal(card.rect().center()))
                destination = center - self.rect().center()
                self.move(self._start + (destination - self._start) * min(1.0, progress * 1.15))
        self.update()

    def _finished(self):
        if self._landing:
            self.hide()
            self.deleteLater()

    def paintEvent(self, a0):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._landing:
            elapsed = self._animation.currentTime()
            fade = max(0.0, (elapsed - Animations.ENTER_MS) / Animations.PRESS_MS)
            scale = 1 - fade * 0.12
            p.setOpacity(1 - fade)
        else:
            scale = 0.88 + self._progress * 0.12
            p.setOpacity(0.72 + self._progress * 0.28)
        p.translate(self.width() * (1 - scale) / 2, self.height() * (1 - scale) / 2)
        p.scale(scale, scale)
        p.drawPixmap(0, 0, self._snapshot)
        # 贴近边缘时缩略卡可能覆盖落点提示，标题行也保留当前方位。
        font = self.font()
        font.setPixelSize(12)
        font.setBold(True)
        p.setFont(font)
        metrics = p.fontMetrics()
        target = _DockPreview._labels.get(self._target, "取消")
        badge_width = metrics.horizontalAdvance(target) + 16
        badge = QRect(self.width() - 21 - badge_width, 13, badge_width, 20)
        p.setPen(Qt.PenStyle.NoPen)
        tone = Colors.ERROR if self._target == "destroy" else Colors.TEXT_ACCENT if self._target else "#616d80"
        p.setBrush(QColor(tone))
        p.drawRoundedRect(badge, 7, 7)
        p.setPen(QColor(readable_text_on(tone)))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, target)
        space = QRect(43, 8, max(0, badge.x() - 51), 30)
        label = metrics.elidedText(self._title, Qt.TextElideMode.ElideRight, space.width())
        p.setPen(Qt.GlobalColor.white)
        p.drawText(space, Qt.AlignmentFlag.AlignVCenter, label)


class PluginEntryDrag(QObject):
    """长按起拖后，由宿主接管落点，不依赖原按钮继续可见。"""

    def __init__(self, host, start, title, on_drop, *, home="", allow_move=True):
        previous = getattr(host, "_plugin_entry_drag", None)
        if previous is not None:
            previous.cancel()
        super().__init__(host)
        self._host = host
        self._start = QPoint(start)
        self._on_drop = on_drop
        self._preview = _DockPreview(host, home, allow_modify=True, allow_move=allow_move)
        self._thumbnail = _DragCard(host, None, title)
        self._follow(start)
        host._plugin_entry_drag = self
        QApplication.instance().installEventFilter(self)

    def _follow(self, point):
        self._thumbnail.follow(point, self._preview.point_at(point), self._preview.label_region)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (QEvent.ShortcutOverride, QEvent.KeyPress) and event.key() == Qt.Key_Escape:
            if kind == QEvent.KeyPress:
                self.cancel()
            event.accept()
            return True
        if (obj is self._host and kind in (QEvent.Hide, QEvent.Resize, QEvent.WindowDeactivate)) or kind == QEvent.ApplicationDeactivate:
            self.cancel()
        elif kind == QEvent.MouseMove:
            if event.buttons() & Qt.LeftButton:
                self._follow(event.globalPos())
            else:
                self.cancel()
        elif kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            target = self._preview.point_at(event.globalPos())
            moved = (event.globalPos() - self._start).manhattanLength() >= QApplication.startDragDistance()
            on_drop = self._on_drop
            self.cancel()
            if target and moved:
                QTimer.singleShot(0, lambda: on_drop(target))
            # 原按钮仍须收到 release，尤其是 Servo 内部的 pointer 状态。
        return False

    def cancel(self):
        if self._host._plugin_entry_drag is not self:
            return
        self._host._plugin_entry_drag = None
        QApplication.instance().removeEventFilter(self)
        for widget in (self._preview, self._thumbnail):
            widget.hide()
            widget.deleteLater()
        self.deleteLater()


class CardDockHandle(QWidget):
    """只占卡片顶边的一小段，不劫持 Web 文本拖选、滚动或工作台标签排序。"""

    moveRequested = pyqtSignal(str)
    destroyRequested = pyqtSignal()
    modifyRequested = pyqtSignal()

    def __init__(self, card: QWidget, *, home: str = "", title: str = "", allow_modify: bool = False):
        # 主窗在 ChildAdded 时决定是否接管顶行拖动，必须在挂到父级前声明。
        super().__init__()
        self._exclude_title_drag = True
        self.setParent(card)
        self._home = home
        self._allow_modify = allow_modify
        self._near_top = False
        self._keyboard_focus = False
        self._opacity = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setEasingCurve(Animations.EASE_HOVER)
        self._fade.valueChanged.connect(self._set_opacity)
        self._start: QPoint | None = None
        self._preview: _DockPreview | None = None
        self._thumbnail: _DragCard | None = None
        self.title = title or card.windowTitle() or card.accessibleName() or "移动插件"
        self.setFixedSize(48, 14)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName("移动插件")
        self.setToolTip(
            "拖动切换位置，按 Esc 取消\n方向键可移到左侧、右侧、下方，↑ 移到聊天区\nDelete 关闭当前页面（销毁实例）"
        )
        if home:
            self.setToolTip(self.toolTip() + "\n按 Home 返回" + _DockPreview._labels[home])
        if allow_modify:
            self.setToolTip(self.toolTip() + "\n拖到底部「修改」或按 M，在聊天中写调整意见")
        # 控件保留 Tab 次序。收起时既不绘制，也不占用下层的鼠标热区。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        card.setAttribute(Qt.WidgetAttribute.WA_Hover)
        card.installEventFilter(self)
        self.move((card.width() - self.width()) // 2, 0)
        self.show()

    def _set_opacity(self, value):
        self._opacity = value
        self.update()

    def _sync_grip(self):
        reveal = self._near_top or self._keyboard_focus or self._start is not None
        if reveal:
            # Qt 已在顶层时 raise_ 为空操作。插件可能迟建 Web 视图或在切页时置顶子控件。
            self.raise_()
        transparent = Qt.WidgetAttribute.WA_TransparentForMouseEvents
        if self.testAttribute(transparent) != reveal:
            return
        # 命中区域即时切换，过渡只绘制 48 × 14 的抓手，反向时从当前透明度衔接。
        self.setAttribute(transparent, not reveal)
        self._fade.stop()
        end = float(reveal)
        if not self.isVisible() or self._keyboard_focus or self._start is not None or not Animations.motion_enabled():
            self._set_opacity(end)
            return
        self._fade.setStartValue(self._opacity)
        self._fade.setEndValue(end)
        self._fade.setDuration(Animations.HOVER_MS if reveal else Animations.PRESS_MS)
        self._fade.start()

    def focusInEvent(self, a0):
        self._keyboard_focus = a0 is not None and a0.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self._sync_grip()

    def focusOutEvent(self, a0):
        self._keyboard_focus = False
        self._sync_grip()

    def eventFilter(self, a0, a1):
        if a1 is None:
            return False
        obj, event = a0, a1
        kind = event.type()
        if obj is self.parentWidget() and isinstance(obj, QWidget):
            if kind in (QEvent.Type.Show, QEvent.Type.Resize):
                self.move((obj.width() - self.width()) // 2, 0)
            elif kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove) and isinstance(event, QHoverEvent):
                near_top = 0 <= event.pos().y() < 48
                if near_top or self._near_top:
                    self._near_top = near_top
                    self._sync_grip()
            elif kind in (QEvent.Type.Leave, QEvent.Type.HoverLeave, QEvent.Type.Hide):
                self._near_top = False
                self._sync_grip()
        if self._start is not None:
            if kind == QEvent.Type.WindowDeactivate and obj is self.window():
                self._cancel()
            elif (
                kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and isinstance(event, QKeyEvent)
                and event.key() == Qt.Key.Key_Escape
            ):
                if kind == QEvent.Type.KeyPress:
                    self._cancel()
                event.accept()
                return True
        return False

    def paintEvent(self, a0):
        if self._opacity <= 0.0 or self._preview is not None:
            return
        painter = QPainter(self)
        painter.setOpacity(self._opacity)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.underMouse() or self.hasFocus() or self._start is not None:
            painter.setBrush(QColor(Colors.TEXT_ACCENT))
            painter.drawRoundedRect(3, 0, 42, 13, 6, 6)
            painter.setBrush(QColor(Colors.BUTTON_TEXT_ON_ACCENT))
            for x in range(13, 36, 5):
                for y in (4, 8):
                    painter.drawEllipse(x, y, 2, 2)
        else:
            ink = QColor(Colors.TEXT_PRIMARY)
            ink.setAlpha(92)
            painter.setBrush(ink)
            inset = round((1.0 - self._opacity) * 5)
            painter.drawRoundedRect(8 + inset, 4, 32 - inset * 2, 4, 2, 2)

    def enterEvent(self, a0):
        self.update()

    def leaveEvent(self, a0):
        self.update()

    def keyPressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if self._allow_modify and event.key() == Qt.Key_M and event.modifiers() == Qt.NoModifier:
            self.modifyRequested.emit()
            return
        if event.modifiers() == Qt.KeyboardModifier.NoModifier and event.key() in (
            Qt.Key.Key_Delete,
            Qt.Key.Key_Backspace,
        ):
            self.destroyRequested.emit()
            return
        targets: dict[int, str] = {
            Qt.Key.Key_Left: "left",
            Qt.Key.Key_Right: "right",
            Qt.Key.Key_Down: "bottom",
            Qt.Key.Key_Up: "full",
        }
        if self._home:
            targets[Qt.Key.Key_Home] = self._home
        if event.key() in targets and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self.moveRequested.emit(targets[event.key()])
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = event.globalPos()
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
            self._sync_grip()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()

    def mouseMoveEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if self._start is None:
            return
        if int(event.buttons() & Qt.MouseButton.LeftButton) == 0:
            self._cancel()
            return
        if self._preview is None:
            if (event.globalPos() - self._start).manhattanLength() < QApplication.startDragDistance():
                return
            # 独立窗口和工作台悬浮预览也以主窗口为落点。
            from app.widgets.tab_manager_window import TabManagerWindow

            host = TabManagerWindow.get_instance() or self.window()
            card = self.parentWidget()
            if host is None or card is None:
                self._cancel()
                return
            self._preview = _DockPreview(host, self._home, allow_modify=self._allow_modify)
            self._thumbnail = _DragCard(host, card, self.title)
        self._preview.point_at(event.globalPos())
        if self._thumbnail is not None:
            self._thumbnail.follow(event.globalPos(), self._preview.target, self._preview.label_region)

    def mouseReleaseEvent(self, a0):
        if a0 is None:
            return
        event = a0
        if event.button() == Qt.MouseButton.LeftButton:
            target = self._preview.point_at(event.globalPos()) if self._preview else ""
            self._cancel()
            if target == "destroy":
                self.destroyRequested.emit()
            elif target == "modify":
                self.modifyRequested.emit()
            elif target:
                self.moveRequested.emit(target)

    def hideEvent(self, a0):
        self._cancel()
        self._keyboard_focus = self._near_top = False
        self._fade.stop()
        self._opacity = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def _cancel(self):
        if self._start is None:
            return
        self._start = None
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self._preview is not None:
            self._preview.hide()
            self._preview.deleteLater()
            self._preview = None
        if self._thumbnail is not None:
            self._thumbnail.land()
            self._thumbnail = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._sync_grip()
        self.update()
