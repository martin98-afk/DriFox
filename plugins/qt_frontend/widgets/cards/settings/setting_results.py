"""设置搜索结果复用左侧导航空间，按视口绘制，不为每个结果创建控件。"""

from functools import lru_cache
from typing import TYPE_CHECKING, cast

from PyQt5.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QRect,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtBoundSignal,
    pyqtSignal,
)
from PyQt5.QtGui import QFont, QFontMetrics, QPainter, QPen
from PyQt5.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate, QWidget

from ....utils.design_tokens import Colors, ControlMetrics, qcolor_from_token
from ....utils.motion import Animations, retarget
from ... import choice_list


class _StaticMark:
    """旧窗口的 choice_list 尚无动画标记，沿用委托绘制的选中背景。"""

    def _init_choice_mark(self):
        pass


if TYPE_CHECKING:
    from ...choice_list import ChoiceMarkMixin
else:
    ChoiceMarkMixin = getattr(choice_list, "ChoiceMarkMixin", _StaticMark)


class _Rows(QAbstractListModel):
    items = ()
    _batch = 48
    _count = 0
    start = 0

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._count

    def canFetchMore(self, parent):
        return not parent.isValid() and self.start + self._count < len(self.items)

    def fetchMore(self, parent):
        if self.canFetchMore(parent):
            self.ensure_row(self.start + self._count)

    def ensure_row(self, row):
        # 首尾循环或刷新后恢复远处的选择时，从目标附近开始。避免排版所有中间行。
        end = self.start + self._count
        if not 0 <= row < len(self.items):
            return
        if row < self.start - 1 or row > end:
            self.replace(self.items, row)
        elif row == end:
            count = min(self._batch, len(self.items) - end)
            self.beginInsertRows(QModelIndex(), self._count, self._count + count - 1)
            self._count += count
            self.endInsertRows()
        elif row < self.start:
            count = min(self._batch, self.start)
            self.beginInsertRows(QModelIndex(), 0, count - 1)
            self.start -= count
            self._count += count
            self.endInsertRows()

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= self._count:
            return None
        item = self.items[self.start + index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return " › ".join(item.path)
        if role == Qt.ItemDataRole.UserRole:
            return item
        return None

    def replace(self, items, row=0):
        self.beginResetModel()
        self.items = items
        self._count = min(self._batch, len(items))
        self.start = max(0, min(row - self._batch // 2, len(items) - self._count))
        self.endResetModel()


class _RowPainter(QStyledItemDelegate):
    flags = int(Qt.TextFlag.TextWrapAnywhere | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

    def __init__(self, view):
        super().__init__(view)
        # 只在此列表存活期间复用相同的标题和路径，换字体、换宽度均重新测量。
        self._height = lru_cache(maxsize=512)(self._measure)

    @staticmethod
    def _measure(font, width, text):
        return QFontMetrics(font).boundingRect(0, 0, width, 10000, _RowPainter.flags, text).height()

    def _layout(self, index):
        view = cast(QListView, self.parent())
        viewport = view.viewport()
        width = max(1, (viewport or view).width() - 24)
        item = index.data(Qt.ItemDataRole.UserRole)
        title = view.font()
        title.setPixelSize(max(13, view.fontMetrics().height() - 7))
        title.setWeight(QFont.DemiBold)
        detail = view.font()
        detail.setPixelSize(max(11, title.pixelSize() - 2))
        return item, title, detail, self._height(title, width, item.title), self._height(detail, width, item.breadcrumb)

    def sizeHint(self, option, index):
        _, _, _, header, trail = self._layout(index)
        return QSize(1, header + trail + 22)

    def paint(self, painter, option, index):
        if painter is None:
            return
        item, title, detail, header, trail = self._layout(index)
        rect = option.rect
        selected = option.state & QStyle.StateFlag.State_Selected
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if selected or option.state & QStyle.StateFlag.State_MouseOver:
            fill = qcolor_from_token(Colors.SELECTED_BG if selected else Colors.TAB_HOVER_BG)
            if selected:
                fill.setAlpha(round(fill.alpha() * 0.7))
            painter.setBrush(fill)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect.adjusted(0, 1, -2, -1), ControlMetrics.RADIUS, ControlMetrics.RADIUS)
        # 选中状态由左侧动效和底色表达，避免浅色强调文字叠在同色底上。
        painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
        painter.setFont(title)
        line = QRect(rect.left() + 10, rect.top() + 9, rect.width() - 24, header)
        painter.drawText(line, self.flags, item.title)
        painter.setFont(detail)
        painter.setPen(qcolor_from_token(Colors.TEXT_SECONDARY))
        line.translate(0, header + 4)
        line.setHeight(trail)
        painter.drawText(line, self.flags, item.breadcrumb)
        painter.restore()


class SettingResults(ChoiceMarkMixin, QListView):
    chosen = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName("设置搜索结果")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFrameShape(self.NoFrame)
        self.setStyleSheet("QListView { background: transparent; border: none; }")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setResizeMode(QListView.Adjust)
        self._rows = _Rows(self)
        self.setModel(self._rows)
        self.setItemDelegate(_RowPainter(self))
        self._init_choice_mark()
        bar = self.verticalScrollBar()
        assert bar is not None
        self._bar = bar
        self._bar.valueChanged.connect(self._check_top)
        chosen = cast(pyqtBoundSignal, self.chosen)
        cast(pyqtBoundSignal, self.clicked).connect(lambda index: chosen.emit(index.data(Qt.ItemDataRole.UserRole)))

    def _check_top(self, value):
        if value == 0 and self._rows.start:
            QTimer.singleShot(0, self._load_previous)

    def _load_previous(self):
        # 等 Qt 完成本轮滚动。向前补行时把原来的首行留在原处。
        model = self._rows
        if model.start and not self._bar.value() and self.isVisible():
            start = model.start
            model.ensure_row(start - 1)
            self.scrollTo(model.index(start - model.start, 0), QAbstractItemView.PositionAtTop)

    def replace(self, items, query=""):
        changed = query != getattr(self, "_query", "")
        selected = None if changed else self.currentIndex().data(Qt.ItemDataRole.UserRole)
        self._query = query
        row = items.index(selected) if selected and selected in items else 0
        if items != self._rows.items:
            self._rows.replace(items, row)
        self._select(row)
        if changed and items:
            # 相邻关键词可能命中完全相同的候选。Qt 对同一个 currentIndex 不会重新滚动。
            self.scrollToTop()

    def _select(self, row):
        model = self._rows
        model.ensure_row(row)
        self.setCurrentIndex(model.index(row - model.start, 0))

    def move_result(self, delta):
        model = self._rows
        if not model.items:
            return None
        self._select((model.start + self.currentIndex().row() + delta) % len(model.items))
        return self.currentIndex().data(Qt.ItemDataRole.UserRole)


class Highlight(QWidget):
    """临时覆盖目标控件，不修改其样式、值、焦点和输入事件。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("settingSearchHighlight")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._strength = 1.0
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)
        self.show()
        self.raise_()
        QTimer.singleShot(2400, self._dismiss)

    def eventFilter(self, a0, a1):
        if isinstance(a0, QWidget) and a1 is not None and a1.type() == QEvent.Type.Resize:
            self.setGeometry(a0.rect())
        return False

    def _dismiss(self):
        if self.isVisible() and Animations.motion_enabled():
            self._fade = QVariantAnimation(self)
            self._fade.valueChanged.connect(self._set_strength)
            if retarget(
                self._fade,
                self._strength,
                0.0,
                duration=Animations.EXIT_MS,
                curve=Animations.EASE_EXIT,
                epsilon=1 / 255,
                on_finished=self.deleteLater,
            ):
                return
        self.deleteLater()

    def _set_strength(self, strength):
        self._strength = strength
        self.update()

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setOpacity(self._strength)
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
        if parent is None:
            return False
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
                if page is not None and (page is widget or page.isAncestorOf(widget)):
                    parent.setCurrentIndex(i)
                    break
        elif callable(getattr(parent, "setExpand", None)):
            parent.setExpand(True)

    if not widget.isVisibleTo(root):
        return False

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


def _label_target(panel, title):
    """老版本表单允许缩写标题，只使用唯一匹配的标签，不读取编辑值。"""
    from PyQt5.QtWidgets import QAbstractButton, QLabel

    def normalized(text):
        return "".join(text.casefold().split()).rstrip("*：:")

    expected = normalized(title)
    choices = []
    for label in panel.findChildren((QLabel, QAbstractButton)):
        text = normalized(label.text())
        if not text:
            continue
        if text == expected:
            score = len(expected) + 1
        elif isinstance(label, QLabel) and len(text) >= 3 and len(text) * 2 >= len(expected):
            # 「提交描述生成提示词」→「生成提示词」，「复用语音输入插件的 Key」→「复用语音输入 Key」。
            letters = iter(expected)
            if not all(c in letters for c in text):
                continue
            score = len(text)
        else:
            continue
        choices.append((score, label))
    if not choices:
        return None
    best = max(score for score, _ in choices)
    matches = [label for score, label in choices if score == best]
    if len(matches) != 1:
        return None
    label = matches[0]
    if not isinstance(label, QLabel):
        return label
    if label.buddy():
        return label.buddy()
    parent = label.parentWidget()
    layout = parent.layout() if parent else None
    if layout and layout.count() == 2 and layout.indexOf(label) == 0:
        target = layout.itemAt(1)
        if target is not None:
            return target.widget() or label
    return label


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
            control = _label_target(panel, item.title)
        if control is not None:
            return reveal_control(panel, control)
    except Exception as exc:
        logger.warning(f"[设置搜索] {item.plugin} {item.key} 无法定位: {exc}")
    return False
