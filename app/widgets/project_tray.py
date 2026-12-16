"""空会话输入框上沿的项目 / 分支栏。"""

from loguru import logger
from PyQt5.QtCore import QEvent, QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from app.utils.design_tokens import Colors, font_size_css, get_unified_scrollbar_style
from app.utils.utils import get_font_family_css, get_icon


class _ProjectRow(QStyledItemDelegate):
    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.State_HasFocus
        super().paint(painter, opt, index)
        if index.data(Qt.UserRole):
            rect = opt.rect
            get_icon("check").paint(painter, QRect(rect.right() - 24, rect.center().y() - 7, 14, 14))


class _ProjectMenu(QWidget):
    """独立浮层。项目过滤及窗口尺寸都不会改变输入区几何。

    刻意不用 Qt.Popup：macOS 上它映射到 canBecomeKeyWindow=NO 的 QNSPanel（实测
    Qt.Popup show 之后 canBecomeKey 恒 False），成不了 key window，AppKit 就不会给
    窗口挂 NSTextInputClient 输入上下文——搜索框里拼音/候选词全部失效，只剩原始
    按键直接上屏成英文，WA_InputMethodEnabled 也救不回来。改 Qt.Tool：同为 QNSPanel
    但 canBecomeKey=YES，activateWindow() 后 isKey=True，IME 正常挂载。

    popup 附带的两条语义自行补齐：点外部关闭与「吞掉关闭的那次按下」（原
    WA_NoMouseReplay）由 show 期间的 app 级事件过滤器实现，Esc 关闭在 keyPressEvent。
    """

    def __init__(self, tray):
        # NoDropShadowWindowHint：禁掉 Windows 对无边框顶层窗的系统直角投影
        #（会在透明边距外露出套层直角框），圆角表面由子面板独立绘制。
        super().__init__(tray, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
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
        self.search = QLineEdit(panel)
        self.search.setPlaceholderText("搜索项目")
        self.search.setAccessibleName("搜索项目")
        search_row = QHBoxLayout()
        search_row.setContentsMargins(8, 0, 0, 0)
        search_icon = QLabel(panel)
        search_icon.setPixmap(get_icon("Search").pixmap(14, 14))
        search_row.addWidget(search_icon)
        search_row.addWidget(self.search)
        layout.addLayout(search_row)
        layout.addWidget(self._divider(panel))
        self.projects = QListWidget(panel)
        self.projects.setAccessibleName("项目")
        self.projects.setFrameShape(QFrame.NoFrame)
        self.projects.setItemDelegate(_ProjectRow(self.projects))
        self.projects.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.projects.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.projects.setTextElideMode(Qt.ElideMiddle)
        self.projects.setMouseTracking(True)
        self.projects.setIconSize(QSize(15, 15))
        layout.addWidget(self.projects)
        self.empty = QLabel("没有匹配的项目", panel)
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty)
        for name in dict.fromkeys([tray.project, *tray.list_projects()]):
            item = QListWidgetItem(get_icon("folder"), name, self.projects)
            item.setData(Qt.UserRole, not tray.temporary and name == tray.project)
        layout.addWidget(self._divider(panel))
        for text, icon, signal in (
            ("临时会话", "新建会话_temp", tray.temporarySelected),
            ("新建项目", "folder-plus", tray.createRequested),
            ("管理项目", "folder", tray.manageRequested),
        ):
            action = QPushButton(get_icon(icon), text, panel)
            action.setIconSize(QSize(15, 15))
            action.setCursor(Qt.PointingHandCursor)
            action.clicked.connect(self.close)
            action.clicked.connect(signal)
            layout.addWidget(action)
            if text == "临时会话":
                self.temporary_action = action
                action.setToolTip("在独立标签页中开始临时会话，对话不进入历史")
            elif tray.temporary:
                action.hide()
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
            QListWidget::item:selected, QListWidget::item:hover, QPushButton:hover, QPushButton:focus {{
                background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton {{ text-align: left; border-radius: 7px; padding: 5px 8px; }}
        """)
        self.projects.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(4))
        self.ensurePolished()
        self._row_height = self.projects.sizeHintForRow(0)
        self.empty.setFixedHeight(self._row_height)
        self._filter("")

    @staticmethod
    def _divider(parent):
        line = QFrame(parent)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background-color: {Colors.BORDER}; border: none;")
        return line

    def _filter(self, query):
        needle = query.strip().casefold()
        current = None
        count = 0
        for i in range(self.projects.count()):
            item = self.projects.item(i)
            match = needle in item.text().casefold()
            item.setHidden(not match)
            if match:
                count += 1
                if current is None or item.data(Qt.UserRole):
                    current = item
        self.projects.setCurrentItem(current)
        self.projects.setVisible(count > 0)
        self.empty.setVisible(count == 0)
        self.projects.setFixedHeight(self._row_height * max(1, min(count, 7)))
        self._position()

    def _position(self):
        anchor = self.tray.handle.mapToGlobal(QPoint())
        screen = QApplication.screenAt(anchor) or self.tray.screen()
        bounds = screen.availableGeometry()
        self.setFixedWidth(min(284, bounds.width()))
        self.panel_layout.invalidate()
        self.setFixedHeight(self.panel_layout.totalSizeHint().height())
        x = min(max(anchor.x(), bounds.left()), bounds.right() - self.width() + 1)
        y = max(bounds.top(), anchor.y() - self.height() - 4)
        self.move(x, min(y, bounds.bottom() - self.height() + 1))

    def _choose(self, item):
        if self.isVisible() and item is not None and not item.isHidden():
            self.close()
            self.tray.projectSelected.emit(item.text())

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
        if watched is self.search and event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Down, Qt.Key_Up):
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


class ComposerTray(QFrame):
    """项目、排队消息和撤销提示共用输入框背后的托盘。"""

    overlap = 8

    def __init__(self, input_layout, input_wrapper, sections):
        super().__init__(input_wrapper.parentWidget())
        self.setObjectName("composerTray")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, self.overlap)
        rows.setSpacing(0)
        self._sections = sections
        for section in sections:
            rows.addWidget(section)

        self._stack = QGridLayout()
        self._stack.setSpacing(0)
        self._stack.setColumnMinimumWidth(0, 12)
        self._stack.setColumnMinimumWidth(2, 12)
        self._stack.setColumnStretch(1, 1)
        self._stack.setRowStretch(2, 1)
        input_layout.removeWidget(input_wrapper)
        input_layout.insertLayout(0, self._stack)
        self._stack.addWidget(self, 0, 1, 2, 1)
        self._stack.addWidget(input_wrapper, 1, 0, 2, 3)
        self.stackUnder(input_wrapper)
        for section in sections:
            section.installEventFilter(self)
        self.refresh_style()
        self._sync_visibility()

    def refresh_style(self):
        self.setStyleSheet(f"""
            QFrame#composerTray {{ background: {Colors.HOVER_BG}; border: none;
                border-top-left-radius: 12px; border-top-right-radius: 12px; }}
        """)

    def _sync_visibility(self):
        visible = any(not section.isHidden() for section in self._sections)
        self._stack.setRowMinimumHeight(1, self.overlap if visible else 0)
        self.setVisible(visible)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.ShowToParent, QEvent.HideToParent):
            self._sync_visibility()
        return super().eventFilter(watched, event)


class ProjectTray(QFrame):
    projectSelected = pyqtSignal(str)
    temporarySelected = pyqtSignal()
    manageRequested = pyqtSignal()
    createRequested = pyqtSignal()

    def __init__(self, project, list_projects, parent, host=None):
        super().__init__(parent)
        self.list_projects = list_projects
        self._host = host
        self._mounted_entries = set()
        self._entry_widgets = []
        self.setObjectName("projectTray")
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        self._row = row
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(4)
        self.handle = QPushButton(self)
        self.handle.setObjectName("projectTrayHandle")
        self.handle.setCursor(Qt.PointingHandCursor)
        self.handle.setIconSize(QSize(15, 15))
        self.handle.clicked.connect(self._open_menu)
        self._chevron = QLabel(self.handle)
        self._chevron.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        arrow_layout = QHBoxLayout(self.handle)
        arrow_layout.setContentsMargins(0, 0, 8, 0)
        arrow_layout.addWidget(self._chevron, 0, Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.handle)
        row.addStretch()
        # stretch 引用：分支标签会往 index 1 插（main_widget._place_branch_widget），
        # 插件条目以它为锚点插入，不依赖「stretch 恒为最后一项」
        self._stretch = row.itemAt(row.count() - 1).spacerItem()
        self.refresh(project)

    def mount_plugin_entries(self):
        """把 ``toolbar:composer_tray`` 区域的插件条目挂进来（幂等）

        条目 payload 约定：``(host) -> QWidget`` 工厂。只接受工厂：每个窗口
        一个 ProjectTray，直接传 QWidget 实例会在第二个窗口 reparent 时把控件
        从第一个窗口抢走。
        首次调用发生在构造末尾；插件晚于窗口加载时由 refresh() 补挂。
        """
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            entries = UIPluginRegistry.get_instance().get_region_entries("toolbar:composer_tray")
        except Exception as e:
            logger.warning(f"[ProjectTray] 读取托盘插件条目失败: {e}")
            return
        for entry in entries:
            if entry.entry_id in self._mounted_entries:
                continue
            if not callable(entry.payload):
                logger.warning(
                    f"[ProjectTray] 托盘条目 {entry.entry_id} payload 必须是 (host)->QWidget 工厂，已跳过"
                )
                continue
            try:
                widget = entry.payload(self._host)
            except Exception as e:
                logger.warning(f"[ProjectTray] 托盘条目 {entry.entry_id} 构造失败: {e}")
                continue
            if widget is None:
                continue
            anchor = self._row.indexOf(self._stretch)
            self._row.insertWidget(anchor if anchor >= 0 else self._row.count() - 1, widget)
            self._mounted_entries.add(entry.entry_id)
            self._entry_widgets.append(widget)

    def rebuild_plugin_entries(self):
        """插件热重载后重建已挂条目（旧实例持有旧插件的类，不重建就跑旧代码）"""
        for widget in list(self._entry_widgets):
            try:
                self._row.removeWidget(widget)
                widget.setParent(None)
                widget.deleteLater()
            except (RuntimeError, AttributeError):
                pass
        self._entry_widgets.clear()
        self._mounted_entries.clear()
        self.mount_plugin_entries()

    def notify_entries_refresh(self):
        """通知已挂载条目与项目/会话状态同步（条目可选实现 on_tray_refresh）"""
        for widget in list(self._entry_widgets):
            hook = getattr(widget, "on_tray_refresh", None)
            if callable(hook):
                try:
                    hook()
                except Exception as e:
                    logger.warning(f"[ProjectTray] 托盘条目刷新失败: {e}")

    def refresh(self, project, temporary=False):
        self.project = project
        self.temporary = temporary
        label = "临时会话" if temporary else project
        self.handle.setToolTip(f"切换项目 · {label}")
        self.handle.setAccessibleName(f"切换项目，当前为 {label}")
        self.setStyleSheet(f"""
            QFrame#projectTray {{ background: transparent; border: none; }}
            QPushButton#projectTrayHandle {{ {get_font_family_css()} {font_size_css(12)} color: {Colors.TEXT_PRIMARY};
                background: {Colors.CARD_BG_SOLID}; border: 1px solid transparent; border-radius: 8px; padding: 4px 26px 4px 10px; }}
            QPushButton#projectTrayHandle:hover, QPushButton#projectTrayHandle:pressed {{ background: {Colors.HOVER_BG}; }}
            QPushButton#projectTrayHandle:focus {{ border-color: {Colors.INPUT_BORDER}; }}
        """)
        self.handle.setIcon(get_icon("新建会话_temp" if temporary else "folder"))
        self._chevron.setPixmap(get_icon("展开").pixmap(12, 12))
        self.handle.ensurePolished()
        text = self.handle.fontMetrics().elidedText(label, Qt.ElideMiddle, 170)
        self.handle.setText(text.replace("&", "&&"))
        # 插件条目：晚于窗口加载时补挂；已挂条目跟随项目/会话切换刷新
        self.mount_plugin_entries()
        self.notify_entries_refresh()

    def _open_menu(self):
        menu = _ProjectMenu(self)
        menu.show()
        # macOS 上 setFixedSize 的 popup 首次 show 会被 Cocoa 上移约 20px（Windows 无此行为），
        # 显示后按同一锚点重定位一次，菜单底边才真正贴住项目按钮。
        menu._position()
        # Tool 窗口 show 时不会自动激活；不成为 key window 输入法依然挂不上来。
        menu.activateWindow()
        menu.search.setFocus(Qt.OtherFocusReason)

    def hideEvent(self, event):
        super().hideEvent(event)
        for menu in self.findChildren(_ProjectMenu):
            menu.close()
