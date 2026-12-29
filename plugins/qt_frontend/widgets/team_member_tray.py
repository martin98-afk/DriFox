"""输入框上沿的团队抽屉。只渲染当前团队的成员摘要，切换请求携带稳定的窗口 ID。"""

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from PyQt5.QtCore import QAbstractListModel, QModelIndex, QPoint, QRect, QSize, Qt, QVariantAnimation, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen, QPixmap, QWheelEvent
from PyQt5.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QListView,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
)

from ..utils.color_parse import parse_color
from ..utils.appearance import get_font_family_css, get_icon, get_unified_font
from ..utils.design_tokens import Animations, Colors, font_size_css, scale_font_size, scale_icon_size
from ..utils.motion import HorizontalWheelMotion, retarget
from .project_tray import TrayMenu
from .tab_panel import _stable_text_hue

_ROLES = {
    "leader": "统筹",
    "plan": "规划",
    "build": "开发",
    "review": "审查",
    "explore": "探索",
    "code-reviewer": "审查",
    "task-executor": "执行",
}
_STATES = {"idle": "空闲", "thinking": "思考中", "streaming": "执行中", "question": "待确认", "error": "出错"}
_WINDOW_ROLE = Qt.ItemDataRole.UserRole + 1
_ROLE = _WINDOW_ROLE + 1


@dataclass(frozen=True, slots=True)
class Member:
    window_id: str
    role: str
    name: str
    state: str
    detail: str = ""

    @property
    def status(self) -> str:
        return _STATES.get(self.state, "空闲")

    @property
    def label(self) -> str:
        return f"{self.name}  {_ROLES.get(self.role, '')}".rstrip()

    @property
    def hint(self) -> str:
        base = f"{self.label} · {self.status} · {self.window_id}"
        return f"{base}\n{self.detail}" if self.detail else base

    @property
    def role_label(self) -> str:
        return _ROLES.get(self.role, self.role)

    def icon(self, target, size: int = 17) -> QIcon:
        return _member_icon(self, target, size)

    def accent(self) -> QColor:
        return parse_color(
            {"error": Colors.ERROR, "question": Colors.WARNING, "streaming": Colors.INFO, "thinking": Colors.INFO}.get(
                self.state, Colors.TEXT_SECONDARY
            )
        )


def team_members(windows) -> tuple[Member, ...]:
    """允许重复身份。只在重名时附上固定编号，成员离开或列表重排不会把编号转给另一个人。"""
    counts = Counter(win._team_agent_name for win in windows)
    members = []
    for win in sorted(windows, key=lambda w: w._team_agent_name != "leader"):
        role = win._team_agent_name
        wid = win._window_id
        name = role if counts[role] == 1 else f"{role} · {wid.removeprefix('win_')}"
        members.append(Member(wid, role, name, getattr(win, "_ai_state", "idle")))
    return tuple(members)


def _avatar(painter, member: Member, rect: QRect):
    color = QColor.fromHsl(_stable_text_hue(member.role), 165, 118)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    radius = max(4, rect.width() // 4)
    painter.drawRoundedRect(rect, radius, radius)
    painter.setPen(Qt.GlobalColor.white)
    font = get_unified_font(bold=True)
    font.setPixelSize(max(11, rect.width() // 2))
    painter.setFont(font)
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, member.role[:1].upper())


def _member_icon(member: Member, target, size: int) -> QIcon:
    dpr = target.devicePixelRatioF()
    pix = QPixmap(round(size * dpr), round(size * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    try:
        _avatar(painter, member, QRect(0, 0, size, size))
    finally:
        painter.end()
    return QIcon(pix)


_MEMBER_ROLE = Qt.ItemDataRole.UserRole + 20
_MEMBER_ACTIVE = _MEMBER_ROLE + 1


class _MemberListModel(QAbstractListModel):
    """一个模型承载成员数据，成员数量不会增加 Qt 控件数量。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.members: tuple[Member, ...] = ()
        self.current = ""

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.members)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.members)):
            return None
        member = self.members[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return member.name
        if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return member.hint
        if role == _MEMBER_ROLE:
            return member
        if role == _MEMBER_ACTIVE:
            return member.window_id == self.current
        return None

    def set_members(self, members: tuple[Member, ...], current: str):
        old, old_current = self.members, self.current
        if members == old and current == old_current:
            return
        if len(old) != len(members) or any(a.window_id != b.window_id for a, b in zip(old, members)):
            self.beginResetModel()
            self.members, self.current = members, current
            self.endResetModel()
            return
        self.members, self.current = members, current
        # 同一名单里只重绘状态或选中标记有变的卡片，保留用户的滚动位置。
        for i, (before, after) in enumerate(zip(old, members)):
            if before != after or (before.window_id == old_current) != (after.window_id == current):
                index = self.index(i, 0)
                self.dataChanged.emit(index, index)


def _card_font(title: bool):
    font = get_unified_font(bold=title)
    font.setPixelSize(scale_font_size(13 if title else 11))
    return font


def _card_size() -> QSize:
    title = QFontMetrics(_card_font(True))
    status = QFontMetrics(_card_font(False))
    avatar = scale_icon_size(28)
    width = max(136, avatar + 34 + title.horizontalAdvance("review · 08"))
    height = max(52, avatar + 14, title.height() + status.height() + 16)
    return QSize(width, height)


class _MemberDelegate(QStyledItemDelegate):
    """自绘成员卡片，所有成员共用一个视图和一个 delegate。"""

    indicator = 1.0

    def sizeHint(self, option, index):
        view = self.parent()
        return view.gridSize() if isinstance(view, QListView) else super().sizeHint(option, index)

    def paint(self, painter, option, index):
        member = index.data(_MEMBER_ROLE)
        if member is None:
            return
        active = bool(index.data(_MEMBER_ACTIVE))
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        _paint_member_card(
            painter,
            option.rect,
            member,
            active,
            bool(option.state & QStyle.StateFlag.State_MouseOver),
            focused,
            self.indicator,
        )


def _paint_member_card(painter, bounds: QRect, member: Member, active: bool, hovered: bool, focused: bool, indicator: float):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    rect = bounds.adjusted(2, 1, -2, -1)
    if active or hovered or focused:
        painter.setBrush(parse_color(Colors.CARD_BG_SOLID if active else Colors.HOVER_BG))
        painter.setPen(QPen(parse_color(Colors.INPUT_FOCUS_BORDER), 1) if active or focused else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 9, 9)

    size = scale_icon_size(28)
    center = rect.center()
    if active:
        # 和历史搜索一致的短竖线，从中心展开，不挪动头像、文字或滚动位置。
        height = round(rect.height() * 0.52 * indicator)
        painter.setBrush(parse_color(Colors.TEXT_ACCENT))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRect(rect.x() + 3, center.y() - height // 2, 3, height), 1.5, 1.5)
    if rect.width() < size + 60:
        _avatar(painter, member, QRect(center.x() - size // 2, center.y() - size // 2, size, size))
        painter.restore()
        return
    _avatar(painter, member, QRect(rect.x() + 9, center.y() - size // 2, size, size))
    x = rect.x() + size + 17
    width = max(0, rect.right() - x - 7)
    title_font, status_font = _card_font(True), _card_font(False)
    title_metrics, status_metrics = QFontMetrics(title_font), QFontMetrics(status_font)
    top = rect.y() + (rect.height() - title_metrics.height() - status_metrics.height() - 2) // 2
    align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    painter.setFont(title_font)
    painter.setPen(parse_color(Colors.TEXT_PRIMARY))
    name = member.name
    if title_metrics.horizontalAdvance(name) > width and name.startswith(member.role + " · "):
        name = name.replace(" · ", "·", 1)
    painter.drawText(
        QRect(x, top, width, title_metrics.height()),
        align,
        title_metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, width),
    )
    painter.setFont(status_font)
    color = member.accent()
    status_rect = QRect(x + 11, top + title_metrics.height() + 2, max(0, width - 11), status_metrics.height())
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QPoint(x + 3, status_rect.center().y() + 1), 3, 3)
    painter.setPen(color)
    role = _ROLES.get(member.role)
    status = f"{member.status} · {role}" if role else member.status
    if status_metrics.horizontalAdvance(status) > status_rect.width():
        status = member.status
    painter.drawText(status_rect, align, status)
    painter.restore()


class _LeaderButton(QAbstractButton):
    """固定在滚动列表左侧的队长卡片。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.member: Member | None = None
        self.active = False
        self.indicator = 1.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def set_member(self, member: Member, active: bool):
        if (member, active) == (self.member, self.active):
            return
        self.member = member
        self.active = active
        self.setAccessibleName(("当前成员，" if active else "切换到") + member.hint)
        self.setToolTip(member.hint)
        self.update()

    def paintEvent(self, e):
        if self.member is not None:
            painter = QPainter(self)
            try:
                _paint_member_card(
                    painter, self.rect(), self.member, self.active, self.underMouse(), self.hasFocus(), self.indicator
                )
            finally:
                painter.end()


class _MemberListView(QListView):
    """横向滚动成员视图，支持滚轮和触控板横向手势。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(False)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Fixed)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setHorizontalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("团队成员，可横向滚动")
        self._glide = HorizontalWheelMotion(self)

    def refresh_style(self):
        # 抽屉会跨会话重新挂载，列表和滚动条必须自带样式。
        self.setStyleSheet("QListView#teamMemberList { background: transparent; border: none; outline: none; }")
        viewport = self.viewport()
        if viewport is not None:
            viewport.setAutoFillBackground(False)
            viewport.setStyleSheet("background: transparent; border: none;")
            viewport.update()
        bar = self.horizontalScrollBar()
        if bar is not None:
            color = parse_color(Colors.TEXT_PRIMARY)
            rgb = f"{color.red()}, {color.green()}, {color.blue()}"
            bar.setStyleSheet(f"""
                QScrollBar:horizontal {{ background: transparent; border: none; height: 5px; margin: 0 4px; }}
                QScrollBar::handle:horizontal {{
                    background: rgba({rgb}, 55); border-radius: 2px; min-width: 28px; }}
                QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed {{
                    background: rgba({rgb}, 114); }}
                QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                    background: transparent; border: none; width: 0; }}
                QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
            """)
            bar.setCursor(Qt.CursorShape.ArrowCursor)

    def reveal_member(self, row: int):
        # Qt 的 EnsureVisible 在横向列表末端可能差一个像素。按整列定位，避免选中边框被裁掉。
        viewport, bar = self.viewport(), self.horizontalScrollBar()
        if viewport is None or bar is None:
            return
        self._glide.stop()
        self.executeDelayedItemsLayout()
        width = self.gridSize().width()
        left = row * width
        if left < bar.value():
            bar.setValue(left)
        elif left + width > bar.value() + viewport.width():
            bar.setValue(max(0, row + 1 - max(1, viewport.width() // width)) * width)

    def wheelEvent(self, e: QWheelEvent | None):
        if e is None:
            return
        if not self._glide.handle_wheel(e, self.gridSize().width()):
            e.ignore()

    def hideEvent(self, a0):
        self._glide.stop()
        super().hideEvent(a0)


class _MemberMenu(TrayMenu):
    def __init__(self, tray):
        super().__init__(tray, noun="团队成员", width=326)

    def _populate(self, panel, layout):
        size = scale_icon_size(23)
        self.projects.setIconSize(QSize(size, size))
        self.projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.projects.customContextMenuRequested.connect(self._context)
        self._sync_rows()

    def _sync_rows(self, current_id: str | None = None) -> int:
        size = self.projects.iconSize().width()
        selected = -1
        for idx, member in enumerate(self.tray.members):
            if member.window_id == current_id:
                selected = idx
            row = self.projects.item(idx)
            if row is None:
                row = QListWidgetItem(self.projects)
            if row.data(_WINDOW_ROLE) != member.window_id or row.data(_ROLE) != member.role:
                row.setIcon(_member_icon(member, self, size))
                row.setData(_WINDOW_ROLE, member.window_id)
                row.setData(_ROLE, member.role)
            row.setText(f"{member.label}    ·    {member.status}")
            row.setToolTip(member.hint)
            row.setData(Qt.ItemDataRole.UserRole, member.window_id == self.tray.current)
        while self.projects.count() > len(self.tray.members):
            self.projects.takeItem(self.projects.count() - 1)
        return selected

    def refresh_members(self):
        # 先按窗口 ID 跟随正在浏览的成员，避免每次状态更新都滚回已勾选行。
        current = self.projects.currentItem()
        window_id = current.data(_WINDOW_ROLE) if current is not None else None
        selected = self._sync_rows(window_id)
        moved = selected >= 0 and selected != self.projects.currentRow()
        if moved:
            self.projects.setCurrentRow(selected)
        self._filter(self.search.text(), keep_current=selected >= 0)
        if moved and self.projects.currentRow() == selected:
            # 新位置可能刚从隐藏变为可见，筛选前 Qt 无法将它滚入视口。
            self.projects.scrollTo(self.projects.currentIndex())

    def _context(self, pos):
        row = self.projects.itemAt(pos)
        viewport = self.projects.viewport()
        if row is not None and viewport is not None:
            point = viewport.mapToGlobal(pos)
            window_id = row.data(_WINDOW_ROLE)
            self.close()
            self.tray.menuRequested.emit(window_id, point)

    def _select(self, item):
        self.tray.selected.emit(item.data(_WINDOW_ROLE))


class TeamMemberTray(QFrame):
    """队长固定在左侧，其他成员由一个可横向滚动的列表呈现。"""

    if TYPE_CHECKING:
        selected: pyqtBoundSignal
        menuRequested: pyqtBoundSignal
        toggleRequested: pyqtBoundSignal
    else:
        selected = pyqtSignal(str)
        menuRequested = pyqtSignal(str, QPoint)
        toggleRequested = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.hide()
        self.setObjectName("teamMemberTray")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.members: tuple[Member, ...] = ()
        self.current = self.team_id = ""
        self.collapsed = False
        self._leader_id = ""
        self.pinned_window_id = ""
        self._icon_key = None
        self._alert_id = ""
        self.queue_open = False
        self._last_context = None
        self._width = 0
        self._available = 0
        head = QHBoxLayout(self)
        head.setContentsMargins(0, 4, 0, 4)
        head.setSpacing(3)
        self.alert = QPushButton(self)
        self.alert.setObjectName("teamAlert")
        self.alert.clicked.connect(lambda: self.selected.emit(self._alert_id))
        self.fold = QPushButton(self)
        self.fold.clicked.connect(lambda: self.toggleRequested.emit(self.team_id))
        self.fold.setCheckable(True)
        self.fold.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.fold.customContextMenuRequested.connect(lambda _pt: self._open_menu())
        self.alert.setCursor(Qt.CursorShape.PointingHandCursor)
        self.handle = QPushButton(self)
        self.handle.clicked.connect(self._open_menu)
        self.handle.setIconSize(QSize(17, 17))
        self.handle.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.handle.customContextMenuRequested.connect(
            lambda pt: self.menuRequested.emit(self.current, self.handle.mapToGlobal(pt))
        )
        for btn in (self.handle, self.fold):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            head.addWidget(btn)
        self.strip = QFrame(self)
        self.strip.setObjectName("teamMemberStrip")
        self.strip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        strip_layout = QHBoxLayout(self.strip)
        strip_layout.setContentsMargins(6, 0, 6, 3)
        strip_layout.setSpacing(5)
        self.leader = _LeaderButton(self.strip)
        self.leader.clicked.connect(self._select_leader)
        self.leader.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.leader.customContextMenuRequested.connect(
            lambda pt: self.menuRequested.emit(self._leader_id, self.leader.mapToGlobal(pt))
        )
        strip_layout.addWidget(
            self.leader, 0, cast(Qt.Alignment, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        )
        self.model = _MemberListModel(self)
        self.member_view = _MemberListView(self.strip)
        self.member_view.setObjectName("teamMemberList")
        self.member_view.setModel(self.model)
        self._delegate = _MemberDelegate(self.member_view)
        self.member_view.setItemDelegate(self._delegate)
        self._indicator = QVariantAnimation(self)
        self._indicator.valueChanged.connect(self._set_indicator)
        self._active_row = -1
        self.member_view.clicked.connect(self._select_member)
        self.member_view.activated.connect(self._select_member)
        self.member_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.member_view.customContextMenuRequested.connect(self._show_member_context)
        strip_layout.addWidget(self.member_view, 1)
        self.refresh_style()

    def bind(self, team_id: str, members: tuple[Member, ...], current: str, collapsed: bool):
        if (team_id, members, current, collapsed) == (self.team_id, self.members, self.current, self.collapsed):
            return
        current_changed = current != self.current or self.collapsed != collapsed or team_id != self.team_id
        animate = team_id == self.team_id and current != self.current and self.strip.isVisible()
        if team_id != self.team_id:
            bar = self.member_view.horizontalScrollBar()
            if bar is not None:
                bar.setValue(0)
        self.team_id, self.members, self.current, self.collapsed = team_id, members, current, collapsed
        self._refresh(scroll_current=current_changed)
        if current_changed:
            self._indicator.stop()
            self._set_indicator(1.0)
            if animate and self.strip.isVisible() and retarget(
                self._indicator, 0.35, 1.0, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=0.01
            ):
                self._set_indicator(0.35)
        for menu in self.findChildren(_MemberMenu):
            if menu.isVisible():
                menu.refresh_members()

    def _set_indicator(self, value: float):
        self.leader.indicator = self._delegate.indicator = value
        if self.leader.active:
            self.leader.update()
        elif self._active_row >= 0:
            self.member_view.update(self.model.index(self._active_row, 0))

    def set_context(self, width: int, available: int, queue_open: bool):
        # 输入区与插件重复同步可见性时，避免再次遍历成员和计算文字宽度。
        context = (width, available, queue_open, self.pinned_window_id, self.devicePixelRatioF())
        if self._last_context == context:
            return
        self._last_context = context
        scroll_current = width != self._width or queue_open != self.queue_open
        self._width = width
        self._available, self.queue_open = available, queue_open
        self._refresh(scroll_current=scroll_current)

    def _refresh(self, *, scroll_current: bool = False):
        if not self.members:
            return
        leader = next((m for m in self.members if m.window_id == self.pinned_window_id), None)
        if leader is None:
            leader = next((m for m in self.members if m.role == "leader"), None)
        current = next((m for m in self.members if m.window_id == self.current), self.members[0])
        self._leader_id = leader.window_id if leader else ""
        members = tuple(m for m in self.members if m is not leader)
        count = len(self.members)
        full = not self.collapsed and not self.queue_open
        narrow = self._available < 280
        self.leader.setVisible(leader is not None)
        if leader:
            self.leader.set_member(leader, current == leader)
        label = self.handle.fontMetrics().elidedText(
            current.name, Qt.TextElideMode.ElideMiddle, max(48, min(138, self._available - 175))
        )
        self.handle.setText((label.replace("&", "&&") + "  ⌃") if self._available >= 214 else "")
        icon_key = (current.role, self.devicePixelRatioF())
        if self._icon_key != icon_key:
            self.handle.setIcon(_member_icon(current, self, 17))
            self._icon_key = icon_key
        self.handle.setAccessibleName(f"搜索团队成员，当前为 {current.name}，共 {count} 人")
        self.handle.setToolTip(f"当前为 {current.name}，搜索全部 {count} 位成员")
        self.fold.setText(str(count) if narrow else f"成员 {count}")
        self.fold.setChecked(full)
        self.fold.setToolTip(("收起成员列表" if full else "展开成员列表") + "；右键搜索成员")
        self.fold.setAccessibleName(f"{self.fold.toolTip()}，共 {count} 位成员")
        self.model.set_members(members, current.window_id)
        self._layout_cards(len(members), leader is not None)
        self.member_view.setVisible(bool(members))
        self.member_view.setAccessibleName(f"团队成员横向列表，共 {len(members)} 位成员")
        self.strip.setVisible(full)
        self._active_row = -1 if current == leader else members.index(current)
        if not full:
            self._indicator.stop()
            self.leader.indicator = self._delegate.indicator = 1.0
        elif scroll_current and self._active_row >= 0:
            self.member_view.reveal_member(self._active_row)
        alerts = [m for m in self.members if m.window_id != current.window_id and m.state in ("question", "error")]
        self.alert.setVisible(bool(alerts))
        if alerts:
            first = alerts[0]
            self._alert_id = first.window_id
            title = first.name + " " + first.status if len(alerts) == 1 else f"{len(alerts)} 人需要处理"
            if self._available < 165:
                title = f"! {len(alerts)}"
            elif self._available < 345:
                title = first.status if len(alerts) == 1 else f"{len(alerts)} 人"
            elif len(alerts) == 1:
                name = self.alert.fontMetrics().elidedText(first.name, Qt.TextElideMode.ElideMiddle, 95)
                title = f"{name} {first.status}"
            self.alert.setToolTip("\n".join(m.hint for m in alerts))
            self.alert.setAccessibleName(f"{first.name} {first.status}")
            self.alert.setText(title.replace("&", "&&"))

    def _layout_cards(self, count: int, pinned: bool):
        # 整张卡片对齐视口，只有横向滑动途中才会露出半张卡片。
        size = self._card_size
        room = max(1, self._width - 12 - (5 if pinned and count else 0))
        slots = count + (1 if pinned else 0)
        min_width = scale_icon_size(28) + 18
        if pinned:
            if count:
                # leader 与成员卡统一宽度：放得下全部时统一到 min(标准卡宽, 均分宽)；
                # 窄到最小可读宽仍放不下（成员很多）时保持标准卡宽横向滚动，
                # 并让 leader 与单列成员卡平分可用宽（否则视口窄到放不下一张卡）。
                target = size.width()
                if room < slots * target:
                    narrowed = room // slots
                    target = narrowed if narrowed >= min_width else max(min_width, min(size.width(), room // 2))
                self.leader.setFixedSize(target, size.height())
                room = max(1, room - target)
                columns = max(1, min(count, room // target))
                cell_width = target
            else:
                leader_width = min(size.width(), self._leader_width + 12)
                self.leader.setFixedSize(leader_width, size.height())
                room = max(1, room - leader_width)
                columns = 1
                cell_width = min(size.width() + 16, room)
        else:
            columns = max(1, min(count, room // size.width()))
            cell_width = room // columns
            if count <= columns:
                cell_width = min(size.width() + 16, cell_width)
        cell = QSize(cell_width, size.height())
        view = self.member_view
        if view.gridSize() != cell:
            view.setGridSize(cell)
        view.setFixedHeight(size.height() + (5 if count > columns else 0))

    def _select_leader(self):
        if self._leader_id:
            self.selected.emit(self._leader_id)

    def _select_member(self, index):
        member = index.data(_MEMBER_ROLE)
        if member is not None:
            self.selected.emit(member.window_id)

    def _show_member_context(self, pos):
        index = self.member_view.indexAt(pos)
        member = index.data(_MEMBER_ROLE) if index.isValid() else None
        viewport = self.member_view.viewport()
        if member is not None and viewport is not None:
            self.menuRequested.emit(member.window_id, viewport.mapToGlobal(pos))

    def _open_menu(self):
        if self.members and not any(menu.isVisible() for menu in self.findChildren(_MemberMenu)):
            _MemberMenu(self).open_above()

    def hideEvent(self, a0):
        self._last_context = None
        self._indicator.stop()
        self.leader.indicator = self._delegate.indicator = 1.0
        for menu in self.findChildren(_MemberMenu):
            menu.close()
        super().hideEvent(a0)

    def refresh_style(self):
        self.setStyleSheet(f"""
            QFrame#teamMemberTray {{ border: none; background: transparent; }}
            QPushButton {{ {get_font_family_css()} {font_size_css(12)}
                color:{Colors.TEXT_SECONDARY}; border:none; background:transparent;
                padding:4px 7px; border-radius:7px; }}
            QPushButton:checked {{ background:{Colors.CARD_BG_SOLID}; color:{Colors.TEXT_PRIMARY}; }}
            QPushButton:hover, QPushButton:focus {{ background:{Colors.HOVER_BG_STRONG}; }}
        """)
        self.strip.setStyleSheet("QFrame#teamMemberStrip { border: none; background: transparent; }")
        self._card_size = _card_size()
        self._leader_width = scale_icon_size(28) + 34 + QFontMetrics(_card_font(True)).horizontalAdvance("leader")
        self.fold.setIcon(get_icon("团队"))
        self.fold.setIconSize(QSize(15, 15))
        self.member_view.refresh_style()
        self.leader.update()
        self._refresh(scroll_current=True)
