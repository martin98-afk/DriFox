"""设置搜索结果复用左侧导航空间，按视口绘制，不为每个结果创建控件。"""

from PyQt5.QtCore import QAbstractListModel, QModelIndex, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QFontMetrics, QPainter, QPen
from PyQt5.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate, QWidget

from ....utils.design_tokens import Colors, qcolor_from_token


class _Rows(QAbstractListModel):
    items = ()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.items):
            return None
        item = self.items[index.row()]
        if role in (Qt.DisplayRole, Qt.ToolTipRole, Qt.AccessibleTextRole):
            return " › ".join(item.path)
        if role == Qt.UserRole:
            return item
        return None

    def replace(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()


class _RowPainter(QStyledItemDelegate):
    flags = int(Qt.TextWrapAnywhere | Qt.AlignLeft | Qt.AlignTop)

    def _layout(self, index):
        view = self.parent()
        width = max(80, view.viewport().width() - 24)
        item = index.data(Qt.UserRole)
        title = QFont(view.font())
        title.setPixelSize(max(13, view.fontMetrics().height() - 6))
        title.setWeight(QFont.DemiBold)
        detail = QFont(view.font())
        detail.setPixelSize(max(11, title.pixelSize() - 2))
        header = QFontMetrics(title).boundingRect(0, 0, width, 10000, self.flags, item.title).height()
        trail = QFontMetrics(detail).boundingRect(0, 0, width, 10000, self.flags, item.breadcrumb).height()
        return item, title, detail, header, trail

    def sizeHint(self, option, index):
        _, _, _, header, trail = self._layout(index)
        return QSize(1, header + trail + 22)

    def paint(self, painter, option, index):
        item, title, detail, header, trail = self._layout(index)
        rect = option.rect
        selected = option.state & QStyle.State_Selected
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if selected or option.state & QStyle.State_MouseOver:
            painter.setBrush(qcolor_from_token(Colors.SELECTED_BG if selected else Colors.TAB_HOVER_BG))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect.adjusted(0, 1, -2, -1), 8, 8)
        painter.setPen(qcolor_from_token(Colors.TEXT_ACCENT if selected else Colors.TEXT_PRIMARY))
        painter.setFont(title)
        line = QRect(rect.left() + 10, rect.top() + 9, rect.width() - 24, header)
        painter.drawText(line, self.flags, item.title)
        painter.setFont(detail)
        painter.setPen(qcolor_from_token(Colors.TEXT_SECONDARY))
        line.translate(0, header + 4)
        line.setHeight(trail)
        painter.drawText(line, self.flags, item.breadcrumb)
        painter.restore()


class SettingResults(QListView):
    chosen = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("设置搜索结果")
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFrameShape(self.NoFrame)
        self.setStyleSheet("QListView { background: transparent; border: none; }")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setResizeMode(QListView.Adjust)
        self.setLayoutMode(QListView.Batched)
        self.setBatchSize(20)
        self.setModel(_Rows(self))
        self.setItemDelegate(_RowPainter(self))
        self.clicked.connect(lambda index: self.chosen.emit(index.data(Qt.UserRole)))

    def replace(self, items, query=""):
        selected = self.currentIndex().data(Qt.UserRole) if query == getattr(self, "_query", "") else None
        self._query = query
        if items != self.model().items:
            self.model().replace(items)
        self.setCurrentIndex(self.model().index(items.index(selected) if selected and selected in items else 0))

    def move_result(self, delta):
        row = (self.currentIndex().row() + delta) % self.model().rowCount()
        self.setCurrentIndex(self.model().index(row))
        return self.currentIndex().data(Qt.UserRole)


class Highlight(QWidget):
    """临时覆盖目标控件，不修改其样式、值、焦点和输入事件。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("settingSearchHighlight")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        QTimer.singleShot(2400, self.deleteLater)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        painter.setPen(QPen(accent, 2))
        accent.setAlpha(23)
        painter.setBrush(accent)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
        painter.end()

def reveal_control(root, widget):
    """自外向内选择嵌套面板，再从内向外滚动。限于所属页面子树。"""
    from PyQt5 import sip
    from PyQt5.QtWidgets import QScrollArea, QStackedWidget, QTabWidget, QToolBox

    if not isinstance(widget, QWidget) or sip.isdeleted(widget):
        return False
    if widget is not root and not root.isAncestorOf(widget):
        return False
    parents = []
    child = widget
    while child is not root:
        parent = child.parentWidget()
        parents.append((parent, child))
        child = parent
    for parent, child in reversed(parents):
        if isinstance(parent, QStackedWidget):
            tabs = parent.parentWidget()
            if isinstance(tabs, QTabWidget):
                tabs.setCurrentWidget(child)
            else:
                parent.setCurrentWidget(child)
        elif isinstance(parent, QToolBox):
            for i in range(parent.count()):
                page = parent.widget(i)
                if page is widget or page.isAncestorOf(widget):
                    parent.setCurrentIndex(i)
                    break
        elif callable(getattr(parent, "setExpand", None)):
            parent.setExpand(True)

    owner = root.window()
    previous = getattr(owner, "_settings_highlight", None)
    if previous is not None and not sip.isdeleted(previous):
        previous.hide()
        previous.deleteLater()
    marker = Highlight(widget)
    owner._settings_highlight = marker

    def settle():
        if sip.isdeleted(marker) or sip.isdeleted(owner) or owner._settings_highlight is not marker:
            return
        marker.setGeometry(widget.rect())
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and parent.widget() is not None:
                parent.ensureWidgetVisible(widget, 6, 12)
            if parent is owner:
                break
            parent = parent.parentWidget()

    # 首开需要等待表单、折叠组和外层滚动范围落定。切换目标后旧回调不抢滚动。
    QTimer.singleShot(0, settle)
    QTimer.singleShot(100, settle)
    return True


def reveal_custom(panel, item):
    """自定义卡声明的 key 可用 objectName 解析，也可由插件切页后返回控件。"""
    from loguru import logger

    if panel is None:
        return False
    if not item.key:
        return reveal_control(panel, panel)
    try:
        jump = getattr(panel, "reveal_setting", None)
        if callable(jump):
            widget = jump(item.key)
            if widget is True:  # Web 或异步面板负责最终定位
                return True
            if isinstance(widget, QWidget):
                return reveal_control(panel, widget)
        control = panel.findChild(QWidget, item.key)
        if control is None:
            # 兼容直接使用公开表单组件、声明了可访问名称的旧版面板。
            for child in panel.findChildren(QWidget):
                if child.accessibleName() == item.title or child.property("settingKey") == item.key:
                    control = child
                    break
        if control is None:
            # 旧设置卡常用同一行的静态标签代替 objectName。仅比对已声明的标题。
            from PyQt5.QtWidgets import QAbstractButton, QLabel

            for child in panel.findChildren((QLabel, QAbstractButton)):
                if child.text().strip().rstrip(" *：:") != item.title:
                    continue
                control = child
                if isinstance(child, QLabel):
                    row = child.parentWidget()
                    control = child.buddy() or (row if row is not panel else child)
                break
        if control is not None:
            return reveal_control(panel, control)
    except Exception as exc:
        logger.warning(f"[设置搜索] {item.plugin} {item.key} 无法定位: {exc}")
    return False
