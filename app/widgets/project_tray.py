"""空会话输入框上沿的项目 / 分支栏。"""

from PyQt5.QtCore import QEvent, QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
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
    """独立浮层。项目过滤及窗口尺寸都不会改变输入区几何。"""

    def __init__(self, tray):
        super().__init__(tray, Qt.Popup | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_NoMouseReplay)
        self.tray = tray
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QFrame(self)
        panel.setObjectName("projectMenuSurface")
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(3)
        self.search = QLineEdit(panel)
        self.search.setPlaceholderText("搜索项目")
        self.search.setAccessibleName("搜索项目")
        self.search.addAction(get_icon("Search"), QLineEdit.LeadingPosition)
        layout.addWidget(self.search)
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
        for name in dict.fromkeys([tray.project, *tray.list_projects()]):
            item = QListWidgetItem(get_icon("folder"), name, self.projects)
            item.setData(Qt.UserRole, name == tray.project)
            item.setToolTip(name)
        for text, icon, signal in (
            ("新建项目", "folder-plus", tray.createRequested),
            ("管理项目", "folder", tray.manageRequested),
        ):
            action = QPushButton(get_icon(icon), text, panel)
            action.setCursor(Qt.PointingHandCursor)
            action.clicked.connect(self.close)
            action.clicked.connect(signal)
            layout.addWidget(action)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._choose_current)
        self.search.installEventFilter(self)
        self.projects.itemClicked.connect(self._choose)
        self.projects.itemActivated.connect(self._choose)
        self.setStyleSheet(f"""
            QFrame#projectMenuSurface {{ background: {Colors.CARD_BG.format(alpha=255)};
                border: 1px solid {Colors.BORDER}; border-radius: 12px; }}
            QLineEdit, QListWidget, QPushButton {{ {get_font_family_css()} {font_size_css(13)}
                color: {Colors.TEXT_PRIMARY}; background: transparent; border: none; }}
            QLineEdit {{ padding: 5px 4px; border-bottom: 1px solid {Colors.DIVIDER_COLOR}; }}
            QListWidget {{ outline: none; }}
            QListWidget::item {{ padding: 5px 30px 5px 8px; border-radius: 7px; }}
            QListWidget::item:selected, QListWidget::item:hover, QPushButton:hover, QPushButton:focus {{
                background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton {{ text-align: left; border-radius: 7px; padding: 5px 8px; }}
        """)
        self.projects.verticalScrollBar().setStyleSheet(get_unified_scrollbar_style(4))
        self._filter("")

    def _filter(self, query):
        needle = query.strip().casefold()
        first = None
        count = 0
        for i in range(self.projects.count()):
            item = self.projects.item(i)
            match = needle in item.text().casefold()
            item.setHidden(not match)
            if match:
                count += 1
                if first is None:
                    first = item
        self.projects.setCurrentItem(first)
        self.projects.setVisible(bool(count))
        row_height = self.projects.sizeHintForRow(self.projects.row(first)) if first else 0
        self.projects.setFixedHeight(row_height * min(count, 7))
        self._position()

    def _position(self):
        anchor = self.tray.handle.mapToGlobal(QPoint())
        screen = QApplication.screenAt(anchor) or self.tray.screen()
        bounds = screen.availableGeometry()
        self.setFixedWidth(min(284, bounds.width()))
        self.adjustSize()
        x = min(max(anchor.x(), bounds.left()), bounds.right() - self.width() + 1)
        y = max(bounds.top(), anchor.y() - self.height() - 4)
        self.move(x, min(y, bounds.bottom() - self.height() + 1))

    def _choose(self, item):
        if self.isVisible() and item is not None and not item.isHidden():
            self.close()
            self.tray.projectSelected.emit(item.text())

    def _choose_current(self):
        self._choose(self.projects.currentItem())

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Down, Qt.Key_Up):
            QApplication.sendEvent(self.projects, event)
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class ProjectTray(QFrame):
    projectSelected = pyqtSignal(str)
    manageRequested = pyqtSignal()
    createRequested = pyqtSignal()

    def __init__(self, project, list_projects, parent):
        super().__init__(parent)
        self.list_projects = list_projects
        self.setObjectName("projectTray")
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 2, 10, 2)
        row.setSpacing(6)
        self.handle = QPushButton(self)
        self.handle.setCursor(Qt.PointingHandCursor)
        self.handle.setIconSize(QSize(15, 15))
        self.handle.clicked.connect(self._open_menu)
        row.addWidget(self.handle)
        row.addStretch()
        self.refresh(project)

    def refresh(self, project):
        self.project = project
        self.handle.setToolTip(f"切换项目 · {project}")
        self.handle.setAccessibleName(f"切换项目，当前为 {project}")
        self.setStyleSheet(f"""
            QFrame#projectTray {{ background: {Colors.TOOLBAR_BG}; border-top-left-radius: 14px;
                border-top-right-radius: 14px; }}
            QPushButton {{ {get_font_family_css()} {font_size_css(12)} color: {Colors.TEXT_PRIMARY};
                background: transparent; border: 1px solid transparent; border-radius: 9px; padding: 3px 8px; }}
            QPushButton:hover, QPushButton:pressed {{ background: {Colors.HOVER_BG}; }}
            QPushButton:focus {{ border-color: {Colors.INPUT_BORDER}; }}
        """)
        self.handle.setIcon(get_icon("folder"))
        self.handle.ensurePolished()
        text = self.handle.fontMetrics().elidedText(project, Qt.ElideMiddle, 170)
        self.handle.setText(text.replace("&", "&&"))

    def _open_menu(self):
        menu = _ProjectMenu(self)
        menu.show()
        menu.search.setFocus(Qt.PopupFocusReason)

    def hideEvent(self, event):
        super().hideEvent(event)
        for menu in self.findChildren(_ProjectMenu):
            menu.close()
