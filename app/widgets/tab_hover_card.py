# -*- coding: utf-8 -*-
"""侧边栏标签页的专用 hover 信息卡（替代系统 tooltip）。

紧贴侧边栏右缘弹出，展示：会话标题 / 项目 / 运行状态 / Git 分支 / 工作树。

为什么是顶层 Qt.Tool owned 窗口（路线 C，与 sidebar_hover_preview 同源决策）：
- 不占主窗口客户区 → 不破坏 frameless 的边缘 resize；
- owned 窗口 z-order 恒在 owner 之上 → 能压住对话区 QWebEngineView；
- WA_ShowWithoutActivating → 悬停弹出不抢焦点。

为什么不用系统 tooltip / SimpleHoverTooltip：那是单行气泡、贴在控件正上方，
会盖住行内容，且装不下「项目 + 分支 + 状态」这类多字段信息。
"""

from __future__ import annotations

import weakref
from typing import List, Optional

from PyQt5.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt5.QtWidgets import QApplication, QWidget

from app.utils.color_parse import parse_color
from app.utils.design_tokens import Colors, current_theme, scale_font_size
from app.utils.utils import get_unified_font

# 状态文案与配色（idle 走主题 muted，不占用彩色语义）
_STATE_TEXT = {"streaming": "生成中", "question": "待回答", "error": "出错", "idle": "空闲"}
_STATE_COLOR = {"streaming": "#3DDCFF", "question": "#F59E0B", "error": "#EF4444"}

# 卡片几何（内容区；阴影由 SHADOW 四周留白自绘）
# 宽度跟随字号缩放：用户把字号调大时（scale_font_size 增量可达 +7px），
# 固定 292px 会把项目名/分支名挤成省略号。
_SHADOW = 9
_PAD = 14
_GAP = 6  # 与侧栏边缘的间距：再大就看着不贴边了
_RADIUS = 12
_WIDTH_BASE = 292
_GAP_PROJECT = 10
_GAP_TITLE = 12
_DIVIDER_BLOCK = 21  # 1px 分隔线 + 上下各 10
_GAP_INFO = 5


def _card_font(size: int, bold: bool = False) -> QFont:
    """像素口径字体。

    get_unified_font(size) 内部是 QFont(family, size)，size 按**点**解释；
    常规控件靠 QSS `font-size: Npx` 覆盖回像素，而本卡是纯 QPainter 自绘、
    没有 QSS，直接吃 pt 会让字号比侧栏大 40%（delta=+7 时 14pt 行高 29px，
    侧栏行标题仅 19px）。与 square_avatar / tab_panel 头像同一写法。
    """
    font = get_unified_font()
    font.setPixelSize(scale_font_size(size))
    font.setBold(bold)
    return font


def _branch_icon(painter: QPainter, rect: QRectF, color: QColor) -> None:
    """Lucide git-branch 轮廓（项目没有 branch 图标资源，按同一套线条自绘）"""
    s = rect.width() / 24.0

    def pt(x: float, y: float) -> QPointF:
        return QPointF(rect.left() + x * s, rect.top() + y * s)

    pen = QPen(color, max(1.2, 1.6 * s), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawLine(pt(6, 3), pt(6, 15))
    painter.drawEllipse(pt(18, 6), 3 * s, 3 * s)
    painter.drawEllipse(pt(6, 18), 3 * s, 3 * s)
    path = QPainterPath(pt(18, 9))
    path.cubicTo(pt(18, 13.5), pt(13.5, 18), pt(9, 18))
    painter.drawPath(path)


def _folder_icon(painter: QPainter, rect: QRectF, color: QColor) -> None:
    """简化文件夹轮廓（工作树所在目录）"""
    s = rect.width() / 24.0

    def pt(x: float, y: float) -> QPointF:
        return QPointF(rect.left() + x * s, rect.top() + y * s)

    pen = QPen(color, max(1.2, 1.6 * s), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    path = QPainterPath(pt(3, 19))
    path.lineTo(pt(3, 5))
    path.lineTo(pt(9, 5))
    path.lineTo(pt(11, 8))
    path.lineTo(pt(21, 8))
    path.lineTo(pt(21, 19))
    path.closeSubpath()
    painter.drawPath(path)


class TabHoverCard(QWidget):
    """标签页 hover 信息卡：自绘卡片，内容由 payload 驱动，尺寸随内容自适应。"""

    # 悬浮检测轮询：兜底收起（漏发 Leave / 失焦 / 锚点被裁剪）
    GUARD_MS = 120

    def __init__(self, owner: Optional[QWidget] = None):
        # 窗口类型与 parent 都对齐 SimpleHoverTooltip（项目内长期验证）：
        # - Qt.ToolTip：不参与窗口层级竞争。Qt.Tool 在 macOS 上会创建 NSPanel
        #   并触发层级重排，与 QWebEngineView 的原生 CALayer 合成冲突（实测
        #   一 hover 整个 webview 区域变空白、主线程卡死）。
        # - parent=None：顶层独立窗口。挂到子控件上会让 Qt 提升 parent 到
        #   顶层窗口并参与其子对象树，标签页重建时窗口被连带销毁，留下悬空引用。
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setObjectName("tabHoverCard")
        self._payload: dict = {}
        self._anchor_ref: Optional["weakref.ref"] = None
        self._panel_ref: Optional["weakref.ref"] = None
        self._anchor_tl = QPoint(0, 0)
        self._lines: List[str] = []
        self._theme: dict = {}
        self._guard = QTimer(self)
        self._guard.setInterval(self.GUARD_MS)
        self._guard.timeout.connect(self._guard_tick)
        self.hide()

    # ── 对外接口 ──────────────────────────────────────────

    def show_for(self, anchor: QWidget, panel: QWidget, payload: dict) -> None:
        """在 anchor 行右侧（紧贴 panel 右缘）显示卡片。"""
        self._payload = dict(payload or {})
        self._anchor_ref = weakref.ref(anchor)
        self._panel_ref = weakref.ref(panel)
        self._prepare()
        self._place()
        self.show()
        self._guard.start()

    def hide_card(self) -> None:
        self._guard.stop()
        try:
            self.hide()
        except RuntimeError:
            pass

    # ── 尺寸与主题 ────────────────────────────────────────

    def _prepare(self) -> None:
        theme: dict = {}
        try:
            theme = current_theme() or {}
        except Exception:
            theme = {}
        self._theme = theme
        self._c_bg = parse_color(theme.get("card_bg_solid", Colors.CARD_BG_SOLID))
        self._c_border = parse_color(theme.get("border", Colors.BORDER))
        self._c_text = parse_color(theme.get("text_primary", Colors.TEXT_PRIMARY))
        self._c_secondary = parse_color(theme.get("text_secondary", Colors.TEXT_SECONDARY))
        self._c_muted = parse_color(theme.get("text_muted", Colors.TEXT_MUTED))
        self._c_divider = parse_color(theme.get("divider_color", Colors.DIVIDER_COLOR))

        self._f_title = _card_font(14, bold=True)
        self._f_body = _card_font(11)
        self._f_small = _card_font(10)
        self._fm_title = QFontMetrics(self._f_title)
        self._fm_body = QFontMetrics(self._f_body)
        self._fm_small = QFontMetrics(self._f_small)
        # 行高跟随字号：用户把字号调大时固定行高会把文字顶出胶囊/行框
        self._project_h = max(22, self._fm_body.height() + 4)
        self._info_h = max(18, self._fm_body.height() + 2)
        self._pill_h = max(18, self._fm_small.height() + 2)

        self._width = _WIDTH_BASE + max(0, scale_font_size(11) - 11) * 9
        self._lines = self._wrap_title()
        self.setFixedSize(self._width, self._content_height())

    def _content_width(self) -> int:
        return self._width - 2 * (_SHADOW + _PAD)

    def _content_height(self) -> int:
        h = _PAD + self._project_h + _GAP_PROJECT
        h += len(self._lines) * self._title_line_h()
        h += _GAP_TITLE + _DIVIDER_BLOCK + self._info_h
        if (self._payload.get("worktree") or "").strip():
            h += _GAP_INFO + self._info_h
        h += _PAD
        return h + 2 * _SHADOW

    def _title_line_h(self) -> int:
        return self._fm_title.height() + 1

    def _wrap_title(self) -> List[str]:
        """标题最多两行：优先在空格 / CJK 边界断开，避免把英文单词劈成两半。"""
        title = str(self._payload.get("title") or "").strip() or "未命名会话"
        avail = self._content_width()
        fm = self._fm_title
        if fm.horizontalAdvance(title) <= avail:
            return [title]

        # 贪心：累加到超宽，再回退到最近的可断点（空格后 / CJK 字符后）
        def _is_cjk(ch: str) -> bool:
            return "\u3000" <= ch <= "\u9fff" or "\uff00" <= ch <= "\uffef"

        cut = 0
        for i, ch in enumerate(title):
            if fm.horizontalAdvance(title[: i + 1]) > avail:
                break
            cut = i + 1
        # 回退到断点：优先空格，其次 CJK 边界
        best = cut
        for i in range(cut, 0, -1):
            ch = title[i - 1]
            if ch in " \t/·-—":
                best = i
                break
            if _is_cjk(ch):
                best = i
                break
        best = max(1, best)
        first = title[:best].rstrip()
        rest = title[best:].strip()
        if not rest:
            return [first or title[:cut]]
        return [first, fm.elidedText(rest, Qt.ElideRight, avail)]

    # ── 定位 ──────────────────────────────────────────────

    def _sidebar_right_x(self, panel: QWidget) -> int:
        """侧边栏视觉右缘的全局 x。

        TabPanel 外面还包着一层 #tabFrame（圆角卡片），panel 内部列表还有
        6px 右内边距，直接用 panel.width() 会让卡片离侧栏边缘差出十几像素。
        沿父链找 tabFrame 取它的右缘最贴边。

        ⚠️ 左侧卡片区（container="left"）打开时，tabFrame 内部是
        「TabPanel | 卡片区」的 splitter，此时 tabFrame 右缘跑到卡片区外侧，
        卡片要贴的是 TabPanel 右缘（即卡片区左缘），故回退到 panel 自身。
        """
        node = panel
        frame = None
        while node is not None:
            if node.objectName() == "tabFrame":
                frame = node
                break
            node = node.parentWidget()
        if frame is None:
            return panel.mapToGlobal(QPoint(panel.width(), 0)).x()
        parent_splitter = panel.parentWidget()
        if parent_splitter is not None and parent_splitter.metaObject().className().endswith("Splitter"):
            visible = [w for w in parent_splitter.findChildren(QWidget, options=Qt.FindDirectChildrenOnly) if w.isVisible()]
            if len(visible) > 1:
                # 侧栏内部还有卡片区在显示：贴 TabPanel 自己的右缘
                return panel.mapToGlobal(QPoint(panel.width(), 0)).x()
        return frame.mapToGlobal(QPoint(frame.width(), 0)).x()

    def _place(self) -> None:
        anchor = self._anchor_ref() if self._anchor_ref is not None else None
        panel = self._panel_ref() if self._panel_ref is not None else None
        if anchor is None or panel is None:
            return
        tl = anchor.mapToGlobal(QPoint(0, 0))
        self._anchor_tl = tl
        # 水平：紧贴侧边栏右缘。窗口坐标含四周 _SHADOW 的阴影留白，必须减去，
        # 否则视觉边缘比侧栏多出 9px（看着"没贴上"）。
        x = self._sidebar_right_x(panel) + _GAP - _SHADOW
        inner_h = self.height() - 2 * _SHADOW
        y = tl.y() - _SHADOW + (anchor.height() - inner_h) // 2

        screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            y = max(avail.top() + 6, min(y, avail.bottom() - 6 - self.height()))
            if x + self.width() > avail.right() - 6:
                # 右侧空间不足（超窄窗口）：退到行的右缘
                x = min(avail.right() - 6 - self.width(), tl.x() + anchor.width() + _GAP - _SHADOW)
        self.move(int(x), int(y))

    # ── 收起兜底 ──────────────────────────────────────────

    def _guard_tick(self) -> None:
        if not self.isVisible():
            self._guard.stop()
            return
        anchor = self._anchor_ref() if self._anchor_ref is not None else None
        if anchor is None or not anchor.isVisible():
            self.hide_card()
            return
        cursor = QCursor.pos()
        if self.frameGeometry().contains(cursor):
            return
        if not anchor.rect().contains(anchor.mapFromGlobal(cursor)):
            self.hide_card()
            return
        # 锚点位移（列表滚动 / 主窗口移动）→ 跟随重定位
        new_tl = anchor.mapToGlobal(QPoint(0, 0))
        if new_tl != self._anchor_tl:
            self._place()

    # ── 绘制 ──────────────────────────────────────────────

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        card = QRectF(self.rect()).adjusted(_SHADOW, _SHADOW, -_SHADOW, -_SHADOW)

        # 柔和投影：由外向内逐层加深的圆角矩形
        for i in range(7, 0, -1):
            alpha = int(24 * (1 - (i - 1) / 7.0) ** 2)
            if alpha <= 0:
                continue
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(
                card.adjusted(-i, -i + 1, i, i + 2), _RADIUS + i, _RADIUS + i
            )

        # 卡面
        painter.setBrush(self._c_bg)
        pen = QPen(self._c_border)
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.drawRoundedRect(card, _RADIUS, _RADIUS)

        payload = self._payload
        project_color = parse_color(payload.get("color") or "#6b7280")

        # 顶部项目色渐变细条：卡片与项目身份的第一层绑定
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(card, _RADIUS, _RADIUS)
        painter.setClipPath(clip)
        grad = QLinearGradient(card.topLeft(), QPointF(card.left() + card.width() * 0.72, card.top()))
        c0 = QColor(project_color)
        c0.setAlpha(235)
        c1 = QColor(project_color)
        c1.setAlpha(0)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        painter.fillRect(QRectF(card.left(), card.top(), card.width(), 3.0), grad)
        painter.restore()

        x0 = card.left() + _PAD
        y = card.top() + _PAD

        # ── 项目行：项目名 · 角色，右端状态 pill（项目身份由顶部色条承担，不再画色块）──
        state = str(payload.get("state") or "idle")
        state_text = _STATE_TEXT.get(state, "空闲")
        if state in _STATE_COLOR:
            state_color = QColor(_STATE_COLOR[state])
        else:
            state_color = QColor(self._c_muted)
        pill_h = self._pill_h
        dot_d = 6.0
        pill_w = 9 + dot_d + 5 + self._fm_small.horizontalAdvance(state_text) + 10
        pill = QRectF(card.right() - _PAD - pill_w, y + (self._project_h - pill_h) / 2, pill_w, pill_h)
        pill_bg = QColor(state_color)
        pill_bg.setAlpha(34)
        painter.setPen(Qt.NoPen)
        painter.setBrush(pill_bg)
        painter.drawRoundedRect(pill, pill_h / 2, pill_h / 2)
        painter.setBrush(state_color)
        painter.drawEllipse(QPointF(pill.left() + 9 + dot_d / 2, pill.center().y()), dot_d / 2, dot_d / 2)
        painter.setPen(state_color)
        painter.setFont(self._f_small)
        text_rect = QRectF(pill.left() + 9 + dot_d + 5, pill.top(), pill.width() - 19 - dot_d, pill.height())
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, state_text)

        name_x = x0
        avail_w = max(20.0, pill.left() - 12 - name_x)
        project_text = str(payload.get("project") or "").strip() or "未归属项目"
        role = str(payload.get("role") or "").strip()
        if role:
            project_text = f"{project_text} · {role}"
        painter.setFont(self._f_body)
        painter.setPen(self._c_secondary)
        painter.drawText(
            QPointF(name_x, y + self._project_h / 2 + self._fm_body.ascent() / 2 - 1),
            self._fm_body.elidedText(project_text, Qt.ElideRight, int(avail_w)),
        )
        y += self._project_h + _GAP_PROJECT

        # ── 标题（1~2 行，主色加粗）──
        painter.setFont(self._f_title)
        painter.setPen(self._c_text)
        line_h = self._title_line_h()
        for line in self._lines:
            painter.drawText(QPointF(x0, y + self._fm_title.ascent()), line)
            y += line_h

        # ── 分隔线 ──
        y += _GAP_TITLE
        div_y = y + 10
        painter.setPen(QPen(self._c_divider, 1.0))
        painter.drawLine(QPointF(x0, div_y + 0.5), QPointF(card.right() - _PAD, div_y + 0.5))
        y += _DIVIDER_BLOCK

        # ── 分支 / 工作树 ──
        branch = str(payload.get("branch") or "").strip()
        icon_rect = QRectF(x0, y + 2.5, 13, 13)
        _branch_icon(painter, icon_rect, self._c_muted)
        value_x = icon_rect.right() + 7
        painter.setFont(self._f_body)
        if branch:
            painter.setPen(self._c_text)
            text = branch
        else:
            painter.setPen(self._c_muted)
            text = "非 Git 仓库"
        painter.drawText(
            QPointF(value_x, icon_rect.center().y() + self._fm_body.ascent() / 2 - 1),
            self._fm_body.elidedText(text, Qt.ElideMiddle, int(card.right() - _PAD - value_x)),
        )
        y += self._info_h

        worktree = str(payload.get("worktree") or "").strip()
        if worktree:
            y += _GAP_INFO
            icon_rect = QRectF(x0, y + 2.5, 13, 13)
            _folder_icon(painter, icon_rect, self._c_muted)
            value_x = icon_rect.right() + 7
            painter.setPen(self._c_secondary)
            painter.drawText(
                QPointF(value_x, icon_rect.center().y() + self._fm_body.ascent() / 2 - 1),
                self._fm_body.elidedText(
                    worktree, Qt.ElideMiddle, int(card.right() - _PAD - value_x)
                ),
            )
