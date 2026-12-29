"""输入框上沿的共享托盘与项目、成员选择浮层。"""

from typing import cast

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QVariantAnimation, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..utils.design_tokens import (
    Animations,
    Colors,
    font_size_css,
    get_unified_scrollbar_style,
    qcolor_from_token,
    set_style_sheet_if_changed,
)
from ..utils.motion import retarget
from ..utils.appearance import get_font_family_css, get_icon
from . import choice_list
from .choice_list import ChoiceList, ChoiceSearch


def add_tray_actions(layout, buttons):
    """底部操作共用一行，每个文字入口保留等宽的点击区。"""
    actions = QHBoxLayout()
    actions.setSpacing(3)
    layout.addLayout(actions)
    for index, button in enumerate(buttons):
        if index:
            line = QFrame(button.parentWidget())
            line.setFixedSize(1, 13)
            line.setStyleSheet(f"background: {Colors.BORDER}; border: none;")
            actions.addWidget(line, 0, Qt.AlignmentFlag.AlignVCenter)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(f"""
            QPushButton {{ {get_font_family_css()} {font_size_css(11)} color: {Colors.TEXT_SECONDARY};
                border: none; border-radius: 6px; background: transparent; padding: 6px 5px; text-align: center; }}
            QPushButton:hover, QPushButton:focus {{ color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; }}
            QPushButton:disabled {{ color: {Colors.TEXT_MUTED}; }}
        """)
        actions.addWidget(button, 1)


def position_tray_menu(menu, anchor, items, row_height, width, host=None):
    """项目和分支菜单共用定位。先确定展开方向，再压缩列表，搜索时保持入口一侧不动。"""
    point = anchor.mapToGlobal(QPoint()) if anchor is not None else QPoint()
    screen = QApplication.screenAt(point) or menu.screen()
    bounds = screen.availableGeometry()
    if anchor is not None and isinstance(host, QWidget):
        window = anchor.window()
        rect = QRect(window.mapToGlobal(QPoint()), window.size()).adjusted(8, 40, -8, -8)
        visible = rect.intersected(bounds)
        bounds = visible if visible.contains(point) else rect

    # 大字号时按钮的最小宽度可能超过菜单默认宽度，优先保留完整文字。
    panel = items.parentWidget()
    width = max(width, panel.layout().totalMinimumSize().width())
    menu.setFixedWidth(min(width, bounds.width()))

    def measure():
        # 异步分支刚加入时，外层布局还缓存着只有一个分支时的高度。
        layout = panel.layout()
        layout.invalidate()
        return layout.totalSizeHint().height()

    height = measure()
    if anchor is None:
        menu.setFixedHeight(height)
        return

    above = point.y() - 4 - bounds.top()
    below = point.y() + anchor.height() + 4
    # 标题栏入口向下展开。首页即便异步补齐分支，也只增加完整行，不翻转菜单。
    fixed = height - (items.height() if not items.isHidden() else row_height)
    down = above < fixed + row_height and bounds.bottom() + 1 - below > above
    available = bounds.bottom() + 1 - below if down else above
    if height > available and not items.isHidden():
        items.setFixedHeight(max(1, (available - fixed) // row_height) * row_height)
        height = measure()
    menu.setFixedHeight(height)

    x = point.x()
    y = below if down else point.y() - height - 4
    x = min(max(x, bounds.left()), bounds.right() - menu.width() + 1)
    y = min(max(y, bounds.top()), bounds.bottom() - height + 1)
    menu.move(x, y)


class TrayMenu(QWidget):
    """独立浮层。项目过滤及窗口尺寸都不会改变输入区几何。

    刻意不用 Qt.Popup：macOS 上它映射到 canBecomeKeyWindow=NO 的 QNSPanel（实测
    Qt.Popup show 之后 canBecomeKey 恒 False），成不了 key window，AppKit 就不会给
    窗口挂 NSTextInputClient 输入上下文——搜索框里拼音/候选词全部失效，只剩原始
    按键直接上屏成英文，WA_InputMethodEnabled 也救不回来。改 Qt.Tool：同为 QNSPanel
    但 canBecomeKey=YES，activateWindow() 后 isKey=True，IME 正常挂载。

    popup 附带的两条语义自行补齐：点外部关闭与「吞掉关闭的那次按下」（原
    WA_NoMouseReplay）由 show 期间的 app 级事件过滤器实现，Esc 关闭在 keyPressEvent。
    """

    def __init__(self, tray, *, noun="项目", width=284, anchor=None, parent=None):
        self._menu_width = width
        # 锚点默认沿用托盘入口 handle；标题栏项目胶囊复用同一菜单时显式传入胶囊。
        self._anchor_widget = anchor
        # NoDropShadowWindowHint：禁掉 Windows 对无边框顶层窗的系统直角投影
        # （会在透明边距外露出套层直角框），圆角表面由子面板独立绘制。
        super().__init__(
            parent if parent is not None else tray, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        )
        self.setObjectName("projectMenuPopup")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.tray = tray
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QFrame(self)
        panel.setObjectName("projectMenuSurface")
        outer.addWidget(panel)
        layout = self.panel_layout = QVBoxLayout(panel)
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(3)
        self.search = ChoiceSearch(f"搜索{noun}", panel)
        layout.addWidget(self.search)
        self.projects = ChoiceList(panel)
        self.projects.setAccessibleName(noun)
        self.projects.setFrameShape(QFrame.NoFrame)
        self.projects.setTextElideMode(Qt.ElideMiddle)
        self.projects.setIconSize(QSize(15, 15))
        layout.addWidget(self.projects)
        self.empty = QLabel(f"没有匹配的{noun}", panel)
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty)
        self._populate(panel, layout)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._choose_current)
        self.search.installEventFilter(self)
        self.projects.itemClicked.connect(self._choose)
        self.projects.itemActivated.connect(self._choose)
        self.setStyleSheet(f"""
            QWidget#projectMenuPopup {{ background: transparent; border: none; }}
            QFrame#projectMenuSurface {{ background: {Colors.CARD_BG.format(alpha=255)};
                border: 1px solid {Colors.BORDER}; border-radius: 12px; }}
            QLabel, QLineEdit, QListWidget, QPushButton {{ {get_font_family_css()} {font_size_css(13)}
                color: {Colors.TEXT_PRIMARY}; background: transparent; border: none; }}
            QLineEdit {{ padding: 5px 4px; }}
            QListWidget {{ outline: none; }}
            QLabel {{ color: {Colors.TEXT_SECONDARY}; {get_font_family_css()} {font_size_css(12)} }}
            QListWidget::item {{ padding: 5px 30px 5px 8px; border-radius: 7px; }}
            QListWidget::item:selected {{ background: {Colors.SELECTED_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QListWidget::item:hover, QPushButton:hover, QPushButton:focus {{
                background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton {{ text-align: left; border-radius: 7px; padding: 5px 8px; }}
        """)
        self.projects.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(4))
        self.ensurePolished()
        # 固定显示整行，搜索框字号较大时也不在列表下缘截断下一项。
        self._row_height = self.projects.sizeHintForRow(0) if self.projects.count() else self.search.height()
        self.empty.setFixedHeight(self._row_height)
        self._filter("")

    def _populate(self, panel, layout):
        raise NotImplementedError

    def open_above(self):
        self.show()
        # macOS 第一次 show 会移动 Tool 窗口，重新对齐锚点后再接入输入法。
        self._position()
        self.activateWindow()
        self.search.setFocus(Qt.OtherFocusReason)

    @staticmethod
    def _divider(parent):
        line = QFrame(parent)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background-color: {Colors.BORDER}; border: none;")
        return line

    def _filter(self, query, *, keep_current=False):
        count = self.projects.filter_rows(query, keep_current=keep_current)
        self.projects.return_hint = bool(count and query.strip())
        self.search.set_match_count(count, self.projects.count())
        # 先移除旧占位再显示结果。空态与单项等高，外窗不会触发 resizeEvent，
        # 同步提交布局才能避免恢复首帧时列表压到搜索框、底部操作暂时缩小。
        swapped = self.empty.isHidden() != bool(count)
        self.projects.setFixedHeight(self._row_height * max(1, min(count, 7)))
        if count:
            self.empty.hide()
            self.projects.show()
        else:
            self.projects.hide()
            self.empty.show()
        self._position()
        if swapped and self.isVisible():
            self.panel_layout.activate()

    def _position(self):
        anchor = self._anchor_widget if self._anchor_widget is not None else self.tray.handle
        position_tray_menu(
            self, anchor, self.projects, self._row_height, self._menu_width, getattr(self.tray, "_host", None)
        )

    def _choose(self, item):
        if self.isVisible() and item is not None and not item.isHidden():
            self.close()
            self._select(item)

    def _select(self, item):
        raise NotImplementedError

    def _choose_current(self):
        self._choose(self.projects.currentItem())

    def showEvent(self, event):
        super().showEvent(event)
        # Tool 窗口没有 popup grab：点外部关闭、切到别的 app 关闭都在 app 级过滤器里补。
        QApplication.instance().installEventFilter(self)

    def hideEvent(self, event):
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if (
            watched is self.search
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp)
        ):
            QApplication.sendEvent(self.projects, event)
            return True
        kind = event.type()
        if kind == QEvent.MouseButtonPress:
            if not self.frameGeometry().contains(event.globalPos()):
                self.close()
                # 吞掉这次按下：等价原 popup 的 WA_NoMouseReplay，禁止下层控件
                # 在浮层关闭后「接力」响应（否则点项目按钮会关掉又立刻重开）。
                return True
        elif kind == QEvent.ApplicationDeactivate:
            self.close()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class _ProjectChevron(QWidget):
    """按钮尺寸固定，弹层开关只重绘箭头。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedSize(12, 12)
        self.level = 0.0
        self._turn = QVariantAnimation(self)
        self._turn.valueChanged.connect(self._frame)

    def _frame(self, value):
        self.level = value
        self.update()

    def set_open(self, opened):
        target = float(opened)
        duration = round(Animations.HOVER_MS * abs(target - self.level)) if self.isVisible() else 0
        if not retarget(
            self._turn, self.level, target, duration=duration, curve=Animations.EASE_HOVER, epsilon=1 / 255
        ):
            self._frame(target)

    def hideEvent(self, event):
        self._turn.stop()
        self.level = 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.translate(6, 6)
        painter.rotate(self.level * 180)
        get_icon("展开").paint(painter, QRect(-6, -6, 12, 12))


class _CreateProjectButton(QPushButton):
    """搜索无结果时，回车会用输入的名称打开新建对话框。"""

    _hint_level = 0.0
    _target = 0.0
    _hint_motion = None

    def set_suggested(self, suggested):
        target = float(suggested)
        if target == self._target:
            return
        self._target = target
        self.setAccessibleDescription("按回车使用搜索词新建项目" if suggested else "")
        if self._hint_motion is None:
            self._hint_motion = QVariantAnimation(self)
            self._hint_motion.valueChanged.connect(self._set_level)
        if not retarget(
            self._hint_motion,
            self._hint_level,
            target,
            duration=round(Animations.HOVER_MS * abs(target - self._hint_level)) if self.isVisible() else 0,
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._set_level(target)

    def _set_level(self, value):
        self._hint_level = value
        self.update()

    def hideEvent(self, a0):
        if self._hint_motion is not None:
            self._hint_motion.stop()
            self._hint_level = self._target
        super().hideEvent(a0)

    def paintEvent(self, a0):
        if self._hint_level:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            accent = qcolor_from_token(Colors.TEXT_ACCENT)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.setOpacity(0.11 * self._hint_level)
            painter.drawRoundedRect(QRectF(self.rect()), 7, 7)
            # 大字号时保留完整标题。重新出现结果后，回车提示立即交回选中行。
            draw_return_hint = getattr(choice_list, "draw_return_hint", None)
            if (
                self._target
                and draw_return_hint
                and self.width() >= self.fontMetrics().horizontalAdvance(self.text()) + 64
            ):
                draw_return_hint(painter, self.width() - 29, (self.height() - 16) / 2, accent, self._hint_level)
            painter.end()
        super().paintEvent(a0)


class _ProjectMenu(TrayMenu):
    def _set_chevron(self, opened):
        # 标题栏项目胶囊没有展开箭头，只有欢迎页托盘入口才带动画箭头。
        chevron = getattr(self.tray, "_chevron", None)
        if chevron is not None and not sip.isdeleted(chevron):
            chevron.set_open(opened)

    def showEvent(self, event):
        super().showEvent(event)
        self._set_chevron(True)

    def hideEvent(self, event):
        super().hideEvent(event)
        if not sip.isdeleted(self.tray):
            self._set_chevron(False)

    def _populate(self, panel, layout):
        tray = self.tray
        # 标题栏入口的父控件是胶囊，不能只靠查找托盘子控件关闭旧菜单。
        tray._project_changed.connect(self.close)
        names = list(dict.fromkeys([tray.project, *tray.list_projects()]))
        self.projects.set_names(names, get_icon("folder"), checked=-1 if tray.temporary else 0)
        layout.addWidget(self._divider(panel))
        self.temporary_action = QPushButton("临时会话", panel)
        self.temporary_action.clicked.connect(self.close)
        self.temporary_action.clicked.connect(tray.temporarySelected)
        self.temporary_action.setToolTip("切换为临时会话（不进入历史）")
        buttons = [self.temporary_action]
        self.create_action = None
        if not tray.temporary:
            self.create_action = _CreateProjectButton("新建项目", panel)
            self.create_action.clicked.connect(self._request_create)
            buttons.append(self.create_action)
            self.empty.setText("没有匹配的项目，按回车新建")
        add_tray_actions(layout, buttons)

    def _filter(self, query, *, keep_current=False):
        super()._filter(query, keep_current=keep_current)
        if self.create_action is not None:
            self.create_action.set_suggested(bool(query.strip()) and not self.empty.isHidden())

    def _choose_current(self):
        if self.create_action is not None and self.projects.currentItem() is None:
            self._request_create()
        else:
            super()._choose_current()

    def _request_create(self):
        if not self.isVisible():
            return
        name = self.search.text().strip() if self.projects.currentItem() is None else ""
        tray = self.tray
        self.close()
        if name:
            tray.createNamedRequested.emit(name)
        else:
            tray.createRequested.emit()

    def _select(self, item):
        self.tray.projectSelected.emit(item.text())


class ComposerTray(QFrame):
    """普通会话按行展示排队、撤销和项目。挂载抽屉后才共用顶栏与详情区。"""

    overlap = 8

    def __init__(self, input_layout, input_wrapper, sections):
        super().__init__(input_wrapper.parentWidget())
        self.setObjectName("composerTray")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        rows = self._rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, self.overlap)
        rows.setSpacing(0)
        self._queue, self._undo, self._project = sections
        self._plugins = None
        self._members = None
        self._suspended = False
        self._queue_open = False
        self.queue_button = None
        self._top = QGridLayout()
        self._top.setContentsMargins(4, 0, 4, 0)
        self._top.setHorizontalSpacing(3)
        self._top.setVerticalSpacing(0)
        self._top.addWidget(self._project, 0, 0)
        self._top.setColumnStretch(3, 1)
        self._history = None
        self._history_separate = False
        editor = getattr(self._project._host, "input_area", None)
        if hasattr(editor, "historyPositionChanged"):
            from .composer_history import HistoryControls

            self._history = HistoryControls(editor, self)
            self._top.addWidget(self._history, 0, 6)
            self._history.installEventFilter(self)
        rows.addWidget(self._queue)
        rows.addWidget(self._undo)
        rows.addLayout(self._top)
        self._queue.heightChanged.connect(self._sync_visibility)

        self._stack = QGridLayout()
        self._stack.setSpacing(0)
        self._stack.setColumnMinimumWidth(0, 12)
        self._stack.setColumnMinimumWidth(2, 12)
        self._stack.setColumnStretch(1, 1)
        self._stack.setRowStretch(2, 1)
        input_layout.removeWidget(input_wrapper)
        input_layout.insertLayout(0, self._stack)
        self._stack.addWidget(self, 0, 1, 2, 1)
        # 收起时外层可能晚一帧才缩小。空余高度留在输入框上面，保持下沿紧贴工具栏。
        self._stack.addWidget(input_wrapper, 1, 0, 2, 3, Qt.AlignBottom)
        self.stackUnder(input_wrapper)
        for section in sections:
            section.installEventFilter(self)
        from ..dependencies import base_events, event_bus

        event_bus().subscribe(base_events.EV_COMPOSER_ENTRIES_CHANGED, self._on_entries_changed)
        self.refresh_style()
        self.mount_plugin_entries()

    def _on_entries_changed(self, _payload):
        # 窗口关闭时 CardManager 先释放卡片，托盘可能仍收到插件热更新。
        if not sip.isdeleted(self) and not sip.isdeleted(self._queue):
            self.mount_plugin_entries()

    def mount_plugin_entries(self):
        """注册表已按优先级排序。原有条目仍只在欢迎页出现。"""
        from ..ui_plugin_registry import UIPluginRegistry

        scope = "chat" if self._project.isHidden() else "welcome"
        entries = [
            entry
            for entry in UIPluginRegistry.get_instance().get_region_entries("toolbar:composer_tray")
            if entry.metadata.get("scope", "welcome") in (scope, "all")
        ]
        if entries and self._plugins is None:
            from .composer_plugins import TrayPluginStrip

            self._plugins = TrayPluginStrip(self)
            self._top.addWidget(self._plugins, 0, 3)
            self._plugins.installEventFilter(self)
        if self._plugins is not None:
            self._plugins.sync(self._project._host, entries)
        self._sync_visibility()

    def notify_entries_refresh(self):
        if self._plugins is not None:
            self._plugins.refresh_entries()

    def refresh_style(self):
        self.setStyleSheet(f"""
            QFrame#composerTray {{ background: transparent; border: none; }}
            QFrame#composerTray[details="true"] {{ background: {Colors.HOVER_BG};
                border-top-left-radius: 12px; border-top-right-radius: 12px; }}
            QPushButton#trayPluginMore {{background:transparent; border:none; border-radius:7px;
                color:{Colors.TEXT_SECONDARY}; {font_size_css(12)} }}
            QPushButton#trayPluginMore:hover, QPushButton#trayPluginMore:focus {{background:{Colors.HOVER_BG_STRONG};}}
            QPushButton#teamAlert {{ {get_font_family_css()} {font_size_css(12)}
                color:{Colors.WARNING}; border:none; background:transparent; padding:4px; border-radius:6px; }}
            QPushButton#teamAlert:hover, QPushButton#teamAlert:focus {{ background:{Colors.HOVER_BG_STRONG}; }}
            QPushButton#queueToggle {{ {get_font_family_css()} {font_size_css(12)}
                color: {Colors.TEXT_SECONDARY}; border: none; padding: 5px 8px; border-radius: 7px; }}
            QPushButton#queueToggle:checked {{ background: transparent; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton#queueToggle:hover, QPushButton#queueToggle:focus {{ background: {Colors.HOVER_BG_STRONG}; }}
        """)
        if self.queue_button is not None:
            self.queue_button.setIcon(get_icon("todo"))
        if self._plugins is not None:
            self._plugins.refresh_style()

    def set_suspended(self, suspended: bool):
        self._suspended = suspended
        self._sync_visibility()

    def mount_members(self, members):
        """将共用的成员开关和列表放入当前输入区。"""
        if members is self._members:
            return
        self._members = members
        rows = self._rows
        rows.removeWidget(self._undo)
        self._top.addWidget(self._undo, 0, 5)
        rows.removeWidget(self._queue)
        rows.addWidget(self._queue)
        self._top.addWidget(members, 0, 1)
        self._top.addWidget(members.alert, 0, 4)
        rows.addWidget(members.strip)
        members.show()
        self._sync_visibility()

    def unmount_members(self, members):
        if members is not self._members:
            return
        self._members = None
        self._top.removeWidget(members)
        self._top.removeWidget(members.alert)
        members.alert.hide()
        members.alert.setParent(members)
        rows = self._rows
        rows.removeWidget(members.strip)
        members.strip.hide()
        members.strip.setParent(members)
        members.hide()
        # 复用原卡片，恢复独立页眉和撤销文案，保留编辑器及倒计时。
        self._top.removeWidget(self._undo)
        rows.removeWidget(self._queue)
        rows.insertWidget(0, self._queue)
        rows.insertWidget(1, self._undo)
        self._queue.set_drawer_expanded(None)
        self._undo.set_compact(False)
        self._project.set_compact(False)
        if self.queue_button is not None:
            self.queue_button.hide()
        self._sync_visibility()

    def _toggle_queue(self):
        self._queue_open = not self._queue_open
        self._sync_visibility()

    def show_members(self):
        self._queue_open = False
        self._sync_visibility()

    def _sync_visibility(self):
        if sip.isdeleted(self._queue) or sip.isdeleted(self._undo):
            return
        project = not self._project.isHidden()
        queue = not self._queue.isHidden()
        undo = not self._undo.isHidden()
        members = self._members
        plugins = self._plugins is not None and not self._plugins.isHidden()
        # 普通项目入口悬浮在卡片上方，仅共用详情区需要整行底色。
        details = queue or undo or members is not None
        if self.property("details") != details:
            self.setProperty("details", details)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()
        history = self._history is not None and not self._history.isHidden()
        if history:
            # 复用项目行右侧留白。团队和插件已有操作区时，回看独占一行。
            separate = members is not None or plugins
            if separate != self._history_separate:
                self._history_separate = separate
                self._top.removeWidget(self._history)
                if separate:
                    self._top.addWidget(self._history, 1, 0, 1, -1)
                else:
                    self._top.addWidget(self._history, 0, 6)
        visible = not self._suspended and (project or details or plugins or history)
        self._stack.setRowMinimumHeight(1, self.overlap if visible else 0)
        self.setVisible(visible)
        if not visible or members is None:
            return

        # 卡片可用性始终由 CardManager 决定。只切换详情区，保留队列编辑和撤销计时。
        if queue and self.queue_button is None:
            button = self.queue_button = QPushButton(get_icon("todo"), "", self)
            button.setObjectName("queueToggle")
            button.setCursor(Qt.PointingHandCursor)
            button.setIconSize(QSize(15, 15))
            button.setCheckable(True)
            button.clicked.connect(self._toggle_queue)
            self._top.addWidget(button, 0, 2)
        if self.queue_button is not None:
            self.queue_button.setVisible(queue)
        if queue:
            button = self.queue_button
            count = self._queue.entry_count
            button.setText(f"排队 {count}" if self.width() >= 490 else str(count))
            button.setToolTip(f"排队消息 {count} 条，当前回合结束后按顺序自动发送")
            button.setAccessibleName(f"排队消息 {count} 条")
            button.setChecked(self._queue_open)
            self._queue.set_drawer_expanded(self._queue_open)
        if undo:
            self._undo.set_compact(True)
        if project:
            self._project.set_compact(self.width() < 565)
        reserved = sum(
            w.sizeHint().width()
            for w in (self._project, self._undo, self.queue_button)
            if w is not None and not w.isHidden()
        )
        members.set_context(self.width(), self.width() - reserved - (54 if plugins else 21), queue and self._queue_open)

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        if a0.size().width() != a0.oldSize().width():
            self._sync_visibility()

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.ShowToParent, QEvent.HideToParent):
            if watched is self._project and not self._suspended:
                self.mount_plugin_entries()
                return super().eventFilter(watched, event)
            if watched is self._queue:
                # 新队列优先展示，清空后恢复该团队原来的展开偏好。
                self._queue_open = kind == QEvent.ShowToParent
            self._sync_visibility()
        return super().eventFilter(watched, event)


class ProjectTray(QFrame):
    projectSelected = pyqtSignal(str)
    temporarySelected = pyqtSignal()
    createRequested = pyqtSignal()
    createNamedRequested = pyqtSignal(str)
    _project_changed = pyqtSignal()

    def __init__(self, project, list_projects, parent, host=None):
        super().__init__(parent)
        self.list_projects = list_projects
        self._host = host
        self._compact = False
        self.setObjectName("projectTray")
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        self._row = row
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(4)
        self.handle = QPushButton(self)
        self.handle.setObjectName("projectTrayHandle")
        self.handle.setCursor(Qt.PointingHandCursor)
        self.handle.setIconSize(QSize(15, 15))
        self.handle.clicked.connect(self._open_menu)
        self._chevron = _ProjectChevron(self.handle)
        arrow_layout = QHBoxLayout(self.handle)
        arrow_layout.setContentsMargins(0, 0, 8, 0)
        arrow_layout.addWidget(self._chevron, 0, Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.handle)
        row.addStretch()
        self.refresh(project)

    def refresh(self, project, temporary=False):
        if hasattr(self, "project") and (self.project != project or self.temporary != temporary):
            cast(pyqtBoundSignal, self._project_changed).emit()
        self.project = project
        self.temporary = temporary
        label = "临时会话" if temporary else project
        self.handle.setToolTip(f"切换项目 · {label}")
        self.handle.setAccessibleName(f"切换项目，当前为 {label}")
        set_style_sheet_if_changed(
            self,
            f"""
            QFrame#projectTray {{ background: transparent; border: none; }}
            QPushButton#projectTrayHandle {{ {get_font_family_css()} {font_size_css(11)} color: {Colors.TEXT_SECONDARY};
                background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 4px 26px 4px 6px; }}
            QPushButton#projectTrayHandle:hover, QPushButton#projectTrayHandle:pressed {{
                color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; }}
            QPushButton#projectTrayHandle:focus {{ border-color: {Colors.INPUT_BORDER}; }}
        """,
        )
        self.handle.setIcon(get_icon("新建会话_temp" if temporary else "folder"))
        self._chevron.update()
        self.handle.ensurePolished()
        self._update_handle()
        parent = self.parentWidget()
        if isinstance(parent, ComposerTray):
            parent.notify_entries_refresh()

    def set_compact(self, compact: bool):
        if compact != self._compact:
            self._compact = compact
            self._update_handle()

    def _update_handle(self):
        label = "临时会话" if self.temporary else self.project
        text = self.handle.fontMetrics().elidedText(label, Qt.ElideMiddle, 170)
        self._chevron.setVisible(not self._compact)
        set_style_sheet_if_changed(
            self.handle, "QPushButton#projectTrayHandle { padding: 5px 7px; }" if self._compact else ""
        )
        self._row.setContentsMargins(0, 4, 1 if self._compact else 4, 4)
        display = "" if self._compact else text.replace("&", "&&")
        if self.handle.text() != display:
            self.handle.setText(display)

    def _open_menu(self):
        _ProjectMenu(self).open_above()

    def _open_menu_at(self, anchor):
        """在指定锚点弹出同一项目菜单（标题栏项目胶囊复用数据、样式与动作）。"""
        _ProjectMenu(self, anchor=anchor, parent=anchor).open_above()

    def hideEvent(self, event):
        super().hideEvent(event)
        for menu in self.findChildren(_ProjectMenu):
            menu.close()
