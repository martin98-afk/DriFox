"""输入框上沿的团队抽屉。只渲染当前团队的成员摘要，切换请求携带稳定的窗口 ID。"""

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt5.QtCore import QAbstractListModel, QModelIndex, QPoint, QRect, QSize, Qt, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QWheelEvent
from PyQt5.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QListView,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QStyle,
)

from app.utils.color_parse import parse_color
from app.utils.design_tokens import Colors, font_size_css, scale_font_size, scale_icon_size
from app.utils.utils import get_font_family_css, get_icon, get_unified_font
from app.widgets.project_tray import TrayMenu
from app.widgets.tab_panel import _stable_text_hue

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

    @property
    def status(self) -> str:
        return _STATES.get(self.state, "空闲")

    @property
    def label(self) -> str:
        return f"{self.name}  {_ROLES.get(self.role, '')}".rstrip()

    @property
    def hint(self) -> str:
        return f"{self.label} · {self.status} · {self.window_id}"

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
        old_ids = tuple(member.window_id for member in self.members)
        new_ids = tuple(member.window_id for member in members)
        old_current = self.current
        self.current = current
        if old_ids != new_ids:
            self.beginResetModel()
            self.members = members
            self.endResetModel()
            return
        if self.members != members or old_current != current:
            self.members = members
            if self.members:
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(len(self.members) - 1, 0),
                    [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, _MEMBER_ROLE, _MEMBER_ACTIVE],
                )


class _MemberDelegate(QStyledItemDelegate):
    """自绘成员卡片，所有成员共用一个视图和一个 delegate。"""

    def sizeHint(self, _option, _index):
        return QSize(scale_icon_size(164), scale_icon_size(66))

    def paint(self, painter, option, index):
        member = index.data(_MEMBER_ROLE)
        if member is None:
            return
        active = bool(index.data(_MEMBER_ACTIVE))
        selected = bool(option.state & (QStyle.State_HasFocus | QStyle.State_Selected))
        _paint_member_card(
            painter,
            option.rect,
            member,
            active,
            bool(option.state & QStyle.State_MouseOver),
            selected,
        )


def _paint_member_card(painter, bounds: QRect, member: Member, active: bool, hovered: bool, focused: bool):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    rect = bounds.adjusted(1, 1, -1, -1)
    if active or hovered or focused:
        painter.setBrush(parse_color(Colors.CARD_BG_SOLID if active else Colors.HOVER_BG))
        painter.setPen(
            QPen(parse_color(Colors.INPUT_FOCUS_BORDER), 1) if active or focused else Qt.PenStyle.NoPen
        )
        painter.drawRoundedRect(rect, 9, 9)

    size = scale_icon_size(30)
    _avatar(painter, member, QRect(rect.x() + 9, rect.center().y() - size // 2, size, size))
    text_x = rect.x() + 48
    text_width = max(0, rect.right() - text_x - 8)
    title_font = get_unified_font(bold=True)
    title_font.setPixelSize(scale_font_size(13))
    painter.setFont(title_font)
    painter.setPen(parse_color(Colors.TEXT_PRIMARY))
    title_rect = QRect(text_x, rect.y() + 11, text_width, scale_font_size(19))
    painter.drawText(
        title_rect,
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        painter.fontMetrics().elidedText(member.name, Qt.TextElideMode.ElideMiddle, title_rect.width()),
    )

    status_font = get_unified_font()
    status_font.setPixelSize(scale_font_size(11))
    painter.setFont(status_font)
    color = member.accent()
    status_y = rect.y() + 39
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QPoint(text_x + 4, status_y + scale_font_size(6)), 3, 3)
    painter.setPen(color)
    status = f"{member.status} · {_ROLES.get(member.role, member.role)}"
    status_rect = QRect(text_x + 12, status_y, text_width - 12, scale_font_size(16))
    painter.drawText(
        status_rect,
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        painter.fontMetrics().elidedText(status, Qt.TextElideMode.ElideRight, status_rect.width()),
    )
    painter.restore()


class _LeaderButton(QAbstractButton):
    """固定在滚动列表左侧的队长卡片。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.member: Member | None = None
        self.active = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedSize(scale_icon_size(164), scale_icon_size(66))

    def set_member(self, member: Member, active: bool):
        self.member = member
        self.active = active
        self.setChecked(active)
        self.setAccessibleName(("当前成员，" if active else "切换到") + member.hint)
        self.setToolTip(member.hint)
        self.update()

    def paintEvent(self, _event):
        if self.member is not None:
            _paint_member_card(self, self.rect(), self.member, self.active, self.underMouse(), self.hasFocus())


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
        self.setSpacing(4)
        self.setHorizontalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSelectionMode(QListView.SelectionMode.SingleSelection)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(scale_icon_size(82))

    def wheelEvent(self, event: QWheelEvent):
        delta = event.pixelDelta().x() or event.pixelDelta().y()
        if not delta:
            angle = event.angleDelta()
            delta = angle.x() or angle.y()
        if delta:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - delta)
            event.accept()
            return
        super().wheelEvent(event)


class _MemberMenu(TrayMenu):
    def __init__(self, tray):
        super().__init__(tray, noun="团队成员", width=326)

    def _populate(self, panel, layout):
        size = scale_icon_size(23)
        self.projects.setIconSize(QSize(size, size))
        self.projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.projects.customContextMenuRequested.connect(self._context)
        self._sync_rows()

    def _sync_rows(self):
        size = self.projects.iconSize().width()
        for idx, member in enumerate(self.tray.members):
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

    def refresh_members(self):
        # 流式状态变化时保留搜索文本和用户正在用方向键选择的行。
        current = self.projects.currentItem()
        window_id = current.data(_WINDOW_ROLE) if current is not None else None
        self._sync_rows()
        self._filter(self.search.text())
        for i in range(self.projects.count()):
            row = self.projects.item(i)
            if row is not None and row.data(_WINDOW_ROLE) == window_id and not row.isHidden():
                self.projects.setCurrentItem(row)
                break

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
        self._alert_id = ""
        self.queue_open = False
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
        for btn in (self.fold, self.alert):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            head.addWidget(btn)
        self.strip = QFrame(self)
        self.strip.setObjectName("teamMemberStrip")
        self.strip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        strip_layout = QHBoxLayout(self.strip)
        strip_layout.setContentsMargins(0, 0, 0, 4)
        strip_layout.setSpacing(4)
        self.handle = _LeaderButton(self.strip)
        self.handle.clicked.connect(self._select_leader)
        self.handle.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.handle.customContextMenuRequested.connect(
            lambda pt: self.menuRequested.emit(self._leader_id, self.handle.mapToGlobal(pt))
        )
        strip_layout.addWidget(self.handle)
        self.model = _MemberListModel(self)
        self.member_view = _MemberListView(self.strip)
        self.member_view.setObjectName("teamMemberList")
        self.member_view.setModel(self.model)
        self.member_view.setItemDelegate(_MemberDelegate(self.member_view))
        self.member_view.clicked.connect(self._select_member)
        self.member_view.activated.connect(self._select_member)
        self.member_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.member_view.customContextMenuRequested.connect(self._show_member_context)
        strip_layout.addWidget(self.member_view, 1)
        self.refresh_style()

    def bind(self, team_id: str, members: tuple[Member, ...], current: str, collapsed: bool):
        if (team_id, members, current, collapsed) == (self.team_id, self.members, self.current, self.collapsed):
            return
        current_changed = current != self.current
        self.team_id, self.members, self.current, self.collapsed = team_id, members, current, collapsed
        self._refresh(scroll_current=current_changed)
        for menu in self.findChildren(_MemberMenu):
            if menu.isVisible():
                menu.refresh_members()

    def set_context(self, width: int, available: int, queue_open: bool):
        scroll_current = width != self._width or queue_open != self.queue_open
        self._width = width
        self._available, self.queue_open = available, queue_open
        leader_width = max(scale_icon_size(116), min(scale_icon_size(164), int(width * 0.36)))
        self.handle.setFixedWidth(leader_width)
        self._refresh(scroll_current=scroll_current)

    def _refresh(self, *, scroll_current: bool = False):
        if not self.members:
            return
        leader = next((m for m in self.members if m.role == "leader"), self.members[0])
        current = next((m for m in self.members if m.window_id == self.current), leader)
        members = tuple(m for m in self.members if m.window_id != leader.window_id)
        self._leader_id = leader.window_id
        count = len(self.members)
        full = not self.collapsed and not self.queue_open
        narrow = self._available < 280
        self.handle.set_member(leader, current.window_id == leader.window_id)
        self.fold.setText(str(count) if narrow else f"成员 {count}")
        self.fold.setChecked(full)
        self.fold.setToolTip(("收起成员列表" if full else "展开成员列表") + "；右键搜索成员")
        self.fold.setAccessibleName(f"{self.fold.toolTip()}，共 {count} 位成员")
        self.fold.setIcon(get_icon("团队"))
        self.fold.setIconSize(QSize(15, 15))
        self.model.set_members(members, current.window_id)
        self.member_view.setVisible(bool(members))
        self.member_view.setAccessibleName(f"团队成员横向列表，共 {len(members)} 位成员")
        self.strip.setVisible(full)
        if scroll_current and current.window_id != leader.window_id:
            for index, member in enumerate(members):
                if member.window_id == current.window_id:
                    self.member_view.scrollTo(self.model.index(index, 0), QListView.ScrollHint.EnsureVisible)
                    break
        alerts = [
            m
            for m in self.members
            if m.window_id != current.window_id and m.state in ("question", "error")
        ]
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
    def _select_leader(self):
        if self._leader_id:
            self.handle.setChecked(True)
            self.selected.emit(self._leader_id)

    def _select_member(self, index):
        member = index.data(_MEMBER_ROLE)
        if member is not None:
            self.selected.emit(member.window_id)

    def _show_member_context(self, pos):
        index = self.member_view.indexAt(pos)
        member = index.data(_MEMBER_ROLE) if index.isValid() else None
        if member is not None:
            self.menuRequested.emit(member.window_id, self.member_view.viewport().mapToGlobal(pos))

    def _open_menu(self):
        if self.members and not any(menu.isVisible() for menu in self.findChildren(_MemberMenu)):
            _MemberMenu(self).open_above()

    def hideEvent(self, a0):
        for menu in self.findChildren(_MemberMenu):
            menu.close()
        super().hideEvent(a0)

    def refresh_style(self):
        self.setStyleSheet(f"""
            QFrame#teamMemberTray {{ border: none; background: transparent; }}
            QFrame#teamMemberStrip {{ border: none; background: transparent; }}
            QPushButton {{ {get_font_family_css()} {font_size_css(12)}
                color:{Colors.TEXT_SECONDARY}; border:none; background:transparent;
                padding:4px 7px; border-radius:7px; }}
            QPushButton:checked {{ background:{Colors.CARD_BG_SOLID}; color:{Colors.TEXT_PRIMARY}; }}
            QPushButton:hover, QPushButton:focus {{ background:{Colors.HOVER_BG_STRONG}; }}
            QListView#teamMemberList {{ border:none; background:transparent; outline:none; }}
            QListView#teamMemberList QScrollBar:horizontal {{ height:6px; margin:0 8px; }}
            QListView#teamMemberList QScrollBar::handle:horizontal {{
                background:{Colors.BORDER}; min-width:24px; border-radius:3px; }}
            QListView#teamMemberList QScrollBar::add-line:horizontal,
            QListView#teamMemberList QScrollBar::sub-line:horizontal {{ width:0; }}
        """)
        self.member_view.viewport().update()
        self._refresh()
