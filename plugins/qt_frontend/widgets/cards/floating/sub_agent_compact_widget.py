# -*- coding: utf-8 -*-
"""
子智能体紧凑型悬浮框 - subagent_para 触发时自动弹出
类似 ToolFloatingWidget 的风格：每行一个子智能体，显示旋转图标 + agent名 + 任务描述
支持点击展开详情（状态、模型、上下文用量等），内容超最大高度时支持滚动
与 SubAgentFloatingWidget（详细日志面板）完全独立
"""

import time
from typing import Dict

from PyQt5.QtCore import QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPixmap, QPixmapCache
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ....qt.controls import ScrollArea
from ....qt.icon import IconWidget
from ....utils.design_tokens import CardStyles, Colors, readable_text_on
from ....utils.motion import LoopTimer
from ....utils.scroll_tuning import install_fast_wheel
from ...ui_helpers import _ThemedIconLabel
from ....utils.appearance import _is_current_theme_light, get_font_family_css, get_icon, get_unified_font
from ..card_container import CardContainer

# 卡片最大高度（超出时出现滚动条）
_MAX_CARD_HEIGHT = 320


class _RotatingIcon(QWidget):
    """用 QPainter 原地旋转 SVG，消除 QPixmap.transform 的 bounding-box 抖动"""

    def __init__(self, svg_path: str, size: int = 16, parent=None):
        super().__init__(parent)
        self._svg_path = svg_path
        self._renderer = QSvgRenderer(svg_path)
        # 仅共享内置静态 SVG。磁盘文件可能热替换，动画 SVG 也不能按角度复用。
        self._cacheable = svg_path.startswith(":/icons/") and self._renderer.isValid() and not self._renderer.animated()
        self._size = size
        self._angle = 0
        self._tint = None  # 浅色主题叠加色 (None=不叠加)
        self.setFixedSize(size, size)
        self._last_pixmap = QPixmap(size, size)
        self._last_pixmap.fill(Qt.transparent)

    def set_angle(self, degrees: float):
        self._angle = degrees
        self.update()
        self._redraw()

    def set_tint(self, color: str | None = None):
        """设置主题叠加色（用于浅色主题下加深图标）"""
        self._tint = color
        self._redraw()
        self.update()

    def _redraw(self):
        # 32° 步进每 45 帧循环一次。同一帧的所有任务行共用 Qt 有界缓存中的原尺寸像素。
        key = None
        if self._cacheable:
            key = f"drifox.task:{self._size}:{self._angle}:{self._tint}:{self._svg_path}"
            cached = QPixmapCache.find(key)
            if cached is not None:
                self._last_pixmap = cached
                return
        self._last_pixmap.fill(Qt.transparent)
        p = QPainter(self._last_pixmap)
        try:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            cx, cy = self._size / 2, self._size / 2
            p.translate(cx, cy)
            p.rotate(self._angle)
            p.translate(-cx, -cy)
            self._renderer.render(p, QRectF(0, 0, self._size, self._size))
        finally:
            p.end()
        # 浅色主题叠加：在 SVG 形状上叠加半透明黑色，使浅色图标在亮背景下可见
        if self._tint is not None:
            tp = QPainter(self._last_pixmap)
            try:
                tp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                tp.fillRect(self._last_pixmap.rect(), QColor(self._tint))
            finally:
                tp.end()
        if key is not None:
            QPixmapCache.insert(key, self._last_pixmap)

    def paintEvent(self, event):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._last_pixmap)
        p.end()


class _AgentTaskRow(QFrame):
    """单行子智能体任务 - 点击可展开显示详情"""

    toggled = pyqtSignal(str)  # task_id, 当展开/收起时发出
    enter_session_requested = pyqtSignal(str)  # task_id, 当用户点击"进入会话"时发出
    stop_requested = pyqtSignal(str)  # task_id, 当用户点击停止按钮时发出

    def __init__(self, task_id: str, agent_name: str, task_desc: str, model_name: str = "", parent=None):
        super().__init__(parent)
        self.task_id = task_id
        self.agent_name = agent_name
        self.task_desc = task_desc
        self.model_name = model_name
        self.is_running = True
        self._tool_count = 0
        self._start_time = time.time()
        self._is_finished = False
        self._is_expanded = False
        self._context_info = "—"  # 尚未收到上下文用量时的占位符

        # 旋转图标（浅色主题时叠加半透明黑色以适配亮背景）
        self._rotating_icon = _RotatingIcon(":/icons/执行中.svg", size=16, parent=self)
        if _is_current_theme_light():
            self._rotating_icon.set_tint("#88000000")
        # 成功后显示的静态图标（走 get_icon：浅色主题自动取 :/icons_light；
        # 硬编码 :/icons/成功.svg 是 #ffffff 描边，浅底上整片看不见）
        self._success_label = None

        # 折叠期间只记录数据。首次展开后保留控件及其信号连接。
        self._detail_panel = None
        self._detail_style_refreshed = False

        self._setup_ui()
        self.setCursor(Qt.PointingHandCursor)

    # ── UI 构建 ──────────────────────────────────────

    def _build_row_qss(self) -> str:
        """[PERF T35] Row 级聚合 QSS（构建与主题刷新两处共用）。

        原先 8 处独立 setStyleSheet（header/detail 容器透明 + 5 个 label
        文字色/背景）合并为一条；硬纪律：容器级一律 objectName 选择器。
        主题敏感的动态项（agent_label 标签底色、
        两个按钮）仍由各自 setStyleSheet 单控件重设。
        """
        return f"""
            #AgentTaskRow {{
                background: {Colors.HOVER_BG};
                border: none;
                border-radius: 6px;
            }}
            #AgentTaskRow:hover {{
                background: {Colors.HOVER_BG_STRONG};
            }}
            QFrame#AgentTaskHeader {{
                background: transparent;
                border: none;
            }}
            QFrame#AgentTaskDetail {{
                background: transparent;
                border: none;
            }}
            QLabel#agentRotatingIcon {{
                background: transparent;
                border: none;
            }}
            QLabel#agentDescLabel, QLabel#agentToolCountLabel, QLabel#agentTimeLabel {{
                color: {Colors.REALTIME_TEXT_SECONDARY};
                background: transparent;
            }}
            QLabel#agentTaskSuccessLabel {{
                background: transparent;
                border: none;
            }}
            QLabel#agentTaskErrorLabel {{
                font-size: 14px;
                background: transparent;
                border: none;
            }}
        """

    def _setup_ui(self):
        self.setObjectName("AgentTaskRow")
        # 自定义 QWidget 子类不设 WA_StyledBackground 时，QSS 的 background 一行
        # 都不绘制（见 CardStyles.floating 说明）；原先还写成 {{ 双花括号，
        # 非 f-string 下是字面量，选择器本身也不合法。两处一起修。
        self.setAttribute(Qt.WA_StyledBackground, True)
        Colors.refresh()
        self.setStyleSheet(self._build_row_qss())

        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(0, 0, 0, 0)
        self._main_layout.setSpacing(0)

        # ── 顶栏行 ──
        self._header_widget = QFrame(self)
        self._header_widget.setObjectName("AgentTaskHeader")
        self._header_widget.setStyleSheet("QFrame#AgentTaskHeader { background: transparent; border: none; }")
        header_layout = QHBoxLayout(self._header_widget)
        header_layout.setContentsMargins(3, 5, 6, 5)
        header_layout.setSpacing(6)

        # 【展开指示器 → 放到最前面】
        self._expand_indicator = IconWidget(get_icon("展开"), self._header_widget)
        self._expand_indicator.setFixedSize(14, 14)
        Colors.refresh()
        header_layout.addWidget(self._expand_indicator)

        # 旋转图标
        self._rotating_icon.setObjectName("agentRotatingIcon")
        self._rotating_icon.setFixedSize(16, 16)
        header_layout.addWidget(self._rotating_icon)

        # Agent 名称标签
        self.agent_label = QLabel(f" {self.agent_name} ", self._header_widget)
        self.agent_label.setFont(get_unified_font(9))
        Colors.refresh()
        self.agent_label.setStyleSheet(
            f"color: {Colors.REALTIME_ACCENT}; background-color: {Colors.REALTIME_TAG_BG}; "
            f"padding: 1px 4px; border-radius: 4px;"
        )
        header_layout.addWidget(self.agent_label)

        # 任务描述
        # 清洗描述：换行符替换为空格，截断过长文本
        desc = self.task_desc.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        self._full_desc = desc
        if len(desc) > 55:
            desc = desc[:55] + "..."
        self.desc_label = QLabel(desc, self._header_widget)
        self.desc_label.setObjectName("agentDescLabel")
        self.desc_label.setFont(get_unified_font(9))
        self.desc_label.setWordWrap(False)
        self.desc_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.desc_label.setMinimumWidth(20)
        header_layout.addWidget(self.desc_label, 1)

        # 工具调用次数
        self.tool_count_label = QLabel("🔧0", self._header_widget)
        self.tool_count_label.setObjectName("agentToolCountLabel")
        self.tool_count_label.setFont(get_unified_font(9))
        header_layout.addWidget(self.tool_count_label)

        # 耗时
        self.time_label = QLabel("⏱00:00", self._header_widget)
        self.time_label.setObjectName("agentTimeLabel")
        self.time_label.setFont(get_unified_font(9))
        header_layout.addWidget(self.time_label)

        self._main_layout.addWidget(self._header_widget)

    def _ensure_detail_panel(self) -> QFrame:
        """首次展开时按当前任务状态构建详情。"""
        if self._detail_panel is not None:
            return self._detail_panel
        self._detail_panel = QFrame(self)
        self._detail_panel.setObjectName("AgentTaskDetail")
        self._detail_panel.setStyleSheet("QFrame#AgentTaskDetail { background: transparent; border: none; }")
        self._detail_panel.setVisible(False)
        self._main_layout.addWidget(self._detail_panel)
        Colors.refresh()
        # 使用 2 列网格布局，每个格子内含 icon+label
        detail_layout = QGridLayout(self._detail_panel)
        detail_layout.setContentsMargins(28, 4, 8, 4)
        detail_layout.setSpacing(6)

        def _make_item(icon_name: str, text: str, text_color: str = None) -> tuple:
            """返回 (icon_widget, label_widget)"""
            icon = _ThemedIconLabel(icon_name, 14, self._detail_panel)
            label = QLabel(text, self._detail_panel)
            label.setFont(get_unified_font(8))
            c = text_color if text_color else f"{Colors.REALTIME_TEXT_SECONDARY}"
            # [PERF T35] 动态色（调用方可传 text_color）整表保留；默认色路径
            # 走 Row 级聚合 QSS 的 QLabel 文字色规则（此处仅当显式传色时才设）
            if text_color:
                label.setStyleSheet(f"color: {c}; background: transparent;")
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            return icon, label

        # Row 0: 🧠 模型      | 🔧 工具调用
        # Row 1: 📊 上下文    | ⏱ 耗时
        # Row 2: 🔗 进入会话  | ⏹ 停止

        mdl_icon, self._model_label_detail = _make_item("大模型", self.model_name or "未指定")
        detail_layout.addWidget(mdl_icon, 0, 0)
        detail_layout.addWidget(self._model_label_detail, 0, 1)

        tool_icon, self._tool_label_detail = _make_item("工具", f"{self._tool_count} 次调用")
        detail_layout.addWidget(tool_icon, 0, 2)
        detail_layout.addWidget(self._tool_label_detail, 0, 3)

        ctx_icon, self._ctx_label_detail = _make_item("上下文", self._context_info)
        detail_layout.addWidget(ctx_icon, 1, 0)
        detail_layout.addWidget(self._ctx_label_detail, 1, 1)

        elp_icon, self._elapsed_label_detail = _make_item("历史对话", self.time_label.text().removeprefix("⏱"))
        detail_layout.addWidget(elp_icon, 1, 2)
        detail_layout.addWidget(self._elapsed_label_detail, 1, 3)

        # 进入会话按钮
        self._enter_session_btn = QPushButton(get_icon("link"), "进入会话", self._detail_panel)
        self._enter_session_btn.setFont(get_unified_font(8))
        self._enter_session_btn.setFixedHeight(22)
        Colors.refresh()
        self._enter_session_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {Colors.REALTIME_ACCENT};
                color: {readable_text_on(Colors.REALTIME_ACCENT)};
                border: none;
                border-radius: 4px;
                padding: 0 8px;
                {get_font_family_css()}
            }}
            QPushButton:hover {{
                background-color: {Colors.REALTIME_ACCENT_WARM};
                color: {readable_text_on(Colors.REALTIME_ACCENT_WARM)};
            }}
            QPushButton:pressed {{
                background-color: {Colors.REALTIME_ACCENT};
            }}
        """)
        self._enter_session_btn.setCursor(Qt.PointingHandCursor)
        self._enter_session_btn.clicked.connect(self._on_enter_session_clicked)
        detail_layout.addWidget(self._enter_session_btn, 2, 0, 1, 2)

        # 停止按钮（运行中可见）
        self._stop_btn_detail = QPushButton(get_icon("窗体-最大化"), "停止", self._detail_panel)
        self._stop_btn_detail.setFont(get_unified_font(8))
        self._stop_btn_detail.setFixedHeight(22)
        Colors.refresh()
        self._stop_btn_detail.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {Colors.SYNTAX_ERROR};
                border: 1px solid {Colors.SYNTAX_ERROR};
                border-radius: 4px;
                padding: 0 8px;
                {get_font_family_css()}
            }}
            QPushButton:hover {{
                background-color: {Colors.SYNTAX_ERROR}33;
                color: {Colors.SYNTAX_ERROR};
            }}
            QPushButton:pressed {{
                background-color: {Colors.SYNTAX_ERROR}55;
            }}
        """)
        self._stop_btn_detail.setCursor(Qt.PointingHandCursor)
        self._stop_btn_detail.clicked.connect(self._on_stop_clicked)
        detail_layout.addWidget(self._stop_btn_detail, 2, 2, 1, 2)
        if self._is_finished:
            self._stop_btn_detail.hide()
        if self._detail_style_refreshed:
            self._refresh_detail_style()
        return self._detail_panel

    # ── 交互 ──────────────────────────────────────────

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._toggle_expand()
        super().mousePressEvent(event)

    def _toggle_expand(self):
        """切换展开/收起"""
        panel = self._ensure_detail_panel()
        self._is_expanded = not self._is_expanded
        panel.setVisible(self._is_expanded)
        self._expand_indicator.setIcon(get_icon("折叠" if self._is_expanded else "展开"))
        self.toggled.emit(self.task_id)

        # 通知父组件重新计算尺寸
        parent_widget = self.parentWidget()
        while parent_widget:
            if hasattr(parent_widget, "_on_row_toggled"):
                parent_widget._on_row_toggled()
                break
            parent_widget = parent_widget.parentWidget()

    def collapse(self):
        """收起详情"""
        if self._is_expanded and self._detail_panel is not None:
            self._is_expanded = False
            self._detail_panel.setVisible(False)
            self._expand_indicator.setIcon(get_icon("展开"))

    def _on_enter_session_clicked(self):
        """进入会话按钮点击 - 发出信号由父组件处理弹出"""
        self.enter_session_requested.emit(self.task_id)

    def _on_stop_clicked(self):
        """停止按钮点击 - 发出信号由父组件处理中止逻辑"""
        self.stop_requested.emit(self.task_id)

    # ── 公共方法 ──────────────────────────────────────

    def sizeHint(self):
        """只返回可见部分的高度：header + 展开后的详情面板"""
        h = self._header_widget.sizeHint().height()
        if self._is_expanded and self._detail_panel is not None:
            h += self._detail_panel.sizeHint().height()
        return QSize(self._main_layout.sizeHint().width(), h)

    def set_rotation_angle(self, angle: float):
        if self.is_running:
            self._rotating_icon.set_angle(angle)

    def set_model_name(self, model_name: str):
        """设置模型名称（运行时更新）"""
        self.model_name = model_name
        if self._detail_panel is not None:
            self._model_label_detail.setText(model_name or "未指定")

    def set_context_info(self, info: str):
        """设置上下文用量信息"""
        self._context_info = info
        if self._detail_panel is not None:
            self._ctx_label_detail.setText(info)

    def finish(self, success: bool = True):
        """标记任务完成（正常完成或中止）"""
        if self._is_finished:
            return
        self.is_running = False
        self._is_finished = True
        self.update_elapsed()
        self._rotating_icon.setVisible(False)

        # 隐藏详情面板中的停止按钮
        if hasattr(self, "_stop_btn_detail"):
            self._stop_btn_detail.setVisible(False)

        # 替换旋转图标为完成状态图标
        if success:
            self._success_label = QLabel(self._header_widget)
            self._success_label.setObjectName("agentTaskSuccessLabel")
            self._success_label.setFixedSize(16, 16)
            self._success_label.setPixmap(get_icon("成功").pixmap(16, 16))
            idx = self._header_widget.layout().indexOf(self._rotating_icon)
            self._header_widget.layout().removeWidget(self._rotating_icon)
            self._header_widget.layout().insertWidget(idx, self._success_label)
        else:
            self._error_label = _ThemedIconLabel("惊叹号", 16, self._header_widget)
            self._error_label.setObjectName("agentTaskErrorLabel")
            self._error_label.setFixedSize(16, 16)
            idx = self._header_widget.layout().indexOf(self._rotating_icon)
            self._header_widget.layout().removeWidget(self._rotating_icon)
            self._header_widget.layout().insertWidget(idx, self._error_label)

    def increment_tool_count(self):
        """工具调用次数 +1"""
        self.set_tool_count(self._tool_count + 1)

    def set_tool_count(self, count: int):
        self._tool_count = count
        self.tool_count_label.setText(f"🔧{count}")
        if self._detail_panel is not None:
            self._tool_label_detail.setText(f"{count} 次调用")

    def update_elapsed(self):
        """更新已用时间显示（每秒由父组件定时器驱动）"""
        if self._is_finished:
            return
        elapsed = int(time.time() - self._start_time)
        mins = elapsed // 60
        secs = elapsed % 60
        time_str = f"{mins:02d}:{secs:02d}"
        self.time_label.setText(f"⏱{time_str}")
        if self._detail_panel is not None:
            self._elapsed_label_detail.setText(time_str)

    # ── 样式刷新 ──────────────────────────────────────

    def refresh_row_style(self):
        """响应主题切换，刷新所有标签颜色"""
        Colors.refresh()
        # 更新旋转图标叠加色（浅色主题下加深图标）
        if self.is_running and hasattr(self, "_rotating_icon"):
            self._rotating_icon.set_tint("#88000000" if _is_current_theme_light() else None)
        elif self._success_label is not None:
            # 已成功：先前写入的 pixmap 不随主题变，重取一次
            self._success_label.setPixmap(get_icon("成功").pixmap(16, 16))
        # [PERF T35] 保留：动态项单控件重设（作用域限自身，不影响聚合表）；
        # Row 级聚合规则必须随主题重建 → 复用 _build_row_qss()。
        self.setStyleSheet(self._build_row_qss())
        self.agent_label.setStyleSheet(
            f"color: {Colors.REALTIME_ACCENT}; background-color: {Colors.REALTIME_TAG_BG}; "
            f"padding: 1px 4px; border-radius: 4px;"
        )
        self.desc_label.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        self.tool_count_label.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        self.time_label.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        self._expand_indicator.update()
        self._detail_style_refreshed = True
        if self._detail_panel is not None:
            self._refresh_detail_style()

    def _refresh_detail_style(self):
        self._model_label_detail.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        self._tool_label_detail.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        self._ctx_label_detail.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        self._elapsed_label_detail.setStyleSheet(f"color: {Colors.REALTIME_TEXT_SECONDARY}; background: transparent;")
        if hasattr(self, "_enter_session_btn"):
            self._enter_session_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {Colors.REALTIME_ACCENT};
                    color: {readable_text_on(Colors.REALTIME_ACCENT)};
                    border: none;
                    border-radius: 4px;
                    padding: 0 8px;
                    {get_font_family_css()}
                }}
                QPushButton:hover {{
                    background-color: {Colors.REALTIME_ACCENT_WARM};
                    color: {readable_text_on(Colors.REALTIME_ACCENT_WARM)};
                }}
                QPushButton:pressed {{
                    background-color: {Colors.REALTIME_ACCENT};
                }}
            """)
        if hasattr(self, "_stop_btn_detail"):
            self._stop_btn_detail.setStyleSheet(f"""
                QPushButton {{
                    background-color: transparent;
                    color: {Colors.SYNTAX_ERROR};
                    border: 1px solid {Colors.SYNTAX_ERROR};
                    border-radius: 4px;
                    padding: 0 8px;
                    {get_font_family_css()}
                }}
                QPushButton:hover {{
                    background-color: {Colors.SYNTAX_ERROR}33;
                    color: {Colors.SYNTAX_ERROR};
                }}
                QPushButton:pressed {{
                    background-color: {Colors.SYNTAX_ERROR}55;
                }}
            """)


class SubAgentCompactFloatingWidget(QWidget):
    """子智能体紧凑型悬浮框 - 自动弹出显示运行状态

    特性：
    - 内容自适应高度，最多撑到 _MAX_CARD_HEIGHT px，超出时滚动
    - 每行可点击展开详情（模型、状态、工具调用、上下文用量）
    - 每行详情中提供"进入会话"按钮，弹出对应子智能体会话窗口
    """

    closed = pyqtSignal()
    enter_session_requested = pyqtSignal(str, str)  # task_id, agent_name
    stop_subagent_requested = pyqtSignal(str)  # task_id, 用户点击停止按钮时发出

    def __init__(self, parent=None):
        super().__init__(parent)
        self._task_rows: Dict[str, _AgentTaskRow] = {}
        self._rotation_angle = 0
        self._has_running = False
        # 旋转 tick 与耗时刷新都走 LoopTimer：卡片不可见 / 系统「减少动态效果」
        # / 没有 running 行时跳过回调，避免空转。
        self._rotation_timer = LoopTimer(self, self._ROTATION_TICK_MS, self._update_all_rotations, gate=self._rotation_needed)
        self._batch_started: bool = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(2000)
        self._hide_timer.timeout.connect(self._auto_hide)

        self._time_timer = LoopTimer(self, 1000, self._update_all_times, gate=self._rotation_needed)

        self._reflow_deferred_guard = False  # 防止 deferred reflow 无限循环
        # 自定义 QWidget 子类必须显式开启，否则 _apply_style 写的背景/边框/圆角
        # 一行都不会绘制（内容直接裸浮在对话区上）。
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._setup_ui()

    # ── UI 初始化 ──────────────────────────────────────

    def _container_qss(self, alpha: int = 250, border: str | None = None) -> str:
        """[PERF T35] 容器表面 + 静态子控件聚合 QSS（单一构造点）。

        原先 5 处独立 setStyleSheet（header_icon / title / status / close_btn /
        scroll 容器）合并为容器级一条，附加在 CardStyles.floating 之后。
        硬纪律：容器级一律 objectName 选择器。
        ⚠️ 本函数的返回值必须由所有容器样式写入点共用（_apply_style /
        set_opacity）——setStyleSheet 是整体替换，遗漏一处会静默丢规则。
        """
        Colors.refresh()
        extra = f"""
            QLabel#subAgentHeaderIcon {{
                background: transparent;
                border: none;
            }}
            QLabel#subAgentTitleLabel {{
                color: {Colors.REALTIME_ACCENT};
                background: transparent;
            }}
            QLabel#subAgentStatusLabel {{
                color: {Colors.REALTIME_TEXT_SECONDARY};
                background: transparent;
            }}
            QPushButton#subAgentCloseBtn {{
                background-color: transparent;
                color: {Colors.TEXT_MUTED};
                border: none;
                {get_font_family_css()}
                font-size: 12px;
            }}
            QPushButton#subAgentCloseBtn:hover {{
                color: {Colors.TEXT_PRIMARY};
                background-color: {Colors.CONTENT_BG};
                border-radius: 3px;
            }}
            QScrollArea#subAgentScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollArea#subAgentScrollArea > QWidget > QWidget {{
                background: transparent;
            }}
            QScrollArea#subAgentScrollArea QScrollBar:vertical {{
                background: transparent;
                width: 4px;
                margin: 0;
            }}
            QScrollArea#subAgentScrollArea QScrollBar::handle:vertical {{
                background: {Colors.REALTIME_BORDER};
                border-radius: 2px;
                min-height: 20px;
            }}
            QScrollArea#subAgentScrollArea QScrollBar::handle:vertical:hover {{
                background: {Colors.REALTIME_ACCENT};
            }}
            QScrollArea#subAgentScrollArea QScrollBar::add-line:vertical,
            QScrollArea#subAgentScrollArea QScrollBar::sub-line:vertical {{
                height: 0;
            }}
            QScrollArea#subAgentScrollArea QScrollBar::add-page:vertical,
            QScrollArea#subAgentScrollArea QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            QWidget#subAgentScrollContent {{
                background: transparent;
            }}
        """
        return CardStyles.floating("SubAgentCompactFloatingWidget", alpha=alpha, border=border) + extra

    def _setup_ui(self):
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMaximumHeight(_MAX_CARD_HEIGHT)
        # 声明不参与容器展开/折叠动画：SubAgentCompactFloatingWidget 通过
        # setFixedHeight 自行管理高度，容器动画（200ms OutCubic）会抑制
        # 动画期间的 Resize 事件，导致批量 task 到达时卡片高度被锁死。
        # snap 模式确保容器直接跟随 fixedHeight，无动画，无抑制。
        self.setProperty("noContainerAnimation", True)
        # 高度严格跟随内容（L2 状态层契约，见 2026-09-12-bottom-card-layers-design）：
        # 批量任务行增删时容器同步收缩/展开。漏声明会让共存的 followContent 卡
        # （question / command）判定失效 → 容器走 30% 占比地板 → 卡片下方空白。
        self.setProperty(CardContainer.FOLLOW_CONTENT_PROP, True)
        Colors.refresh()
        self._apply_style(None)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 6, 12, 6)
        main_layout.setSpacing(2)

        # ── 顶部标题栏 ──
        header = QHBoxLayout()
        header.setSpacing(6)

        self.header_icon = QLabel(self)
        self.header_icon.setObjectName("subAgentHeaderIcon")
        self.header_icon.setFixedSize(18, 18)
        self._update_header_icon()
        header.addWidget(self.header_icon)

        self.title_label = QLabel("子代理", self)
        self.title_label.setObjectName("subAgentTitleLabel")
        self.title_label.setFont(get_unified_font(10, True))
        Colors.refresh()
        header.addWidget(self.title_label)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("subAgentStatusLabel")
        self.status_label.setFont(get_unified_font(9))
        header.addWidget(self.status_label)

        header.addStretch()

        self.close_btn = QPushButton(self)
        self.close_btn.setIcon(get_icon("关闭"))
        self.close_btn.setIconSize(QSize(12, 12))
        self.close_btn.setToolTip("关闭")
        self.close_btn.setObjectName("subAgentCloseBtn")
        self.close_btn.setFixedSize(20, 20)
        self.close_btn.clicked.connect(self._on_close)
        header.addWidget(self.close_btn)

        main_layout.addLayout(header)

        # ── 任务列表滚动容器 ──
        self._scroll_area = ScrollArea(self)
        self._scroll_area.setObjectName("subAgentScrollArea")
        self._scroll_area.setWidgetResizable(True)
        install_fast_wheel(self._scroll_area)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll_area.setFrameShape(QFrame.NoFrame)
        Colors.refresh()

        # 滚动区域内的内容容器（无 stretch）
        self._scroll_content = QWidget(self._scroll_area)
        self._scroll_content.setObjectName("subAgentScrollContent")
        self._body_layout = QVBoxLayout(self._scroll_content)
        self._body_layout.setContentsMargins(0, 0, 8, 0)
        self._body_layout.setSpacing(4)

        self._scroll_area.setWidget(self._scroll_content)
        main_layout.addWidget(self._scroll_area, 1)

        # 初始高度
        self._reflow()

    def _apply_style(self, running: bool = None):
        """更新卡片表面：底色/圆角走 CardStyles.floating，状态语义只落在边框上

        旧写法用 REALTIME_BG 作底 + 上圆角 8 / 下直角。浅色主题下 realtime_bg
        (#f5f5f5) 比承托它的容器底 (card_bg #ffffff) 还暗，边界几乎为零；而容器
        已给卡片留出 8px 内边距、卡片底部实际悬空，切直角反而割裂。
        现统一为四角同圆角，空闲态回落到主题中性边框。
        """
        Colors.refresh()
        if running:
            border_color = Colors.REALTIME_ACCENT_WARM
        elif running is False:
            border_color = Colors.REALTIME_SUCCESS
        else:
            border_color = None
        self.setStyleSheet(self._container_qss(border=border_color))

    def _update_header_icon(self):
        """更新头部图标为设置-subagent（主题感知，由 refresh_style 在主题切换时调用）"""
        pixmap = get_icon("设置-subagent").pixmap(18, 18)
        self.header_icon.setPixmap(pixmap)

    def refresh_style(self):
        """响应主题切换"""
        Colors.refresh()
        self._update_header_icon()
        # [PERF T35] title/status/scroll_area 的静态规则已并入容器聚合表
        # （_container_qss），此处不再逐个重设 —— 下行 _apply_style 会一并刷新。
        running = self._has_running
        self._apply_style(running if running else None)
        # 刷新每行样式
        for row in self._task_rows.values():
            row.refresh_row_style()

    def set_opacity(self, opacity: float):
        """淡出通道：底色按 opacity 降 alpha，其余表面参数与 _apply_style 同源"""
        Colors.refresh()
        alpha = max(1, int(opacity * 255))
        running = self._has_running
        border_color = Colors.REALTIME_ACCENT_WARM if running else Colors.REALTIME_SUCCESS
        self.setStyleSheet(self._container_qss(alpha=alpha, border=border_color))

    # ── 旋转动画 ──────────────────────────────────────

    # [PERF] 旋转指示器刷新间隔：30ms(≈33fps) → 80ms(12.5fps)。
    # 每 80ms 转动 32°，保持 400°/s。LoopTimer 在不可见时停止刷新。
    _ROTATION_TICK_MS = 80
    _ROTATION_STEP_DEG = 32

    def _rotation_needed(self) -> bool:
        """门控：只有存在 running 行时才需要旋转 / 刷新耗时"""
        return bool(getattr(self, "_has_running", False))

    def _start_rotation(self):
        if not self._rotation_timer.running:
            self._rotation_timer.start(self._ROTATION_TICK_MS)
        if not self._time_timer.running:
            self._time_timer.start(1000)

    def _stop_rotation(self):
        self._rotation_timer.stop()
        self._time_timer.stop()

    def _update_all_rotations(self):
        self._rotation_angle = (self._rotation_angle + self._ROTATION_STEP_DEG) % 360
        for row in self._task_rows.values():
            if row.is_running:
                row.set_rotation_angle(self._rotation_angle)

    def _update_all_times(self):
        """更新所有行的已用时间"""
        for row in self._task_rows.values():
            row.update_elapsed()

    # ── 任务管理 ──────────────────────────────────────

    def add_task(self, task_id: str, agent_name: str, task_description: str, model_name: str = ""):
        """添加一个新的子智能体任务行

        如果 task_id 已存在则跳过（保持已有的统计数据）。用于卡片关闭后重新打开时
        避免工具计数、运行时间等统计被重置。

        Args:
            task_id: 任务唯一标识
            agent_name: 子智能体名称
            task_description: 任务描述
            model_name: 使用的模型名称（可选）
        """
        # 如果任务已存在，仅更新模型名称并保持已有统计数据
        existing = self._task_rows.get(task_id)
        if existing is not None:
            if model_name:
                existing.set_model_name(model_name)
            self._has_running = True
            self._start_rotation()
            self._apply_style(True)
            self._update_status_text()
            self._reflow()
            return

        row = _AgentTaskRow(task_id, agent_name, task_description, model_name, self._scroll_content)
        row.toggled.connect(self._on_row_toggled)
        row.enter_session_requested.connect(self._on_enter_session_requested)
        row.stop_requested.connect(self._on_row_stop_requested)
        self._task_rows[task_id] = row
        self._body_layout.addWidget(row)

        # 从模型名推断上下文窗口信息
        ctx_info = self._resolve_context_info(model_name)
        if ctx_info:
            row.set_context_info(ctx_info)

        self._has_running = True
        self._start_rotation()
        self._apply_style(True)
        self._update_status_text()
        self._reflow()

    def _on_enter_session_requested(self, task_id: str):
        """处理进入会话请求 - 转发信号给主窗口"""
        row = self._task_rows.get(task_id)
        agent_name = row.agent_name if row else ""
        self.enter_session_requested.emit(task_id, agent_name)

    def _on_row_stop_requested(self, task_id: str):
        """处理行停止请求 - 转发给主窗口处理中止逻辑"""
        self.stop_subagent_requested.emit(task_id)

    @staticmethod
    def _resolve_context_info(model_name: str) -> str:
        """从模型名推断上下文窗口信息"""
        if not model_name:
            return ""
        try:
            from ....dependencies import model_metadata

            caps = model_metadata.get_model_capabilities(model_name)
            ctx_limit = caps.get("context_limit", 0) or caps.get("max_context_tokens", 0) or 0
            if ctx_limit:
                if ctx_limit >= 1000000:
                    return f"{ctx_limit // 1000000}M 上下文"
                elif ctx_limit >= 1000:
                    return f"{ctx_limit // 1000}K 上下文"
                else:
                    return f"{ctx_limit} 上下文"
        except Exception:
            pass
        # 从常见模型名推断
        name_lower = model_name.lower()
        if "128k" in name_lower or "claude-3" in name_lower:
            return "200K 上下文"
        if "gemini" in name_lower:
            return "1M 上下文"
        if "gpt-4" in name_lower or "gpt4" in name_lower:
            return "128K 上下文"
        return ""

    def sizeHint(self):
        """返回固定高度（若已设置），确保父容器读取的 sizeHint 与实际 fixedHeight 一致。

        背景：SubAgentCompactFloatingWidget 通过 setFixedHeight 控制自身高度，
        但其默认 sizeHint() 依赖内部 layout 计算结果。在布局尚未完成时（如批量
        添加任务后），layout 的 sizeHint 可能远小于 fixedHeight，导致父容器
        （BottomCardContainer）在 _do_expand 中将 maxHeight 设错，卡片被裁剪。
        resize 窗口时 layout 已稳定，sizeHint 返回正确值，所以"恢复正常"。

        覆写后：当 minHeight==maxHeight（即已调用 setFixedHeight），直接返回
        该高度作为 sizeHint，与固定高度保持一致。
        """
        min_h = self.minimumHeight()
        max_h = self.maximumHeight()
        if min_h > 0 and min_h == max_h:
            sh = super().sizeHint()
            return QSize(sh.width(), min_h)
        return super().sizeHint()

    def _on_row_toggled(self, task_id: str = ""):
        """行展开/收起时重新计算卡片高度"""
        self._reflow()

    def finish_task(self, task_id: str, success: bool = True):
        """标记任务完成"""
        row = self._task_rows.get(task_id)
        if not row:
            return
        row.finish(success)

        self._update_status_text()

        # 检查是否所有任务都完成
        all_done = all(not r.is_running for r in self._task_rows.values())
        if all_done:
            self._has_running = False
            self._stop_rotation()
            self._apply_style(False)
            self._start_hide_timer()
        self._reflow()

    def show_completed_task(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        model_name: str = "",
        tool_call_count: int = 0,
        elapsed_seconds: int = 0,
        context_usage: str = "",
    ):
        """显示一个已完成的任务（从历史数据加载，无旋转动画）

        Args:
            task_id: 任务ID
            agent_name: 智能体名称
            task_description: 任务描述
            model_name: 模型名（可选）
            tool_call_count: 工具调用次数
            elapsed_seconds: 已用秒数
            context_usage: 上下文用量文字（如 "12.5K tokens"）
        """
        if task_id in self._task_rows:
            return

        row = _AgentTaskRow(task_id, agent_name, task_description, model_name, self._scroll_content)
        row.toggled.connect(self._on_row_toggled)
        row.enter_session_requested.connect(self._on_enter_session_requested)
        self._task_rows[task_id] = row
        self._body_layout.addWidget(row)

        # 设置统计数据
        if tool_call_count > 0:
            row.set_tool_count(tool_call_count)
        # 设置已用时间（直接设置 label，因为 update_elapsed 在 _is_finished 后是空操作）
        if elapsed_seconds > 0:
            import time as _time

            row._start_time = _time.time() - elapsed_seconds
            mins = elapsed_seconds // 60
            secs = elapsed_seconds % 60
            time_str = f"{mins:02d}:{secs:02d}"
            row.time_label.setText(f"⏱{time_str}")

        # 设置模型名称（详情面板显示）
        if model_name:
            row.set_model_name(model_name)
        # 设置上下文用量
        if context_usage:
            row.set_context_info(context_usage)

        # 标记为已完成（替换旋转图标为对号，停止计时器更新）
        row.finish(success=True)

        # 确保卡片可见
        self.setVisible(True)
        self._update_status_text()
        self._reflow()

    def add_tool_call(self, task_id: str, tool_name: str, args: dict = None):
        """记录一次工具调用（更新对应行的工具计数）"""
        row = self._task_rows.get(task_id)
        if row:
            row.increment_tool_count()

    def remove_task(self, task_id: str):
        """移除指定任务行

        用于新批次开始时清理已完成的任务，同时保留运行中的任务统计数据。
        """
        row = self._task_rows.pop(task_id, None)
        if row is None:
            return
        self._body_layout.removeWidget(row)
        row.deleteLater()
        self._reflow()

    def set_task_context(self, task_id: str, info: str):
        """设置任务的上下文用量信息"""
        row = self._task_rows.get(task_id)
        if row:
            row.set_context_info(info)

    def clear(self):
        """清空所有任务"""
        self._stop_rotation()
        self._hide_timer.stop()

        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self._task_rows.clear()
        self._has_running = False
        self._rotation_angle = 0
        self._apply_style(None)
        self._update_status_text()
        self._reflow()
        self.setVisible(False)

    def _update_status_text(self):
        """更新状态文字"""
        running = sum(1 for r in self._task_rows.values() if r.is_running)
        total = len(self._task_rows)
        if running > 0:
            self.status_label.setText(f"{running} 个执行中 / {total} 个任务")
        elif total > 0:
            self.status_label.setText("全部完成")
        else:
            self.status_label.setText("")

    def _apply_height(self):
        """计算内容自然高度 + overhead 并设置 fixedHeight（不触发延迟重算）。

        供 _reflow 和 _reflow_after_layout 共用，_reflow_after_layout 通过此方法
        直接修正高度而不重新调度，打破旧版"无限延迟循环"。
        """
        # 计算内容自然高度（所有任务行的 sizeHint 之和 + 间距）
        # 注意：当 widget 未显示（隐藏状态）时，Qt 尚未处理子 widget 的布局，
        # sizeHint() 可能返回极小值（如 15-20px）。为确保卡片不会在首次显示时
        # 因 height 过小而被锁死在矮小尺寸，对每个未展开行强制最低 28px。
        _MIN_ROW_HEIGHT = 28
        content_height = 0
        for _, row in self._task_rows.items():
            sh = row.sizeHint()
            row_h = 0
            if sh.isValid():
                row_h = sh.height()
            if row_h < _MIN_ROW_HEIGHT:
                row_h = _MIN_ROW_HEIGHT
            content_height += row_h
        if len(self._task_rows) > 1:
            content_height += self._body_layout.spacing() * (len(self._task_rows) - 1)

        # 从实际 layout 动态计算 overhead（替代硬编码 38px）
        # header 的实际高度取决于字体渲染、DPI、status_label 内容等，写死 24px 会
        # 在 header 实际 > 24px 时让 scroll area 可用高度 < content_height，
        # 导致底部行被裁切隐藏（又因未达 _MAX_CARD_HEIGHT 而不出现滚动条）。
        margins = self.layout().contentsMargins()
        spacing = self.layout().spacing()
        header_item = self.layout().itemAt(0)  # QVBoxLayout 索引 0 是 header QHBoxLayout
        header_h = 24  # fallback（隐藏状态时 sizeHint 可能为 0）
        if header_item and header_item.layout():
            hint = header_item.layout().sizeHint()
            if hint.isValid() and hint.height() > 0:
                header_h = hint.height()
        overhead = margins.top() + header_h + spacing + margins.bottom()
        total_height = overhead + content_height

        if total_height > _MAX_CARD_HEIGHT:
            self.setFixedHeight(_MAX_CARD_HEIGHT)
        else:
            self.setFixedHeight(max(36, total_height))

        # 关键：强制内容 widget 的最小高度 = 内容自然高度。
        # widgetResizable=True 时 scroll area 将内容 widget 缩放到 viewport，
        # 若 viewport < 内容自然高度但 widget 的 sizeHint 未被 Qt 及时识别，
        # 滚动条不会出现，底部行被静默裁切。minimumHeight 是显式下限，
        # 确保溢出时 scroll area 必定出现滚动条。
        self._scroll_content.setMinimumHeight(max(content_height, 0))

        # 显式激活布局链，确保卡片 → scroll area → 内容 widget 各级都刷新
        self.layout().activate()
        self._scroll_area.updateGeometry()

        # 直接通知父容器（BottomCardContainer）重新展开。
        # noContainerAnimation 属性确保容器 snap 到目标高度（无动画），
        # 绕过 eventFilter→Resize→动画→抑制 的脆弱链条。
        parent = self.parent()
        if parent and hasattr(parent, "_schedule_expand"):
            parent._schedule_expand()

    def _reflow(self):
        """根据内容重新计算卡片高度，并调度一次延迟重算。

        策略：
        - 内容总高度 <= _MAX_CARD_HEIGHT → 卡片固定为内容高度（无滚动）
        - 内容总高度 > _MAX_CARD_HEIGHT → 卡片固定为最大高度（出现滚动条）

        widgetResizable=True 时内容 widget 由 scroll area 自动缩放，
        任务行自然高度小于视口则无滚动条，大于视口则出现滚动条。

        延迟重算：_reflow 首次调用时可能 sizeHint 不可靠（widget 未显示或
        Qt 布局未完成），通过 _reflow_after_layout 在下一轮事件循环中修正。
        _apply_height (由 _reflow_after_layout 调用) 不再重新调度，打破循环。
        """
        self._apply_height()

        # ⚡ 调度一次延迟重算：_reflow_after_layout 通过 _apply_height 修正高度，
        # 不重新调度，因此整体只执行一次"立即 + 一次延迟"。
        if not self._reflow_deferred_guard:
            self._reflow_deferred_guard = True
            QTimer.singleShot(0, self._reflow_after_layout)

    # ── 显示/隐藏 ──────────────────────────────────────

    def _start_hide_timer(self):
        """所有任务完成后，延迟自动隐藏"""
        self._hide_timer.start()

    def _auto_hide(self):
        """自动隐藏"""
        self.setVisible(False)
        self.closed.emit()

    def _reflow_after_layout(self):
        """延迟重算：由 _reflow 或 showEvent 调度，在 Qt 事件循环处理完布局后执行。

        guard 在此重置，允许后续高度变化（如 finish_task）再次调度延迟重算。
        noContainerAnimation 属性确保容器 snap 到正确高度（无动画），
        因此无需额外的延迟修正。
        """
        self._reflow_deferred_guard = False
        self._apply_height()

    def _on_close(self):
        """手动关闭"""
        self._hide_timer.stop()
        self.setVisible(False)
        self.closed.emit()

    def showEvent(self, event):
        super().showEvent(event)
        if self._has_running and not self._rotation_timer.running:
            self._start_rotation()
        # widget 变为可见后，子 widget 布局才被 Qt 真正处理，
        # 调度延迟重算以纠正之前隐藏状态下计算的过小高度
        if not self._reflow_deferred_guard:
            self._reflow_deferred_guard = True
            QTimer.singleShot(0, self._reflow_after_layout)
