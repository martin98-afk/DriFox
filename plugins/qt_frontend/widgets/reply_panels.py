"""回复末尾的标签与铺平视图。面板自身显隐表示有无数据，外层页面负责切换。"""

from loguru import logger
from PyQt5.QtCore import QEasingCurve, QRect, QRectF, Qt, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QPainter, QPen
from PyQt5.QtWidgets import (
    QWIDGETSIZE_MAX,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from ..dependencies import base_state
from ..utils.design_tokens import Animations, Colors, font_size_css, qcolor_from_token
from ..utils.theme_style import ensure_theme_fresh
from ..utils.appearance import get_font_family_css, get_icon
from .composer_buttons import HoverMotion
from .inline_disclosure import DisclosureButton, PanelActionButton
from .inline_panel_style import InlinePanelStyle as Style


_STATE_KEY = "reply_panel_view"


class _FlattenButton(PanelActionButton):
    """铺平与收放是两个独立动作。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setCheckable(True)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(QPen(self.paint_background(painter), 1.4))
        painter.setBrush(Qt.NoBrush)
        for y in (6.5, 13.5):
            painter.drawRoundedRect(QRectF(5.5, y, 13, 4), 1, 1)


class _Tab(QPushButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.setMinimumWidth(1)
        row = QHBoxLayout(self)
        row.setContentsMargins(5, 2, 5, 2)
        row.setSpacing(5)
        self.icon_label = QLabel(self)
        self.title = QLabel(self)
        self.count = QLabel(self)
        self.marker = QLabel(self)
        for label in (self.icon_label, self.title, self.count, self.marker):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            row.addWidget(label)
        self.icon_label.setFixedSize(15, 15)
        self.marker.setFixedSize(5, 5)
        self._icon = None
        self._failed = False
        self._flat = False
        self._selection = 0.0
        self._hover = HoverMotion(self)

    def sizeHint(self):
        return self.layout().sizeHint()

    def nextCheckState(self):
        # 当前项由面板统一控制，按钮自身不抢先切换选中态。
        pass

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
        else:
            super().keyPressEvent(event)

    def sync(self, info, selected, flat):
        failed = bool(info.get("failed"))
        restyle = self._icon != info["icon"] or self._failed != failed
        self._flat = flat
        self.setChecked(selected)
        self.title.setText(info["title"])
        self.count.setText(info["count"])
        self.setAccessibleName(f"{info['title']} {info['summary']}")
        self.marker.setVisible(bool(info.get("live")))
        if restyle:
            self._icon = info["icon"]
            self._failed = failed
            self.restyle()

    def advance_selection(self, fraction):
        # 选中底色与正文裁剪共用时间线。中途改选从当前亮度续接。
        target = float(self.isChecked() and not self._flat)
        if self._selection != target:
            self._selection += (target - self._selection) * fraction
            self.update()

    def paintEvent(self, event):
        hover = self._hover.progress
        if not (self._selection or hover or self.hasFocus() or self.isDown()):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        painter.setPen(accent if self.hasFocus() else Qt.NoPen)
        accent.setAlpha(round(30 * self._selection + 16 * hover) + 14 * self.isDown())
        painter.setBrush(accent)
        rect = QRectF(self.rect()).adjusted(0.5, 3.5, -0.5, -3.5)
        painter.drawRoundedRect(rect, 7, 7)
        if self._selection:
            accent.setAlpha(round(220 * self._selection))
            painter.setPen(Qt.NoPen)
            painter.setBrush(accent)
            half = min(9, rect.width() / 4) * self._selection
            painter.drawRoundedRect(QRectF(rect.center().x() - half, rect.bottom() - 2, 2 * half, 2), 1, 1)

    def restyle(self):
        # 字重固定，选中时不重新测量标题或重建图标。
        self.title.setStyleSheet(
            f"background: transparent; border: none; color: {Colors.TEXT_PRIMARY}; "
            f"{get_font_family_css()} {font_size_css(12)}; font-weight: 500;"
        )
        self.count.setStyleSheet(Style.text_css(secondary=True))
        marker = Colors.SYNTAX_ERROR if self._failed else Colors.TEXT_ACCENT
        self.marker.setStyleSheet(f"background: {marker}; border-radius: 2px;")
        pixmap = get_icon(self._icon).pixmap(15, 15)
        if not pixmap.isNull():
            painter = QPainter(pixmap)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(pixmap.rect(), qcolor_from_token(Colors.TEXT_SECONDARY))
            painter.end()
        self.icon_label.setPixmap(pixmap)


class _PageLayout(QVBoxLayout):
    """过渡只裁剪页面，不压缩插件内容。换页时上方页从底边推出。"""

    bottom_aligned = False

    def minimumSize(self):
        # 动画用固定高度裁剪。解除裁剪后，滚动区应完整容纳内容，不能把
        # 可伸缩的插件行压回最小高度，否则收尾一帧会突然缩短。
        size = super().minimumSize()
        size.setHeight(max(size.height(), self.sizeHint().height()))
        return size

    def setGeometry(self, rect):
        offset = max(0, self.sizeHint().height() - rect.height())
        if offset:
            rect = QRect(rect)
            rect.setHeight(rect.height() + offset)
        super().setGeometry(rect)
        # QWidgetItem 会把负坐标裁到 0，先排好完整内容，再平移，避免多行被挤在一起。
        if self.count():
            widget = self.itemAt(0).widget()
            y = rect.top() + self.contentsMargins().top() - (offset if self.bottom_aligned else 0)
            if widget.y() != y:
                widget.move(widget.x(), y)


class ReplyPanels(QFrame):
    """按注册顺序合并同一回复的面板；后台刷新不覆盖用户手动选择。"""

    toggleRequested = pyqtSignal()
    heightChanged = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("replyPanels")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.pages = {}
        self.tabs = {}
        self._data = {}
        self._ordered = []
        self.active = None
        state = base_state.get(_STATE_KEY)
        state = state if isinstance(state, dict) else {}
        self._last = state.get("tab") if isinstance(state.get("tab"), str) else None
        self._collapsed = state.get("collapsed") if isinstance(state.get("collapsed"), bool) else None
        self._prefer_flat = state.get("flat") is True
        self._hide_flat = state.get("hide_flat") is True
        self.flat = False
        self.syncing = False
        self._shown = set()
        self._heights = {}
        self._openness = 0.0
        self._motion = QVariantAnimation(self)
        self._motion.setStartValue(0.0)
        self._motion.setEndValue(1.0)
        self._motion.valueChanged.connect(self._step)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.bar = QFrame(self)
        self.bar.setObjectName("replyBar")
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(14, 0, 10, 0)
        row.addStretch()
        self.summary = QLabel(self.bar)
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setMinimumWidth(1)
        row.addWidget(self.summary)
        self.flatten = _FlattenButton(self.bar)
        self.flatten.clicked.connect(self._flatten)
        self.fold = DisclosureButton(self.bar)
        self.fold.clicked.connect(self._toggle)
        actions = QHBoxLayout()
        actions.setSpacing(4)
        actions.addWidget(self.flatten)
        actions.addWidget(self.fold)
        row.addLayout(actions)
        layout.addWidget(self.bar)
        self.refresh_style()
        self.hide()

    def add(self, key, panel):
        page = QFrame(self)
        page.setObjectName("replyPage")
        page.hide()
        body = _PageLayout(page)
        body.setContentsMargins(0, 5, 0, 5)
        body.addWidget(panel)
        self.pages[key] = page
        button = _Tab(self.bar)
        button.hide()
        button.clicked.connect(lambda: self._select(key))
        self.tabs[key] = button
        self._ordered = sorted(self.pages, key=lambda k: (self.panel(k).property("inlinePanelOrder"), k))
        index = self._ordered.index(key)
        self.bar.layout().insertWidget(index, button)
        self.layout().insertWidget(index + 1, page)
        panel.set_tabbed(True)
        self.sync()

    def panel(self, key):
        return self.pages[key].layout().itemAt(0).widget()

    def remove(self, key):
        self._heights.pop(key, None)
        for widget in (self.tabs.pop(key), self.pages.pop(key)):
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self._ordered.remove(key)
        self.sync()
        self.heightChanged.emit()

    def _commit_choice(self):
        # 只记显式操作。异步到达、自动折叠和暂缺标签都不能污染偏好。
        choice = {
            "tab": self._last,
            "collapsed": self._collapsed,
            "flat": self._prefer_flat,
            "hide_flat": self._hide_flat,
        }
        try:
            base_state.set(_STATE_KEY, choice)
        except OSError as exc:
            logger.warning(f"无法保存回复面板状态: {exc}")
        self.sync(animate=True)
        self.heightChanged.emit()

    def _flatten(self):
        self.toggleRequested.emit()
        if not self._prefer_flat and self._collapsed is None:
            self._collapsed = not self.active
            self._last = self.active
        self._prefer_flat = not self.flat
        self._hide_flat = False
        self._commit_choice()

    def _toggle(self):
        if not self._data:
            return
        self.toggleRequested.emit()
        if self._prefer_flat and len(self._data) > 1:
            self._hide_flat = not self._hide_flat
        elif self.active:
            self._last = self.active or self._last
            self._collapsed = True
            self._prefer_flat = False
        else:
            self._collapsed = False
            if self._last not in self._data:
                self._last = next(iter(self._data))
        self._commit_choice()

    def _select(self, key):
        self.toggleRequested.emit()
        self._collapsed = not self.flat and self.active == key
        self._last = key
        self._prefer_flat = False
        self._hide_flat = False
        self._commit_choice()

    def _settle(self):
        self._motion.stop()
        self._heights.clear()
        for key, page in self.pages.items():
            page.setVisible(key in self._shown)
            page.layout().bottom_aligned = False
            page.setMinimumHeight(0)
            page.setMaximumHeight(QWIDGETSIZE_MAX)
        for tab in self.tabs.values():
            tab.advance_selection(1.0)
        self._openness = float(bool(self._shown))
        self.fold.set_progress(self._openness)

    def _transition(self, shown, animate):
        previous, self._shown = self._shown, shown
        # 流式刷新不重启动画，下一帧会重新测量内容高度。
        if previous == shown and (not self._heights or (self.isVisible() and Animations.motion_enabled())):
            return
        if not animate or not self.isVisible() or not Animations.motion_enabled():
            self._settle()
            return

        self._motion.stop()
        self._heights.clear()
        visible = [k for k in self._ordered if k in shown or not self.pages[k].isHidden()]
        switching = len(previous) == len(shown) == 1 and previous != shown
        distance = 0.0
        for key in visible:
            page = self.pages[key]
            start = 0 if page.isHidden() else page.height()
            self._heights[key] = float(start)
            # 连点时正在裁剪的页沿用原方向，避免内容在同一高度突然换边。
            if not start or start >= page.sizeHint().height():
                page.layout().bottom_aligned = switching and key != visible[-1]
            page.setFixedHeight(start)
            page.show()
            natural = page.sizeHint().height()
            end = natural if key in shown else 0
            distance = max(distance, abs(end - start) / max(1, start, natural))
        if not distance:
            self._settle()
            return

        # 多栏大幅移动时先缓入，收放单栏时立即响应。反向时按剩余距离缩短时长。
        if switching or max(len(previous), len(shown)) > 1:
            duration = Animations.SLOW_MS if len(shown) > 1 else Animations.ENTER_MS
            curve = Animations.EASE_IN_OUT
        elif shown:
            duration, curve = Animations.ENTER_MS, Animations.EASE_ENTER
        else:
            duration, curve = Animations.EXIT_MS, Animations.EASE_EXIT
        self._motion.setDuration(max(Animations.PRESS_MS, round(duration * distance)))
        self._motion.setEasingCurve(QEasingCurve(curve))
        self._progress = 0.0
        self._motion.start()

    def _step(self, progress):
        if self.syncing or not self._heights:
            return
        self.syncing = True
        try:
            if progress >= 1.0:
                self._settle()
            else:
                # 使用剩余进度插值，换行或数据更新改变终点时也从当前高度继续。
                fraction = (progress - self._progress) / (1.0 - self._progress)
                self._progress = progress
                for tab in self.tabs.values():
                    tab.advance_selection(fraction)
                self._openness += (float(bool(self._shown)) - self._openness) * fraction
                self.fold.set_progress(self._openness)
                for key, height in self._heights.items():
                    page = self.pages[key]
                    target = page.sizeHint().height() if key in self._shown else 0
                    height += (target - height) * fraction
                    self._heights[key] = height
                    page.setFixedHeight(round(height))
            self.layout().invalidate()
            self.updateGeometry()
        finally:
            self.syncing = False
        self.heightChanged.emit()

    def hideEvent(self, event):
        if self._heights:
            self._settle()
        super().hideEvent(event)

    def sync(self, *, animate=False):
        if self.syncing:
            return
        self.syncing = True
        try:
            data = {k: info for k in self._ordered if (info := self.panel(k).inline_tab())}
            # 插件的正文高度变化不一定影响标题栏。仍让外层重新测量页面，
            # 不重复切换控件显隐、计算每个标签宽度或重置正在播放的动画。
            if not animate and data == self._data and not self._heights:
                self.layout().invalidate()
                self.updateGeometry()
                return
            self.flat = self._prefer_flat and len(data) > 1 and not self._hide_flat
            if self._collapsed is True or (self._prefer_flat and self._hide_flat):
                self.active = None
            elif self._last in data:
                self.active = self._last
            else:
                # 当前回复不包含上次选中的页时优先跟随运行中任务。
                fallback = next(iter(data), None) if self._collapsed is False else None
                self.active = next((k for k, info in data.items() if info.get("open")), fallback)
            self.flatten.setVisible(len(data) > 1)
            self.flatten.setChecked(self.flat)
            label = "恢复标签视图" if self.flat else "一键铺平"
            self.flatten.setAccessibleName(label)
            self.flatten.setToolTip(label)
            # 统计留在操作区旁，切换时不推移各栏。收起时只显示数量与状态点。
            current = data.get(self.active, {}) if not self.flat else {}
            self.summary.setText(current.get("extra", ""))
            shown = set()
            for key, page in self.pages.items():
                tab = self.tabs[key]
                tab.setVisible(key in data)
                selected = key in data and (self.flat or key == self.active)
                if key not in data:
                    tab.setChecked(False)
                    tab.advance_selection(1.0)
                elif self._data.get(key) != data[key] or tab.isChecked() != selected or tab._flat != self.flat:
                    tab.sync(data[key], selected, self.flat)
                if selected and page.isHidden():
                    ensure_theme_fresh(self.panel(key))
                separator = self.flat and key != next(iter(data))
                if bool(page.property("separator")) != separator:
                    page.setProperty("separator", separator)
                    page.style().unpolish(page)
                    page.style().polish(page)
                if selected:
                    shown.add(key)
            self._transition(shown, animate)
            self._data = data
            self.setVisible(bool(data))
            opened = bool(shown)
            self.fold.setAccessibleName("收起本轮面板" if opened else "展开本轮面板")
            self._fit()
            self.layout().invalidate()
            self.updateGeometry()
        finally:
            self.syncing = False

    def _fit(self):
        row = self.bar.layout()
        tabs = [self.tabs[k] for k in self._data]
        if not tabs:
            return
        # 先为文字、当前面板的统计和操作留位。窄窗不再把已经隐藏的图标计入统计所需宽度。
        text = sum(t.title.sizeHint().width() + 12 for t in tabs)
        counts = sum(t.count.sizeHint().width() + 5 for t in tabs)
        markers = sum(10 for t in tabs if not t.marker.isHidden())
        base = 16 + 52 + text + markers + 4 * (len(tabs) + 1)
        available = self.width() - base
        summary = self.summary.sizeHint().width() + 4 if self.summary.text() else 0
        show_summary = 0 < summary <= available
        room = available - (summary if show_summary else 0) - counts
        icons = 20 * len(tabs)
        compact = room < icons + 12 * (len(tabs) + 1)
        row.setSpacing(4 if compact else 14)
        row.setContentsMargins(6, 0, 10, 0)
        self.summary.setVisible(show_summary)
        for tab in tabs:
            tab.icon_label.setVisible(room >= icons)
            tab.count.setVisible(room >= 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._fit()

    def refresh_style(self):
        self.bar.setFixedHeight(max(32, self.fontMetrics().height() + 12))
        divider = qcolor_from_token(Colors.TEXT_PRIMARY)
        divider.setAlpha(25)
        self.setStyleSheet(f"""
            QFrame#replyPanels, QFrame#replyPage, QFrame#replyBar {{ background: transparent; border: none; }}
            QFrame#replyPage[separator="true"] {{ border-top: 1px solid rgba{divider.getRgb()}; }}
        """)
        self.summary.setStyleSheet(
            f"background: transparent; border: none; color: {Colors.TEXT_SECONDARY}; {font_size_css(11)};"
        )
        for key in self._data:
            self.tabs[key].restyle()
        self._fit()
