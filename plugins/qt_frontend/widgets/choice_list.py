"""短菜单共用的单选列表，焦点标记只在相邻行间平移。"""

from typing import TYPE_CHECKING

from PyQt5.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QIcon, QPainter, QPen
from PyQt5.QtWidgets import (
    QLineEdit,
    QListWidget,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
)

from ..utils.design_tokens import Animations, Colors, ControlMetrics, qcolor_from_token, scale_font_size
from ..utils.motion import retarget
from ..utils.appearance import get_icon
from .composer_buttons import ComposerButton


def draw_search_track(painter: QPainter, rect: QRectF, progress: float):
    """查找栏共用的当前项位置线。小范围命中仍保留可辨认的圆头。"""
    if progress <= 0 or rect.width() < 2:
        return
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    accent = qcolor_from_token(Colors.TEXT_ACCENT)
    accent.setAlpha(38)
    painter.setBrush(accent)
    painter.drawRoundedRect(rect, 1, 1)
    accent.setAlpha(220)
    painter.setBrush(accent)
    filled = QRectF(rect)
    filled.setWidth(max(2, rect.width() * progress))
    painter.drawRoundedRect(filled, 1, 1)
    painter.restore()


class ChoiceSearch(QLineEdit):
    """菜单搜索。候选数与清除键预留固定位置，焦点和数字的反馈只涉及绘制。"""

    def __init__(self, placeholder, parent):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setAccessibleName(placeholder)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(max(ControlMetrics.HEIGHT, scale_font_size(13) + 18))
        self._lens = get_icon("Search")
        self._count = ""
        self._digits = 0
        self._badge_width = 0
        self._progress = 0.0
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._set_progress)
        self._count_level = 1.0
        self._count_anim = QVariantAnimation(self)
        self._count_anim.valueChanged.connect(self._set_count_level)
        self._focus_level = 0.0
        self._focus_anim = QVariantAnimation(self)
        self._focus_anim.valueChanged.connect(self._set_level)
        button = self.clear_button = ComposerButton(self)
        button.setIcon(get_icon("关闭"))
        button.setIconSize(QSize(12, 12))
        button.setAccessibleName("清空搜索")
        button.setToolTip("清空搜索")
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(self._clear_query)
        button.hide()

    def _clear_query(self):
        self.clear()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_match_count(self, count, total):
        self.set_feedback(str(count), f"共 {total} 项，匹配 {count} 项", digits=len(str(total)))

    def _set_progress(self, value):
        self._progress = value
        self.update(0, self.height() - 6, self.width(), 6)

    def set_feedback(self, label: str, description: str, *, digits: int = 5, progress: float = 0.0):
        """支持分阶段搜索。数字区预留固定宽度，状态变化只过渡文字。"""
        self.clear_button.setVisible(bool(self.text()))
        self.setAccessibleDescription(description)
        if progress or self._progress or self._slide.state():
            # 数字在按键当拍更新，位置线从上一帧接续。相同的磁盘回执不重启动画。
            if not progress or not self.isVisible() or not Animations.motion_enabled():
                self._slide.stop()
                self._progress = progress
            elif not self._slide.state() or self._slide.endValue() != progress:
                if not retarget(
                    self._slide,
                    self._progress,
                    progress,
                    duration=Animations.HOVER_MS,
                    curve=Animations.EASE_HOVER,
                    epsilon=1 / max(1, self.width()),
                ):
                    self._progress = progress
        if digits != self._digits:
            self._digits = digits
            self._reserve_count()
        if self._count != label:
            self._count = label
            # 连续输入不重复拉低透明度，最新结果始终可读。
            if not label or not self.isVisible() or not Animations.motion_enabled():
                self._count_anim.stop()
                self._count_level = 1.0
            elif not self._count_anim.state():
                retarget(
                    self._count_anim,
                    0.55,
                    1.0,
                    duration=Animations.HOVER_MS,
                    curve=Animations.EASE_HOVER,
                    epsilon=1 / 255,
                )
        self.update()

    def _reserve_count(self):
        # 数字字体可能非等宽，预留最宽字形，连同两侧留白及清空按钮。
        metrics = self.fontMetrics()
        width = max(metrics.horizontalAdvance(d) for d in "0123456789") * self._digits
        self._badge_width = max(22, width + 12)
        self._sync_margins()

    def _sync_margins(self):
        # 极窄面板优先保留输入、清除和无障碍说明，不能把光标挤出内容区。
        right = 38 + (self._badge_width if self.width() >= self._badge_width + 104 else 0)
        if self.textMargins().right() != right:
            self.setTextMargins(24, 0, right, 0)

    def changeEvent(self, a0):
        super().changeEvent(a0)
        if a0 is not None and a0.type() == QEvent.Type.FontChange and getattr(self, "_digits", 0):
            self._reserve_count()

    def _set_count_level(self, value):
        self._count_level = value
        width = self.textMargins().right()
        self.update(self.width() - width, 0, width, self.height())

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self.clear_button.move(self.width() - 31, (self.height() - 28) // 2)
        self._sync_margins()

    def _set_level(self, value):
        self._focus_level = value
        self.update()

    def _focus_to(self, target):
        if not retarget(
            self._focus_anim,
            self._focus_level,
            target,
            epsilon=1 / 255,
            duration=round(Animations.HOVER_MS * abs(target - self._focus_level)) if self.isVisible() else 0,
            curve=Animations.EASE_HOVER,
        ):
            self._set_level(target)

    def focusInEvent(self, a0):
        super().focusInEvent(a0)
        self._focus_to(1.0)

    def focusOutEvent(self, a0):
        super().focusOutEvent(a0)
        self._focus_to(0.0)

    def hideEvent(self, a0):
        super().hideEvent(a0)
        self._count_anim.stop()
        self._count_level = 1.0
        if self._slide.state():
            self._slide.stop()
            self._progress = self._slide.endValue()
        self._focus_anim.stop()
        self._focus_level = 0.0

    def paintEvent(self, a0):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = ControlMetrics.RADIUS
        painter.setBrush(qcolor_from_token(Colors.CARD_BG_DIM))
        painter.setPen(QPen(qcolor_from_token(Colors.BORDER)))
        painter.drawRoundedRect(rect, radius, radius)
        if self._focus_level:
            accent = qcolor_from_token(Colors.TEXT_ACCENT)
            accent.setAlpha(round(200 * self._focus_level))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(accent))
            painter.drawRoundedRect(rect, radius, radius)
        self._lens.paint(painter, 9, (self.height() - 14) // 2, 14, 14)
        if self._count and self.textMargins().right() > 38:
            right = self.width() - (34 if self.text() else 8)
            height = min(self.height() - 6, painter.fontMetrics().height() + 4)
            width = max(22, painter.fontMetrics().horizontalAdvance(self._count) + 12)
            if right - width >= 28:
                badge = QRectF(right - width, (self.height() - height) / 2, width, height)
                tint = qcolor_from_token(Colors.TEXT_ACCENT)
                tint.setAlpha(round(16 + 22 * self._focus_level))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(tint)
                painter.drawRoundedRect(badge, height / 2, height / 2)
                painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
                painter.setOpacity(self._count_level)
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._count)
        if self._progress:
            painter.setOpacity(1)
            draw_search_track(painter, QRectF(9, self.height() - 5, self.width() - 18, 2), self._progress)
        painter.end()
        super().paintEvent(a0)


def draw_return_hint(painter, x, y, accent, level=1.0):
    """回车键帽占用原有行尾留白，不参与布局，也不依赖系统字体中的符号。"""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setOpacity(level)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.translate(x + 3 * (1 - level), y)
    painter.setPen(QPen(accent, 1))
    painter.drawRoundedRect(QRectF(0.5, 0.5, 21, 15), 4, 4)
    painter.setPen(QPen(accent, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPolyline(QPointF(15, 5), QPointF(15, 9), QPointF(6, 9))
    painter.drawPolyline(QPointF(9, 6), QPointF(6, 9), QPointF(9, 12))
    painter.restore()


class _ChoiceRow(QStyledItemDelegate):
    """右侧勾表示已生效的选项，左侧短线表示按回车将选择的行。"""

    def __init__(self, parent: "ChoiceList"):
        super().__init__(parent)
        self._checked_role = parent.checked_role
        self.shared_icon = QIcon()
        self.row_height = 0

    def sizeHint(self, option, index):
        if self.row_height:
            return QSize(0, self.row_height)
        return super().sizeHint(option, index)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if option is not None and not self.shared_icon.isNull() and option.icon.isNull():
            option.icon = self.shared_icon
            option.features |= QStyleOptionViewItem.HasDecoration

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, opt, index)
        if index.data(self._checked_role):
            rect = opt.rect
            get_icon("check").paint(painter, QRect(rect.right() - 24, rect.center().y() - 7, 14, 14))

    def helpEvent(self, event, view, option, index):
        # 大列表只在指针停留时测量当前行。禁用原因、路径等业务提示仍优先展示。
        if (
            event is not None
            and view is not None
            and event.type() == QEvent.Type.ToolTip
            and index.isValid()
            and not index.data(Qt.ItemDataRole.ToolTipRole)
        ):
            text = index.data(Qt.ItemDataRole.DisplayRole) or ""
            if option.fontMetrics.horizontalAdvance(text) > option.rect.width() - 60:
                QToolTip.showText(event.globalPos(), text, view.viewport(), option.rect)
                return True
        return super().helpEvent(event, view, option, index)


# 两种列表均为 QListView。运行时只让具体控件继承 Qt 类型，避免重复构造。
if TYPE_CHECKING:
    from PyQt5.QtWidgets import QListView as _MarkView
else:
    _MarkView = object


class ChoiceMarkMixin(_MarkView):
    """单选列表共用的行标记。模型就绪后初始化，变量行高也按实际中心续接。"""

    _mark_y = None
    _return_hint_role = None

    def _init_choice_mark(self):
        self._mark_y = None
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._move_mark)
        selection, model = self.selectionModel(), self.model()
        assert selection is not None and model is not None
        selection.currentChanged.connect(self._on_choice_changed)
        model.modelAboutToBeReset.connect(self._snap_mark)
        bar = self.verticalScrollBar()
        if bar is not None:
            bar.valueChanged.connect(self._snap_mark)

    def _on_choice_changed(self, current, previous):
        if not self.isVisible() or not current.isValid() or not previous.isValid():
            self._snap_mark()
            return
        before = self.visualRect(previous)
        after = self.visualRect(current)
        # 过滤后、跨页或滚动时不在无关行上扫过。
        viewport = self.viewport()
        if (
            viewport is None
            or before.isEmpty()
            or after.isEmpty()
            or not viewport.rect().contains(after)
            or abs(before.center().y() - after.center().y()) > (before.height() + after.height()) / 2 + 1
        ):
            self._snap_mark()
            return
        start = self._mark_y if self._mark_y is not None else before.center().y()
        self._mark_y = start
        if not retarget(
            self._slide,
            start,
            after.center().y(),
            duration=round(Animations.HOVER_MS * min(1.0, abs(after.center().y() - start) / after.height())),
            curve=Animations.EASE_HOVER,
            on_finished=self._snap_mark,
        ):
            self._snap_mark()

    def _move_mark(self, y):
        previous = self._mark_y
        self._mark_y = y
        viewport = self.viewport()
        if previous is not None and viewport is not None:
            # 只失效短线扫过的区域，避免整列触发行委托绘制。
            top = int(min(previous, y)) - 11
            viewport.update(0, top, 6, int(max(previous, y)) + 12 - top)

    def _snap_mark(self):
        if self._mark_y is not None:
            self._slide.stop()
            self._mark_y = None
            viewport = self.viewport()
            if viewport is not None:
                viewport.update(0, 0, 6, viewport.height())

    def hideEvent(self, a0):
        self._snap_mark()
        super().hideEvent(a0)

    def resizeEvent(self, e):
        self._snap_mark()
        super().resizeEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        current = self.currentIndex()
        selection = self.selectionModel()
        if not current.isValid() or selection is None or not selection.isSelected(current):
            return
        row = self.visualRect(current)
        if row.isEmpty():
            return
        y = self._mark_y if self._mark_y is not None else row.center().y()
        height = min(18, row.height() * 0.5)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
        painter.drawRoundedRect(QRectF(3, y - height / 2, 2.5, height), 1.25, 1.25)
        # 双行工作区有独立的行委托。回车提示跟随实际选中行，已有勾选时让位。
        role = self._return_hint_role
        if role is not None and int(current.flags() & Qt.ItemFlag.ItemIsEnabled) and not current.data(role):
            draw_return_hint(painter, row.right() - 27, row.center().y() - 7, qcolor_from_token(Colors.TEXT_ACCENT))
        painter.end()


class ChoiceList(ChoiceMarkMixin, QListWidget):
    """等高行只测量一次。高亮和键盘选择立即生效，动效不参与布局。"""

    def __init__(self, parent=None, *, checked_role=Qt.ItemDataRole.UserRole):
        super().__init__(parent)
        self.checked_role = checked_role
        self._choice_delegate = _ChoiceRow(self)
        self.setItemDelegate(self._choice_delegate)
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(self.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._invalidate_search()
        self._index_connected = False
        self._init_choice_mark()

    @property
    def return_hint(self) -> bool:
        return self._return_hint_role is not None

    @return_hint.setter
    def return_hint(self, visible: bool):
        """有回车确认操作且行尾预留了位置的菜单可开启提示。"""
        if visible == self.return_hint:
            return
        self._return_hint_role = self.checked_role if visible else None
        viewport = self.viewport()
        if viewport is not None and self.currentIndex().isValid():
            viewport.update(self.visualRect(self.currentIndex()))

    def _invalidate_search(self):
        self._search_rows = None
        self._last_filter = None
        self._matches: list[int] | None = None
        self._last_result: tuple[int, int] | None = None

    def set_names(self, names: list[str], icon: QIcon, checked: int = -1):
        """同图标的纯文字列表一次交给 Qt。搜索直接沿用输入数据，不逐行取回。"""
        self.clear()
        self._choice_delegate.shared_icon = icon
        self._choice_delegate.row_height = 0
        self.addItems(names)
        if 0 <= checked < len(names):
            item = self.item(checked)
            assert item is not None
            item.setData(self.checked_role, True)
        self._watch_rows()
        self._search_rows = [(name.casefold(), i == checked) for i, name in enumerate(names)]
        self._last_filter = ""
        self._matches = None
        default = checked if 0 <= checked < len(names) else (0 if names else -1)
        self._last_result = (len(names), default)

    def append_names(self, names: list[str], icon: QIcon, row_height: int):
        """在已有选项后批量添加同图标的普通行，保留前面行的选中状态与独立图标。"""
        if not names:
            return
        rows = self._search_rows
        previous = self._last_filter
        self._choice_delegate.shared_icon = icon
        self._choice_delegate.row_height = row_height
        self.addItems(names)
        if rows is not None and len(rows) + len(names) == self.count():
            # rowsInserted 已使旧索引失效。新行默认可见，有筛选词时必须核对原有行的隐藏态。
            rows.extend((name.casefold(), False) for name in names)
            self._search_rows = rows
            self._last_filter = "" if previous == "" else None

    def _watch_rows(self):
        if not self._index_connected:
            model = self.model()
            assert model is not None
            for signal in (
                model.dataChanged,
                model.rowsInserted,
                model.rowsRemoved,
                model.rowsMoved,
                model.layoutChanged,
                model.modelReset,
            ):
                signal.connect(self._invalidate_search)
            self._index_connected = True

    def filter_rows(self, query: str, *, keep_current=False) -> int:
        """同步筛选，回车总是选择最新匹配。动态成员、异步分支入列后重新取文本。"""
        self._watch_rows()
        if self._search_rows is None:
            self._search_rows = []
            for index in range(self.count()):
                item = self.item(index)
                assert item is not None
                self._search_rows.append((item.text().casefold(), bool(item.data(self.checked_role))))
        needle = query.strip().casefold()
        current = self.currentRow() if keep_current else -1
        previous = self._last_filter
        # 首次弹出时 set_names 已知总数和勾选行。只改大小写或两端空格也不用重新遍历。
        if previous != needle or self._last_result is None:
            self._last_result = self._apply_filter(self._search_rows, needle, previous)
            self._last_filter = needle
        count, default = self._last_result
        if current < 0 or self.isRowHidden(current):
            self.setCurrentRow(default)
        if count and not keep_current and previous != needle and self.isVisible():
            # 手动滚动后再输入，首选项可能没变。Qt 不会自动把相同索引滚回视口。
            self.scrollTo(self.currentIndex())
        self._snap_mark()
        return count

    def _apply_filter(self, rows, needle: str, previous: str | None) -> tuple[int, int]:
        first = checked = -1
        # 包含上次完整关键词时，已排除的行不可能重新命中。保留小结果集的原行号，
        # 退格、换词及异步增删仍用完整索引，避免在更新后的模型上沿用旧位置。
        subset = self._matches if previous and previous in needle else None
        candidates = ((i, rows[i]) for i in subset) if subset is not None else enumerate(rows)
        matches: list[int] | None = [] if needle else None
        count = 0
        for index, (text, preferred) in candidates:
            hidden = needle not in text
            if subset is not None:
                was_hidden = False
            else:
                was_hidden = self.isRowHidden(index) if previous is None else previous not in text
            if hidden != was_hidden:
                self.setRowHidden(index, hidden)
            if not hidden:
                count += 1
                if matches is not None:
                    if count <= 1024:
                        matches.append(index)
                    else:
                        matches = None
                if first < 0:
                    first = index
                if preferred:
                    checked = index
        self._matches = matches
        return count, checked if checked >= 0 else first
