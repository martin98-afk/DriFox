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

from PyQt5.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)
from PyQt5.QtWidgets import QApplication, QWidget

from ..utils.appearance import get_unified_font
from ..utils.app_icon import AppIcon
from ..utils.color_parse import parse_color
from ..utils.design_tokens import Animations, Colors, current_theme, scale_font_size
from ..utils.motion import retarget

# 状态文案与配色（idle 走主题 muted，不占用彩色语义）
_STATE_TEXT = {"streaming": "生成中", "question": "待回答", "error": "出错", "unread": "未读", "idle": "空闲"}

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
_GAP_DESC = 5
_TIME_GAP = 10  # 标题首行右侧为相对时间预留的间距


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


def _preview_colors() -> dict:
    try:
        return current_theme() or {}
    except Exception:
        return {}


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
        self._row_rect = None
        self._lines: List[str] = []
        self._time_text = ""
        self._time_w = 0
        self._desc = ""
        self._desc_lines: List[str] = []
        self._theme: dict = {}
        self._reveal = 1.0
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._set_reveal)
        self._guard = QTimer(self)
        self._guard.setInterval(self.GUARD_MS)
        self._guard.timeout.connect(self._guard_tick)
        self.hide()

    # ── 对外接口 ──────────────────────────────────────────

    @staticmethod
    def git_labels(directory: str, project: str = "") -> tuple[str, str, str]:
        """返回 (branch, worktree, branch_label)：展开列表与折叠侧栏共用同一口径。"""
        if not directory:
            return "", "", "未设置工作目录"
        import os

        from ..dependencies import git_worktree

        detector = git_worktree.GitWorktreeDetector
        root = detector.detect_git(directory)
        if root:
            branch = detector.get_current_branch(root) or "HEAD"
            root_name = os.path.basename(str(root).rstrip("/\\")) or str(root)
            if detector.is_worktree(root):
                return branch, root_name, ""
            if not project or root_name.casefold() == str(project).strip().casefold():
                return branch, "主工作树", ""
            return branch, f"{root_name} / 主工作树", ""
        name = os.path.basename(str(directory).rstrip("/\\")) or str(directory)
        label = "工作目录" if project and name.casefold() == str(project).strip().casefold() else name
        return "", label, ""

    def show_for_row(self, view: QWidget, top: int, bottom: int, payload: dict, directory: str = "") -> None:
        """Web 虚拟列表用视口内的行矩形定位，无需逐行创建 Qt 控件。"""
        from ..dependencies import project_meta

        row = QRect(0, top, view.width(), bottom - top).intersected(view.rect())
        if row.isEmpty() or not view.isVisible():
            self.hide_card()
            return
        data = dict(payload)
        project = data.get("project")
        if project:
            data["color"] = project_meta.get_project_color(project, alpha=255)
        branch, worktree, branch_label = self.git_labels(directory, str(project or ""))
        if branch:
            data["branch"] = branch
        if worktree:
            data["worktree"] = worktree
        if branch_label:
            data["branch_label"] = branch_label
        self.show_for(view, view, data, row_rect=row)

    def show_for(self, anchor: QWidget, panel: QWidget, payload: dict, *, row_rect: QRect | None = None) -> None:
        """在 anchor 行右侧（紧贴 panel 右缘）显示卡片。"""
        previous = self._payload
        self._row_rect = row_rect
        self._payload = dict(payload or {})
        self._anchor_ref = weakref.ref(anchor)
        self._panel_ref = weakref.ref(panel)
        visible = self.isVisible()
        # 历史页会向已打开的预览推送状态。只变状态时复用正文和图标，
        # 重绘包括项目名在内的整行（状态胶囊宽度变化时，项目名也会重新省略）。
        if (
            visible
            and self._payload == previous | {"state": self._payload.get("state")}
            and self._theme == _preview_colors()
            and self._f_title == _card_font(14, bold=True)
        ):
            self._place()
            if self._payload != previous:
                self.update(0, _SHADOW, self.width(), _PAD + self._project_h + _GAP_PROJECT)
            return
        self._prepare()
        self._place()
        if visible:
            # 相同行数的标题、摘要或时间变化不会触发 resize 或 showEvent。
            self.update()
        else:
            # 文字和窗口直接就位。只展开顶部的项目色带，避免透明浮窗牵动整窗合成。
            if retarget(self._motion, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_ENTER):
                self._set_reveal(0.0)
            else:
                self._set_reveal(1.0)
        self.show()
        self._guard.start()

    def _set_reveal(self, progress):
        self._reveal = progress
        self.update(_SHADOW, _SHADOW, self.width() - 2 * _SHADOW, 4)

    def hideEvent(self, event):
        self._guard.stop()
        self._motion.stop()
        self._reveal = 1.0
        super().hideEvent(event)

    def hide_card(self) -> None:
        self._guard.stop()
        try:
            self.hide()
        except RuntimeError:
            pass

    # ── 尺寸与主题 ────────────────────────────────────────

    def _prepare(self) -> None:
        theme = _preview_colors()
        self._theme = dict(theme)
        self._c_bg = parse_color(theme.get("card_bg_solid", Colors.CARD_BG_SOLID))
        self._c_border = parse_color(theme.get("border", Colors.BORDER))
        self._c_text = parse_color(theme.get("text_primary", Colors.TEXT_PRIMARY))
        self._c_secondary = parse_color(theme.get("text_secondary", Colors.TEXT_SECONDARY))
        self._c_muted = parse_color(theme.get("text_muted", Colors.TEXT_MUTED))
        self._c_divider = parse_color(theme.get("divider_color", Colors.DIVIDER_COLOR))

        self._branch_icon = AppIcon.BRANCH.icon(color=self._c_muted)
        self._worktree_icon = None
        if self._payload.get("worktree"):
            try:
                from PyQt5.QtCore import QByteArray
                from PyQt5.QtSvg import QSvgRenderer

                color = self._c_muted.name()
                svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
                    f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                    '<circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="12" cy="18" r="3"/>'
                    '<path d="M6 9v1c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V9"/><path d="M12 12v3"/></svg>'
                )
                self._worktree_icon = QSvgRenderer(QByteArray(svg.encode("utf-8")))
            except Exception:
                self._worktree_icon = None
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
        self._time_text = str(self._payload.get("time") or "").strip()
        self._time_w = self._fm_body.horizontalAdvance(self._time_text) if self._time_text else 0
        title = str(self._payload.get("title") or "").strip() or "未命名会话"
        desc = " ".join(str(self._payload.get("desc") or "").split())
        # 标题通常由首条消息生成；只有一条消息时摘要等于标题，不再重复展示。
        self._desc = "" if not desc or desc == title else desc
        self._lines = self._wrap_title()
        self._desc_lines = self._wrap_desc()
        self.setFixedSize(self._width, self._content_height())

    def _content_width(self) -> int:
        return self._width - 2 * (_SHADOW + _PAD)

    def _content_height(self) -> int:
        h = _PAD + self._project_h + _GAP_PROJECT
        h += len(self._lines) * self._title_line_h()
        if self._desc_lines:
            h += _GAP_DESC + len(self._desc_lines) * self._desc_line_h()
        h += _GAP_TITLE + _DIVIDER_BLOCK + self._info_h
        h += _PAD
        return h + 2 * _SHADOW

    def _title_line_h(self) -> int:
        return self._fm_title.height() + 1

    def _desc_line_h(self) -> int:
        return self._fm_body.height() + 1

    def _wrap_title(self) -> List[str]:
        """标题最多两行：优先在空格 / CJK 边界断开，避免把英文单词劈成两半。"""
        title = str(self._payload.get("title") or "").strip() or "未命名会话"
        avail = self._content_width()
        fm = self._fm_title
        full = fm.horizontalAdvance(title)
        reserved = self._time_w + _TIME_GAP if self._time_text else 0
        first_avail = max(1, avail - reserved)
        if full <= first_avail:
            return [title]

        # 一行略放不下时平衡两行，避免末行只剩一两个字。Qt 负责字形簇和标点禁则。
        layout = QTextLayout(title, self._f_title)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(first_avail)
        if full < avail * 1.5:
            line.setLineWidth(min(first_avail, full * 0.5))
        # QTextLine 位置按 UTF-16 计数，不能直接切 Python 字符串。
        encoded = title.encode("utf-16-le", errors="replace")
        cut = line.textLength() * 2
        if full < avail * 1.5 and fm.horizontalAdvance(encoded[cut:].decode("utf-16-le")) > avail:
            line.setLineWidth(first_avail)
            cut = line.textLength() * 2
        layout.endLayout()
        first = encoded[:cut].decode("utf-16-le").rstrip()
        rest = encoded[cut:].decode("utf-16-le").strip()
        return [first, fm.elidedText(rest, Qt.ElideRight, avail)] if rest else [first]

    def _wrap_desc(self) -> List[str]:
        """摘要最多两行，超长在末行省略号截断。"""
        text = self._desc
        if not text:
            return []
        avail = self._content_width()
        fm = self._fm_body
        if fm.horizontalAdvance(text) <= avail:
            return [text]
        layout = QTextLayout(text, self._f_body)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(avail)
        encoded = text.encode("utf-16-le", errors="replace")
        cut = line.textLength() * 2
        layout.endLayout()
        first = encoded[:cut].decode("utf-16-le").rstrip()
        rest = encoded[cut:].decode("utf-16-le").strip()
        return [first, fm.elidedText(rest, Qt.ElideRight, avail)] if rest else [first]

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
            visible = [
                w for w in parent_splitter.findChildren(QWidget, options=Qt.FindDirectChildrenOnly) if w.isVisible()
            ]
            if len(visible) > 1:
                # 侧栏内部还有卡片区在显示：贴 TabPanel 自己的右缘
                return panel.mapToGlobal(QPoint(panel.width(), 0)).x()
        return frame.mapToGlobal(QPoint(frame.width(), 0)).x()

    def _place(self) -> None:
        anchor = self._anchor_ref() if self._anchor_ref is not None else None
        panel = self._panel_ref() if self._panel_ref is not None else None
        if anchor is None or panel is None:
            return
        row = self._row_rect or anchor.rect()
        tl = anchor.mapToGlobal(row.topLeft())
        self._anchor_tl = tl
        # 水平：紧贴侧边栏右缘。窗口坐标含四周 _SHADOW 的阴影留白，必须减去，
        # 否则视觉边缘比侧栏多出 9px（看着"没贴上"）。
        x = self._sidebar_right_x(panel) + _GAP - _SHADOW
        inner_h = self.height() - 2 * _SHADOW
        y = tl.y() - _SHADOW + (row.height() - inner_h) // 2

        screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            y = max(avail.top() + 6, min(y, avail.bottom() - 6 - self.height()))
            if x + self.width() > avail.right() - 6:
                # 右侧空间不足（超窄窗口）：退到行的右缘
                x = min(avail.right() - 6 - self.width(), tl.x() + row.width() + _GAP - _SHADOW)
                if self._row_rect is not None and tl.x() - self.width() >= avail.left():
                    x = tl.x() - self.width() - _GAP + _SHADOW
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
        row = self._row_rect or anchor.rect()
        if not row.contains(anchor.mapFromGlobal(cursor)):
            self.hide_card()
            return
        # 锚点位移（列表滚动 / 主窗口移动）→ 跟随重定位
        new_tl = anchor.mapToGlobal(row.topLeft())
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
            painter.drawRoundedRect(card.adjusted(-i, -i + 1, i, i + 2), _RADIUS + i, _RADIUS + i)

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
        extent = card.width() * (0.18 + 0.54 * self._reveal)
        grad = QLinearGradient(card.topLeft(), QPointF(card.left() + extent, card.top()))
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
        state_color = parse_color(
            {
                "streaming": Colors.TEXT_ACCENT,
                "question": Colors.RING_WARNING,
                "error": Colors.REALTIME_ERROR,
                "unread": Colors.TEXT_ACCENT,
            }.get(state, self._c_muted.name())
        )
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
        painter.setPen(self._c_text)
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

        # ── 标题（1~2 行，主色加粗）+ 首行右侧相对时间 ──
        title_y = y
        painter.setFont(self._f_title)
        painter.setPen(self._c_text)
        line_h = self._title_line_h()
        for line in self._lines:
            painter.drawText(QPointF(x0, y + self._fm_title.ascent()), line)
            y += line_h
        if self._time_text:
            painter.setFont(self._f_body)
            painter.setPen(self._c_muted)
            time_rect = QRectF(card.right() - _PAD - self._time_w - 1, title_y, self._time_w + 1, line_h)
            painter.drawText(time_rect, Qt.AlignRight | Qt.AlignVCenter, self._time_text)

        # ── 摘要（最多两行）──
        if self._desc_lines:
            y += _GAP_DESC
            painter.setFont(self._f_body)
            painter.setPen(self._c_secondary)
            desc_h = self._desc_line_h()
            for line in self._desc_lines:
                painter.drawText(QPointF(x0, y + self._fm_body.ascent()), line)
                y += desc_h

        # ── 分隔线 ──
        y += _GAP_TITLE
        div_y = y + 10
        painter.setPen(QPen(self._c_divider, 1.0))
        painter.drawLine(QPointF(x0, div_y + 0.5), QPointF(card.right() - _PAD, div_y + 0.5))
        y += _DIVIDER_BLOCK

        # ── 分支（左）/ 工作树（右）同行 ──
        row_right = card.right() - _PAD
        worktree = str(payload.get("worktree") or "").strip()
        wt_text = ""
        wt_w = 0.0
        painter.setFont(self._f_body)
        if worktree and self._worktree_icon is not None:
            max_wt_w = max(24, int((row_right - x0) * 0.45))
            wt_text = self._fm_body.elidedText(worktree, Qt.ElideMiddle, max_wt_w)
            wt_w = 13 + 7 + self._fm_body.horizontalAdvance(wt_text)

        branch = str(payload.get("branch") or "").strip()
        icon_rect = QRectF(x0, y + 2.5, 13, 13)
        self._branch_icon.paint(painter, icon_rect.toRect())
        value_x = icon_rect.right() + 7
        if branch:
            painter.setPen(self._c_text)
            text = branch
        else:
            painter.setPen(self._c_muted)
            text = payload.get("branch_label") or "非 Git 仓库"
        branch_w = max(0, int(row_right - value_x - (wt_w + 12 if wt_w else 0)))
        painter.drawText(
            QPointF(value_x, icon_rect.center().y() + self._fm_body.ascent() / 2 - 1),
            self._fm_body.elidedText(text, Qt.ElideMiddle, branch_w),
        )

        if wt_w:
            wt_left = row_right - wt_w
            icon_rect = QRectF(wt_left, y + 2.5, 13, 13)
            self._worktree_icon.render(painter, icon_rect)
            painter.setPen(self._c_secondary)
            painter.drawText(
                QPointF(icon_rect.right() + 7, icon_rect.center().y() + self._fm_body.ascent() / 2 - 1),
                wt_text,
            )
