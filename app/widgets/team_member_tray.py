"""输入框上沿的团队抽屉。只渲染当前团队的成员摘要，切换请求携带稳定的窗口 ID。"""

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt5.QtCore import QPoint, QRect, QSize, Qt, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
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


class _MemberButton(QAbstractButton):
    """一个按钮自绘头像、角色和状态；窄栏先让出职责和勾号的空间。"""

    def __init__(self, parent, member: Member):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.member = member
        self.active = False
        self._update_label()

    def set_member(self, member: Member, selected: bool):
        if (member, selected) == (self.member, self.active):
            return
        self.member, self.active = member, selected
        self._update_label()
        self.update()

    def _update_label(self):
        self.setAccessibleName(("当前成员，" if self.active else "") + self.member.hint)
        self.setToolTip(self.member.hint)

    def sizeHint(self):
        return QSize(150, scale_font_size(14) + scale_font_size(12) + 30)

    def paintEvent(self, e):
        m = self.member
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(1, 1, -1, -1)
        if self.active or self.underMouse() or self.hasFocus():
            p.setBrush(parse_color(Colors.CARD_BG_SOLID if self.active else Colors.HOVER_BG))
            p.setPen(
                QPen(parse_color(Colors.INPUT_FOCUS_BORDER), 1) if self.active or self.hasFocus() else Qt.PenStyle.NoPen
            )
            p.drawRoundedRect(r, 9, 9)
        size = scale_icon_size(30)
        y = r.center().y()
        _avatar(p, m, QRect(10, y - size // 2 + 1, size, size))
        x = 18 + size
        mark = self.active and self.width() > scale_icon_size(148)
        right = self.width() - (26 if mark else 8)
        if mark:
            get_icon("check").paint(p, QRect(right + 2, 10, 14, 14))
        p.setPen(parse_color(Colors.TEXT_PRIMARY))
        font = get_unified_font(bold=True)
        font.setPixelSize(scale_font_size(14))
        p.setFont(font)
        fm = p.fontMetrics()
        rect = QRect(x, y - fm.height(), max(0, right - x), fm.height())
        p.drawText(
            rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            fm.elidedText(m.name, Qt.TextElideMode.ElideMiddle, rect.width()),
        )
        role = _ROLES.get(m.role, "")
        rect.setLeft(x + fm.horizontalAdvance(m.name) + 6)
        font.setBold(False)
        font.setPixelSize(scale_font_size(12))
        p.setFont(font)
        p.setPen(parse_color(Colors.TEXT_SECONDARY))
        if p.fontMetrics().horizontalAdvance(role) <= rect.width():
            p.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, role)
        h = p.fontMetrics().height()
        p.setBrush(m.accent())
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPoint(x + 4, y + 3 + h // 2), 3, 3)
        p.setPen(m.accent())
        p.drawText(
            QRect(x + 13, y + 3, max(0, self.width() - x - 16), h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            m.status,
        )
        p.end()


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
    """一个管理器复用一套控件，超出一行时用可搜索的全员菜单。"""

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
        self.buttons: list[_MemberButton] = []
        self._alert_id = ""
        self.queue_open = False
        self._width = self._available = 0
        head = QHBoxLayout(self)
        head.setContentsMargins(0, 4, 0, 4)
        head.setSpacing(3)
        self.handle = QPushButton(self)
        self.handle.clicked.connect(self._open_menu)
        self.handle.setToolTip("搜索并切换团队成员")
        self.handle.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.handle.customContextMenuRequested.connect(
            lambda pt: self.menuRequested.emit(self.current, self.handle.mapToGlobal(pt))
        )
        self.alert = QPushButton(self)
        self.alert.setObjectName("teamAlert")
        self.alert.clicked.connect(lambda: self.selected.emit(self._alert_id))
        self.fold = QPushButton(self)
        self.fold.clicked.connect(lambda: self.toggleRequested.emit(self.team_id))
        self.fold.setCheckable(True)
        self.alert.setCursor(Qt.CursorShape.PointingHandCursor)
        for btn in (self.handle, self.fold):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            head.addWidget(btn)
        self.strip = QFrame(self)
        self.row = QHBoxLayout(self.strip)
        self.row.setContentsMargins(8, 0, 8, 5)
        self.row.setSpacing(4)
        self.refresh_style()

    def bind(self, team_id: str, members: tuple[Member, ...], current: str, collapsed: bool):
        if (team_id, members, current, collapsed) == (self.team_id, self.members, self.current, self.collapsed):
            return
        self.team_id, self.members, self.current, self.collapsed = team_id, members, current, collapsed
        self._refresh()
        for menu in self.findChildren(_MemberMenu):
            if menu.isVisible():
                menu.refresh_members()

    def set_context(self, width: int, available: int, queue_open: bool):
        self._width, self._available, self.queue_open = width, available, queue_open
        self._refresh()

    def _refresh(self):
        if not self.members:
            return
        current = next(m for m in self.members if m.window_id == self.current)
        count = len(self.members)
        visible = max(1, min(count, (self._width - 12) // (scale_icon_size(123) + 4)))
        active = self.members.index(current)
        start = min(max(0, active - visible + 1), count - visible)
        shown = self.members[start : start + visible]
        full = not self.collapsed and not self.queue_open
        self.strip.setVisible(full)
        narrow = self._available < 280
        self.handle.setIconSize(QSize(18, 18))
        label = self.handle.fontMetrics().elidedText(
            current.name, Qt.TextElideMode.ElideMiddle, max(48, min(138, self._available - 255))
        )
        self.handle.setText((label.replace("&", "&&") + "  ⌃") if self._available >= 214 else "")
        self.handle.setIcon(_member_icon(current, self, 18))
        self.handle.setAccessibleName(f"切换团队成员，当前为 {current.name}，共 {count} 人")
        self.handle.setToolTip(f"当前为 {current.name}，查看全部 {count} 位成员")
        self.fold.setText(str(count) if narrow else f"成员 {count}")
        self.fold.setChecked(full)
        self.fold.setToolTip("收起成员列表" if full else "展开成员列表")
        self.fold.setAccessibleName(f"{self.fold.toolTip()}，共 {count} 位成员")
        self.fold.setIcon(get_icon("团队"))
        self.fold.setIconSize(QSize(15, 15))
        alerts = [
            m
            for m in self.members
            if m.window_id != self.current and m.state in ("question", "error") and (not full or m not in shown)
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
        if not full:
            return
        while len(self.buttons) < visible:
            button = _MemberButton(self.strip, shown[len(self.buttons)])
            button.clicked.connect(lambda _, b=button: self.selected.emit(b.member.window_id))
            button.customContextMenuRequested.connect(
                lambda pt, b=button: self.menuRequested.emit(b.member.window_id, b.mapToGlobal(pt))
            )
            self.buttons.append(button)
            self.row.addWidget(button, 1)
        for i, btn in enumerate(self.buttons):
            btn.setVisible(i < visible)
            if i < visible:
                btn.set_member(shown[i], shown[i] == current)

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
            QPushButton {{ {get_font_family_css()} {font_size_css(12)}
                color:{Colors.TEXT_SECONDARY}; border:none; background:transparent;
                padding:4px 7px; border-radius:7px; }}
            QPushButton:checked {{ background:{Colors.CARD_BG_SOLID}; color:{Colors.TEXT_PRIMARY}; }}
            QPushButton:hover, QPushButton:focus {{ background:{Colors.HOVER_BG_STRONG}; }}
        """)
        for btn in self.buttons:
            btn.updateGeometry()
            btn.update()
        self._refresh()
