# -*- coding: utf-8 -*-
"""子代理任务行。标题控制详情，详情区允许选中文本与操作当前轮次。"""

import time

from PyQt5.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QFontDatabase, QPainter, QPen, QTextLayout, QTextOption
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from app.plugins.sdk import (
    Colors,
    DisclosureButton,
    scale_font_size,
    get_font_family_css,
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
        self.setToolTip(self.text())

    def setText(self, a0: str | None):
        clean = _clean_single_line(a0 or "")
        super().setText(clean)
        self.setToolTip(clean)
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
    ink = qcolor_from_token(Colors.TEXT_ACCENT)
    if ink.red() == ink.green() == ink.blue():
        # 单色主题下用冷色标出仍在变化的任务。
        return qcolor_from_token("#84B5FF" if ink.lightness() > 128 else "#3770CE")
    return ink


class _StateNode(QWidget):
    """所有状态共用同一圆心和描边，避免依赖字体内的特殊符号。"""

    def __init__(self, parent, state="running"):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self.state = state
        self._angle = 0
        self.setToolTip({"running": "执行中", "done": "已完成", "error": "失败或中止"}[state])
        self.setAccessibleName(self.toolTip())

    def set_angle(self, degrees: float):
        self._angle = degrees
        self.update()

    def paintEvent(self, a0):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.state == "running":
            ink = running_color()
            track = qcolor_from_token(ink.name())
            track.setAlpha(60)
            ring = QRectF(2.5, 2.5, 13, 13)
            pen = QPen(track, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawEllipse(ring)
            pen.setColor(ink)
            p.setPen(pen)
            p.drawArc(ring, int(-16 * self._angle), 16 * 115)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawEllipse(QPointF(9, 9), 2.3, 2.3)
            return
        ink = qcolor_from_token(Colors.REALTIME_SUCCESS if self.state == "done" else Colors.REALTIME_ERROR)
        p.setPen(QPen(ink, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(QRectF(2.5, 2.5, 13, 13))
        if self.state == "done":
            p.drawLine(QPointF(6, 9), QPointF(8, 11))
            p.drawLine(QPointF(8, 11), QPointF(12, 7))
        else:
            p.drawLine(QPointF(9, 6), QPointF(9, 9.5))
            p.drawPoint(QPointF(9, 12))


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

    def mouseReleaseEvent(self, a0):
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton and self.rect().contains(a0.pos()):
            self.clicked.emit()
            a0.accept()
            return
        super().mouseReleaseEvent(a0)


class AgentTaskRow(QFrame):
    """单行子智能体任务 - 点击可展开显示详情"""

    toggled = pyqtSignal(str)  # task_id, 当展开/收起时发出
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
    ):
        super().__init__(parent)
        self.task_id = task_id
        # 行身份是子线程（thread_id）；current_task_id 是本轮 turn 的 task_id，
        # 追问/重试/恢复换 turn 不换行，「进入会话」「停止」按它定位。
        self.current_task_id = current_task_id or task_id
        self.agent_name = agent_name
        self.task_desc = task_desc
        self.model_name = model_name
        self.is_running = True
        self._tool_count = 0
        self._start_time = time.time()
        self._is_finished = False
        self._is_expanded = False
        self._context_info = ""  # 上下文用量信息（如 token 数）
        self._delivery_status = ""
        self._status_text = ""
        self._warning = False

        self._last_row = True
        self._rotating_icon = _StateNode(self)
        self._success_label = None
        self._error_label = None
        self._setup_ui()

    @property
    def failed(self) -> bool:
        return self._error_label is not None

    @property
    def expanded(self) -> bool:
        return self._is_expanded

    def _build_row_qss(self) -> str:
        return f"""
            QFrame#AgentTaskRow, QFrame#AgentTaskHeader, QFrame#AgentTaskDetail {{
                background: transparent; border: none; border-radius: 6px;
            }}
            QFrame#AgentTaskHeader:hover {{ background: {Colors.HOVER_BG}; }}
            QLabel {{
                background: transparent; border: none; color: {Colors.TEXT_PRIMARY};
                {get_font_family_css()} font-size: {type_size(12)}px;
            }}
            QLabel#agentName {{ font-weight: 500; }}
            QLabel#agentDescLabel, QLabel#agentDescription {{
                color: {Colors.REALTIME_TEXT_SECONDARY};
            }}
            QLabel#agentStatusHint {{ color: {Colors.TEXT_MUTED}; font-size: {type_size(11)}px; }}
            QLabel#agentStatusHint[warning="true"] {{ color: {Colors.SYNTAX_ERROR}; }}
            QLabel#agentDetailLabel {{
                color: {Colors.REALTIME_TEXT_SECONDARY}; font-size: {type_size(10)}px;
            }}
            QLabel#agentDetailLabel[elapsed="true"] {{
                font-family: "{QFontDatabase.systemFont(QFontDatabase.FixedFont).family()}";
            }}
            QFrame#AgentTaskDetail QPushButton {{
                color: {Colors.TEXT_SECONDARY}; background: transparent;
                border: 1px solid {Colors.BORDER}; border-radius: 6px; padding: 3px 9px;
                {get_font_family_css()} font-size: {type_size(11)}px;
            }}
            QFrame#AgentTaskDetail QPushButton#stopTask {{ padding: 0; }}
            QFrame#AgentTaskDetail QPushButton:hover {{
                color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG};
            }}
            QFrame#AgentTaskDetail QPushButton:focus {{ border-color: {Colors.TEXT_ACCENT}; }}
        """

    def set_column(self, name_width: int, last: bool):
        if self.agent_label.minimumWidth() != name_width:
            self.agent_label.setFixedWidth(name_width)
        if self._last_row != last:
            self._last_row = last
            self.update()

    def paintEvent(self, a0):
        super().paintEvent(a0)
        # 贯穿展开区的引导线连接同层任务，在末项的节点处结束。
        p = QPainter(self)
        ink = qcolor_from_token(Colors.TEXT_PRIMARY)
        ink.setAlpha(35)
        p.setPen(QPen(ink, 1))
        center = self._header_widget.height() / 2
        p.drawLine(QPointF(22, 0), QPointF(22, center - 11))
        if not self._last_row:
            p.drawLine(QPointF(22, center + 11), QPointF(22, self.height()))

    def _setup_ui(self):
        self.setObjectName("AgentTaskRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        Colors.refresh()
        self.setStyleSheet(self._build_row_qss())
        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(0, 0, 0, 0)
        self._main_layout.setSpacing(0)

        self._header_widget = _TaskHeader(self)
        self._header_widget.setObjectName("AgentTaskHeader")
        self._header_widget.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header_widget.clicked.connect(self._toggle_expand)
        self._header_layout = header = QHBoxLayout(self._header_widget)
        header.setContentsMargins(13, 6, 10, 6)
        header.setSpacing(11)
        header.addWidget(self._rotating_icon)

        self.agent_label = _RowElidedLabel(self.agent_name, self._header_widget)
        self.agent_label.setObjectName("agentName")
        self.agent_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        header.addWidget(self.agent_label)

        self.desc_label = _RowElidedLabel(self.task_desc, self._header_widget, hint_width=320)
        self.desc_label.setObjectName("agentDescLabel")
        header.addWidget(self.desc_label, 2)
        self.status_label = _RowElidedLabel("", self._header_widget, hint_width=240)
        self.status_label.setObjectName("agentStatusHint")
        self.status_label.hide()
        header.addWidget(self.status_label, 1)

        self.time_label = QLabel("00:00", self._header_widget)
        self.time_label.setObjectName("agentDetailLabel")
        self.time_label.setProperty("elapsed", True)
        self.time_label.setToolTip("已用时间")
        self.time_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        header.addStretch()
        header.addWidget(self.time_label)

        self._expand_indicator = DisclosureButton(self._header_widget)
        self._expand_indicator.clicked.connect(self._toggle_expand)
        header.addWidget(self._expand_indicator)
        self._main_layout.addWidget(self._header_widget)

        self._detail_panel = QFrame(self)
        self._detail_panel.setObjectName("AgentTaskDetail")
        self._detail_panel.hide()
        self._setup_detail_panel()
        self._main_layout.addWidget(self._detail_panel)
        self._sync_disclosure()

    def _setup_detail_panel(self):
        self._detail_layout = detail = QVBoxLayout(self._detail_panel)
        detail.setContentsMargins(42, 0, 12, 10)
        detail.setSpacing(6)
        self._description = QLabel(self._detail_panel)
        self._description.setObjectName("agentDescription")
        self._description.setTextFormat(Qt.TextFormat.PlainText)
        self._description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._description.setCursor(Qt.CursorShape.IBeamCursor)
        self._description.setMinimumWidth(0)
        self._description.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.set_description(self.task_desc)
        detail.addWidget(self._description)

        self._footer = QHBoxLayout()
        self._footer.setSpacing(3)
        detail.addLayout(self._footer)

        def item(text):
            label = _RowElidedLabel(text, self._detail_panel, elide_mode=Qt.TextElideMode.ElideMiddle)
            label.setObjectName("agentDetailLabel")
            label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            self._footer.addWidget(label)
            return label

        self._stack_model = False
        self._model_label_detail = item(self.model_name or "未指定模型")
        self._ctx_label_detail = item("")
        self._ctx_label_detail.hide()
        self._tool_label_detail = item("")
        self.set_tool_count(0)
        self._footer.addStretch(1)

        self._actions = QWidget(self._detail_panel)
        self._enter_session_btn = QPushButton("进入会话", self._actions)
        self._enter_session_btn.clicked.connect(self._on_enter_session_clicked)
        self._stop_btn_detail = _StopButton(self._actions)
        self._stop_btn_detail.setObjectName("stopTask")
        self._stop_btn_detail.setToolTip("停止当前任务")
        self._stop_btn_detail.setAccessibleName("停止当前任务")
        self._stop_btn_detail.clicked.connect(self._on_stop_clicked)
        actions = QHBoxLayout(self._actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        for button in (self._enter_session_btn, self._stop_btn_detail):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setAutoDefault(False)
            actions.addWidget(button)
        self._stop_btn_detail.setFixedSize(28, 28)
        self._stack_actions = False
        self._footer.addWidget(self._actions)

    def _sync_disclosure(self):
        expanded = self.expanded
        action = "收起" if expanded else "展开"
        tip = f"{action}{self.agent_name}的任务详情"
        self._expand_indicator.setAccessibleName(tip)
        self._expand_indicator.setToolTip(tip)
        self._expand_indicator.set_progress(float(expanded))
        self._header_widget.setToolTip(tip)
        self._detail_panel.setVisible(expanded)
        self._sync_metrics()
        self.updateGeometry()
        self.update()

    def _toggle_expand(self):
        self.set_expanded(not self.expanded)

    def set_expanded(self, expanded: bool, *, notify: bool = True):
        if expanded == self.expanded:
            return
        self._is_expanded = expanded
        self._sync_disclosure()
        if notify:
            self.toggled.emit(self.task_id)

    def collapse(self):
        self.set_expanded(False)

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
        self.task_desc = desc
        self.desc_label.setText(desc)
        self._description.setText(desc)
        self._description.setVisible(bool(desc))
        self._description.setToolTip(desc)
        self._measured_width = None
        self._expand_indicator.setAccessibleDescription(desc)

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
        self._stop_btn_detail.show()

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

    def sizeHint(self):
        """只返回可见部分的高度：header + 展开后的详情面板"""
        h = self._header_widget.sizeHint().height()
        if self._is_expanded:
            h += self._detail_panel.sizeHint().height()
        return QSize(self._main_layout.sizeHint().width(), h)

    def _sync_metrics(self):
        # 普通阶段不挤占窄栏中的任务说明；重试提示优先，详情始终保留说明。
        unit = self.agent_label.fontMetrics().horizontalAdvance("字")
        compact = self.width() < 32 * unit
        show_desc = not self.expanded and not (compact and self._warning)
        self.desc_label.setVisible(show_desc)
        self.status_label.setVisible(bool(self._status_text) and (not compact or not show_desc))
        align = Qt.AlignmentFlag.AlignRight if show_desc else Qt.AlignmentFlag.AlignLeft
        self.status_label.setAlignment(Qt.Alignment(align) | Qt.AlignmentFlag.AlignVCenter)
        self.time_label.setVisible(self.width() > 19 * unit or self.expanded)

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self._sync_metrics()

    def measure_description(self, width: int):
        """按 Qt 的断行规则排两行，末行省略；避免长指令把操作按钮挤出视口。"""
        margins = self._detail_layout.contentsMargins()
        available = max(1, width - margins.left() - margins.right())
        if self._measured_width == available:
            return
        self._measured_width = available
        label = self._description
        label.ensurePolished()
        unit = label.fontMetrics().horizontalAdvance("字")
        stack_model = available < 21 * unit
        if self._stack_model != stack_model:
            self._stack_model = stack_model
            if stack_model:
                self._footer.removeWidget(self._model_label_detail)
                self._detail_layout.insertWidget(1, self._model_label_detail)
            else:
                self._detail_layout.removeWidget(self._model_label_detail)
                self._footer.insertWidget(0, self._model_label_detail)
            self.set_context_info(self._context_info)
        stacked = available < 27 * unit
        if stacked != self._stack_actions:
            self._stack_actions = stacked
            if stacked:
                self._footer.removeWidget(self._actions)
                self._detail_layout.addWidget(self._actions, 0, Qt.AlignmentFlag.AlignRight)
            else:
                self._detail_layout.removeWidget(self._actions)
                self._footer.addWidget(self._actions)
        text = self.task_desc
        if label.fontMetrics().horizontalAdvance(text) > available:
            layout = QTextLayout(text, label.font())
            option = QTextOption()
            option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(option)
            layout.beginLayout()
            line = layout.createLine()
            line.setLineWidth(available)
            layout.endLayout()
            # QTextLine 的长度按 UTF-16 计数，不能直接当 Python 字符下标。
            split = line.textLength() * 2
            raw = text.encode("utf-16-le")
            first = raw[:split].decode("utf-16-le").rstrip()
            rest = raw[split:].decode("utf-16-le").lstrip()
            text = first + "\n" + label.fontMetrics().elidedText(rest, Qt.TextElideMode.ElideRight, available)
        if label.text() != text:
            label.setText(text)

    def set_rotation_angle(self, angle: float):
        if self.is_running:
            self._rotating_icon.set_angle(angle)

    def set_model_name(self, model_name: str):
        """设置模型名称（运行时更新）"""
        self.model_name = model_name
        if self._model_label_detail:
            self._model_label_detail.setText(model_name or "未指定")

    def set_context_info(self, info: str):
        """设置上下文用量信息"""
        self._context_info = info
        self._ctx_label_detail.setText(info if self._stack_model or not info else f"·   {info}")
        self._ctx_label_detail.setToolTip(info)
        self._ctx_label_detail.setVisible(bool(info))
        self._sync_tool_label()

    def _update_status(self, text: str):
        self._status_text = text
        self._rotating_icon.setToolTip(text or "执行中")
        self.status_label.setText(text)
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
        self._update_status(self._delivery_status)
        self._rotating_icon.setVisible(False)

        # 隐藏详情面板中的停止按钮
        self._stop_btn_detail.hide()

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

    def increment_tool_count(self):
        self.set_tool_count(self._tool_count + 1)

    def set_tool_count(self, count: int):
        """直接设定工具调用次数（迁卡对齐用，不做增量）

        与 ``increment_tool_count`` 的区别：迁卡/补投影时同一个任务的累计次数要从
        桥里的记录一次写回，逐次 +1 会把历史计数重复累加。
        """
        self._tool_count = max(0, int(count))
        self._sync_tool_label()

    def _sync_tool_label(self):
        prefix = "" if self._stack_model and not self._context_info else "·   "
        self._tool_label_detail.setText(f"{prefix}{self._tool_count} 次调用")
        self._tool_label_detail.setToolTip(f"{self._tool_count} 次工具调用")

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
        self.setStyleSheet(self._build_row_qss())
        self._measured_width = None
        self._sync_metrics()
        self._rotating_icon.update()
        self._expand_indicator.update()
