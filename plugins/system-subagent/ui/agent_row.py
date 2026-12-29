# -*- coding: utf-8 -*-
"""子代理任务行。整行进入当前轮次会话，停止操作单独命中。"""

import time

from PyQt5.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QFontDatabase, QPainter, QPen
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from drifox_zero.sdk import (
    Colors,
    scale_font_size,
    InlinePanelStyle as Style,
    qcolor_from_token,
)


def _clean_single_line(text: str) -> str:
    return (text or "").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


class _RowElidedLabel(QLabel):
    """子代理行单行省略标签：self.text() 恒为原文，绘制时按可用宽度省略。

    1. 普通 QLabel 的 minimumSizeHint 等于全文宽，行区 QScrollArea 禁用横向滚动
       时会被长状态提示撑到上千像素宽，挤掉工具数和停止按钮；这里最小宽恒为 0。
    2. 不把省略结果写回 QLabel 文本，展示层才截断，.text() 与测试始终能读到原文。
    """

    def __init__(self, text: str = "", parent=None, hint_width: int = 0, elide_mode=Qt.TextElideMode.ElideRight):
        super().__init__(_clean_single_line(text), parent)
        self._hint_width = hint_width
        self._elide_mode = elide_mode
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def setText(self, a0: str | None):
        clean = _clean_single_line(a0 or "")
        super().setText(clean)
        self.updateGeometry()
        self.update()

    def minimumSizeHint(self):
        fm = self.fontMetrics()
        return QSize(0, max(1, fm.height() + 2))

    def sizeHint(self):
        fm = self.fontMetrics()
        full_w = fm.horizontalAdvance(self.text()) + 8
        w = min(full_w, self._hint_width) if self._hint_width > 0 else int(full_w)
        return QSize(max(w, 4), max(1, fm.height() + 2))

    def paintEvent(self, a0):
        text = self.text()
        if not text:
            return
        rect = self.contentsRect()
        fm = self.fontMetrics()
        shown = fm.elidedText(text, self._elide_mode, max(1, rect.width()))
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.TextAntialiasing, True)
            painter.setFont(self.font())
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.drawText(rect, self.alignment(), shown)
        finally:
            painter.end()


def type_size(base: int) -> int:
    """次级信息随全局字号缩放，大字号下与正文保持层次。"""
    delta = scale_font_size(14) - 14
    return max(9, base + round(delta * 0.6))


def running_color():
    return qcolor_from_token(Colors.TEXT_ACCENT)


class _StateNode(QWidget):
    """所有状态共用同一圆心和描边，避免依赖字体内的特殊符号。"""

    def __init__(self, parent, state="running"):
        super().__init__(parent)
        self.setFixedSize(Style.LEADING, Style.LEADING)
        self.state = state
        self._angle = 0
        self.setAccessibleName({"running": "执行中", "done": "已完成", "error": "失败或中止"}[state])

    def set_angle(self, degrees: float):
        self._angle = degrees
        self.update()

    def paintEvent(self, a0):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = Style.ICON if self.state != "running" else Style.ICON + 4
        p.translate((self.width() - side) / 2, (self.height() - side) / 2)
        p.scale(side / 32, side / 32)
        ink = running_color()
        if self.state != "running":
            ink = qcolor_from_token(Colors.REALTIME_SUCCESS if self.state == "done" else Colors.REALTIME_ERROR)
        track = qcolor_from_token(ink.name())
        track.setAlpha(110 if self.state == "error" else 60)
        ring = QRectF(1, 1, 30, 30)
        pen = QPen(track, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawEllipse(ring)
        pen.setColor(ink)
        p.setPen(pen)
        if self.state == "running":
            p.drawArc(ring, int(-16 * self._angle), 16 * 140)
            p.drawRoundedRect(QRectF(9, 11.5, 14, 11), 3, 3)
            for x in (13.5, 18.5):
                p.drawLine(QPointF(x, 16), QPointF(x, 17.5))
            p.drawLine(QPointF(16, 11), QPointF(16, 8))
            p.drawLine(QPointF(13.5, 8), QPointF(16, 8))
            for x in (7, 25):
                p.drawLine(QPointF(x, 16), QPointF(x, 18))
        elif self.state == "done":
            p.drawLine(QPointF(10, 16), QPointF(14, 20))
            p.drawLine(QPointF(14, 20), QPointF(22, 12))
        else:
            p.drawLine(QPointF(16, 9), QPointF(16, 17))
            p.drawPoint(QPointF(16, 22))


class _StopButton(QPushButton):
    """次要操作，悬停或聚焦时强调停止语义。"""

    def paintEvent(self, a0):
        super().paintEvent(a0)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = Colors.SYNTAX_ERROR if self.underMouse() or self.hasFocus() else Colors.TEXT_SECONDARY
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_token(color))
        painter.drawRoundedRect(QRectF(self.width() / 2 - 4.5, self.height() / 2 - 4.5, 9, 9), 1.5, 1.5)


class _TaskHeader(QFrame):
    clicked = pyqtSignal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if not event.isAutoRepeat():
                self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, a0):
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton and self.rect().contains(a0.pos()):
            self.clicked.emit()
            a0.accept()
            return
        super().mouseReleaseEvent(a0)


class AgentTaskRow(QFrame):
    """任务名称与描述共用会话入口，停止按钮独立。"""

    enter_session_requested = pyqtSignal(str)  # task_id, 当用户点击"进入会话"时发出
    stop_requested = pyqtSignal(str)  # task_id, 当用户点击停止按钮时发出

    def __init__(
        self,
        task_id: str,
        agent_name: str,
        task_desc: str,
        model_name: str = "",
        parent=None,
        current_task_id: str = "",
        *,
        inline: bool = False,
    ):
        super().__init__(parent)
        self.task_id = task_id
        # 行身份是子线程（thread_id）；current_task_id 是本轮 turn 的 task_id，
        # 追问/重试/恢复换 turn 不换行，「进入会话」「停止」按它定位。
        self.current_task_id = current_task_id or task_id
        self.agent_name = agent_name
        self.task_desc = task_desc
        self.model_name = model_name
        self._inline: bool | None = None
        self.is_running = True
        self._tool_count = 0
        self._start_time = time.time()
        self._is_finished = False
        self._context_info = ""  # 上下文用量信息（如 token 数）
        self._delivery_status = ""
        self._status_text = ""
        self._warning = False

        self._rotating_icon = _StateNode(self)
        self._success_label = None
        self._error_label = None
        self._setup_ui(inline)

    @property
    def failed(self) -> bool:
        return self._error_label is not None

    def _setup_ui(self, inline):
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._header_widget = _TaskHeader(self)
        outer.addWidget(self._header_widget)
        self._header_widget.setObjectName("AgentTaskHeader")
        self._header_widget.setFocusPolicy(Qt.StrongFocus)
        self._header_widget.setAccessibleName(f"打开 {self.agent_name} 会话")
        self._header_widget.setCursor(Qt.PointingHandCursor)
        self._header_widget.clicked.connect(self._on_enter_session_clicked)
        self._header_layout = header = QHBoxLayout(self._header_widget)
        header.addWidget(self._rotating_icon)
        self._text_layout = text = QVBoxLayout()
        identity = QHBoxLayout()
        identity.setSpacing(8)
        text.addLayout(identity)
        self.agent_label = _RowElidedLabel(self.agent_name, self._header_widget)
        self.agent_label.setObjectName("agentName")
        identity.addWidget(self.agent_label)
        self.model_label = _RowElidedLabel(self.model_name, self._header_widget, elide_mode=Qt.ElideLeft)
        self.model_label.setObjectName("agentDetailLabel")
        identity.addWidget(self.model_label, 1)
        identity.setAlignment(Qt.AlignLeft)
        self.desc_label = _RowElidedLabel(self.task_desc, self._header_widget, hint_width=320)
        self.desc_label.setObjectName("agentDescLabel")
        self.desc_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        details = QHBoxLayout()
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(8)
        details.addWidget(self.desc_label, 1)
        self.metrics_label = _RowElidedLabel("", self._header_widget, hint_width=260)
        self.metrics_label.setObjectName("agentDetailLabel")
        self.metrics_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        details.addWidget(self.metrics_label)
        text.insertLayout(0, details, 1)
        header.addLayout(text, 1)
        self.status_label = _RowElidedLabel("", self._header_widget, hint_width=126)
        self.status_label.setObjectName("agentStatusHint")
        self.status_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.status_label)
        self.time_label = QLabel("00:00", self._header_widget)
        self.time_label.setObjectName("agentDetailLabel")
        self.time_label.setProperty("elapsed", True)
        self.time_label.setAccessibleName("已用时间")
        self.time_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.time_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.time_label)
        self._stop_btn = _StopButton(self._header_widget)
        self._stop_btn.setFixedSize(24, 24)
        self._stop_btn.setFocusPolicy(Qt.StrongFocus)
        self._stop_btn.setCursor(Qt.PointingHandCursor)
        self._stop_btn.setAccessibleName(f"停止 {self.agent_name}")
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        header.addWidget(self._stop_btn)
        self.set_inline(inline)
        self._update_status("")
        self._sync_accessibility()

    def set_inline(self, inline):
        """共用面板按任务描述浏览，代理名和用时放在末尾。"""
        if self._inline == inline:
            return
        self._inline = inline
        text = self._text_layout
        text.setDirection(text.LeftToRight if inline else text.BottomToTop)
        text.setSpacing(Style.GAP * 2 if inline else 2)
        Style.layout_row(self._header_layout, Style.LEADING, detail=not inline)
        policy = self._stop_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(not inline)
        self._stop_btn.setSizePolicy(policy)
        self.refresh_row_style()

    def _sync_accessibility(self):
        stats = "  ·  ".join(s for s in (self.model_name, self._context_info, f"{self._tool_count} 次工具调用") if s)
        self._header_widget.setAccessibleDescription(stats)
        if hasattr(self, "metrics_label"):
            visible_stats = " · ".join(s for s in (self._context_info, f"工具 {self._tool_count}") if s)
            self.metrics_label.setText(visible_stats)
            self.metrics_label.setVisible(bool(visible_stats))

    def _sync_metrics(self):
        unit = max(10, self.agent_label.fontMetrics().horizontalAdvance("字"))
        self.desc_label.setVisible(not self._inline or bool(self.task_desc))
        self.agent_label.setVisible(not self._inline or not self.task_desc or self.width() >= 22 * unit)
        # 工作台分屏时，优先保留任务描述、重试提示和停止按钮。
        # 模型和上下文的全文仍由 accessibleDescription 和会话详情提供。
        compact = self._inline and bool(self.task_desc)
        model_units = 44 if compact else (22 if self._inline else 28)
        show_model = bool(self.model_name) and self.width() >= model_units * unit
        self.model_label.setVisible(show_model)
        self._text_layout.setStretch(0, 2 if compact and show_model else 1)
        self._text_layout.setStretch(1, 1 if compact and show_model else 0)
        self.metrics_label.setMaximumWidth(self.width() // 6 if compact else self.width())
        show_status = not self._inline or bool(self._status_text)
        self.status_label.setVisible((show_status and self.width() >= 30 * unit) or self._warning)
        self.status_label.setMaximumWidth(max(50, self.width() // 4))
        self.time_label.setVisible(self.width() >= (25 if self._warning else 18) * unit)
        self.agent_label.setMaximumWidth(max(46, self.width() // (6 if compact else 3)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_metrics()

    def _on_enter_session_clicked(self):
        """进入会话按钮点击 - 发出信号由父组件处理弹出"""
        self.enter_session_requested.emit(self.task_id)

    def _on_stop_clicked(self):
        """停止按钮点击 - 发出信号由父组件处理中止逻辑"""
        self.stop_requested.emit(self.task_id)

    # ── 公共方法 ──────────────────────────────────────

    def set_description(self, task_desc: str):
        """更新任务描述（续聊复用行时替换为本轮追问内容，显示宽度由控件按像素省略）。"""
        desc = _clean_single_line(task_desc)
        changed = bool(desc) != bool(self.task_desc)
        self.task_desc = desc
        self.desc_label.setText(desc)
        if changed and self._inline:
            self.refresh_row_style()

    def reopen(self, task_description: str = "", model_name: str = "", current_task_id: str = ""):
        """同一子代理续聊：已完成的点击行切回运行中并重置本轮统计。

        行身份 task_id 是 thread_id，续聊只换 current_task_id；同一 turn
        重复投影时保持已有统计不重置。
        """
        turn_id = current_task_id or self.task_id
        if task_description:
            self.set_description(task_description)
        if model_name:
            self.set_model_name(model_name)
        if self.is_running and not self._is_finished and self.current_task_id == turn_id:
            return
        self.current_task_id = turn_id
        self.is_running = True
        self._is_finished = False
        self._start_time = time.time()
        self.set_tool_count(0)
        self.set_context_info("")
        self._delivery_status = ""
        self._update_status("")
        self.time_label.setText("00:00")
        self._restore_running_icon()
        self._stop_btn.show()

    def _restore_running_icon(self):
        """把完成/错误图标换回旋转图标（finish 的反向操作）。"""
        layout = self._header_layout
        anchor = self._error_label or self._success_label
        pos = layout.indexOf(anchor) if anchor is not None else layout.indexOf(self._rotating_icon)
        if anchor is not None:
            layout.removeWidget(anchor)
            anchor.setParent(None)
            anchor.deleteLater()
            self._error_label = None
            self._success_label = None
        if layout.indexOf(self._rotating_icon) < 0:
            if pos < 0:
                pos = 0
            layout.insertWidget(pos, self._rotating_icon)
        self._rotating_icon.setVisible(True)

    def set_rotation_angle(self, angle: float):
        if self.is_running:
            self._rotating_icon.set_angle(angle)

    def set_model_name(self, model_name: str):
        """设置模型名称（运行时更新）"""
        self.model_name = model_name
        self.model_label.setText(model_name)
        self._sync_metrics()
        self._sync_accessibility()

    def set_context_info(self, info: str):
        self._context_info = info
        self._sync_accessibility()

    def _update_status(self, text: str):
        self._status_text = text
        fallback = "运行中" if self.is_running else "异常" if self.failed else "已完成"
        self.status_label.setText(text or fallback)
        warning = "重试" in text or "失败" in text
        if warning != self._warning:
            self._warning = warning
            self.status_label.setProperty("warning", warning)
            style = self.status_label.style()
            if style:
                style.unpolish(self.status_label)
                style.polish(self.status_label)
        self._sync_metrics()

    def set_status_hint(self, text: str):
        """设置运行期提示文案（如 API 重试进度）；空串隐藏。"""
        if self._is_finished:
            return
        text = _clean_single_line(text).strip()
        self._update_status(text)

    def status_hint(self) -> str:
        """返回当前阶段或重试提示原文（不受像素省略影响），供桥接迁移和测试读取。"""
        return self._status_text

    def set_delivery_status(self, text: str):
        """设置完成后的投递状态，完成行也允许更新。"""
        text = _clean_single_line(text).strip()
        self._delivery_status = text
        self._update_status(text)

    def finish(self, success: bool = True):
        """标记任务完成（正常完成或中止）"""
        if self._is_finished:
            return
        self.update_elapsed()
        self.is_running = False
        self._is_finished = True
        self._rotating_icon.setVisible(False)

        self._stop_btn.hide()

        result = _StateNode(self._header_widget, "done" if success else "error")
        if success:
            self._success_label = result
        else:
            self._error_label = result
        header = self._header_layout
        idx = header.indexOf(self._rotating_icon)
        header.removeWidget(self._rotating_icon)
        header.insertWidget(idx, result)
        result.show()
        self._update_status(self._delivery_status)

    def increment_tool_count(self):
        self.set_tool_count(self._tool_count + 1)

    def set_tool_count(self, count: int):
        """直接设定工具调用次数（迁卡对齐用，不做增量）

        与 ``increment_tool_count`` 的区别：迁卡/补投影时同一个任务的累计次数要从
        桥里的记录一次写回，逐次 +1 会把历史计数重复累加。
        """
        self._tool_count = max(0, int(count))
        self._sync_accessibility()

    def update_elapsed(self):
        """更新已用时间显示（每秒由父组件定时器驱动）"""
        if self._is_finished:
            return
        elapsed = int(time.time() - self._start_time)
        mins = elapsed // 60
        secs = elapsed % 60
        time_str = f"{mins:02d}:{secs:02d}"
        self.time_label.setText(time_str)

    # ── 样式刷新 ──────────────────────────────────────

    def refresh_row_style(self):
        """响应主题切换，刷新所有标签颜色"""
        Colors.refresh()
        self.setStyleSheet(f"""
            {Style.row_css("AgentTaskHeader")}
            QLabel {{ {Style.text_css()} border: none; }}
            QLabel#agentName {{ {Style.text_css(secondary=self._inline and bool(self.task_desc))} }}
            QLabel#agentDescLabel {{ {Style.text_css(secondary=not self._inline)} }}
            QLabel#agentDetailLabel, QLabel#agentStatusHint {{ {Style.text_css(secondary=True)} }}
            QLabel#agentStatusHint[warning="true"] {{ color: {Colors.SYNTAX_ERROR}; }}
            QLabel#agentDetailLabel[elapsed="true"] {{
                font-family: "{QFontDatabase.systemFont(QFontDatabase.FixedFont).family()}"; }}
            {Style.action_css("QPushButton")}
            QPushButton:hover, QPushButton:focus {{ border-color: {Colors.SYNTAX_ERROR}; }}
        """)
        self._sync_metrics()
        self._rotating_icon.update()
