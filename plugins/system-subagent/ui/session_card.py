# -*- coding: utf-8 -*-
"""子智能体会话卡（插件侧实现，右侧工作台）

原 ``plugins/qt_frontend/widgets/cards/settings/sub_agent_session_card.py``：自系统的 TOP 覆盖层
迁到插件浮动卡槽位（右侧工作台），展示单个子智能体
的完整运行日志（运行中按 logs_provider 轮询刷新）。

宿主差异点：
- 关闭走 ``closed`` 信号 → 注册表隐藏卡片（不再由 GlobalCardController 接管）；
- 数据由 ``SubAgentSessionService.show()`` 灌入（主程序经服务门面调用）；
- ``BaseSettingsCard`` 仍复用宿主 UI 基类（标题栏 + 内容区布局），不重造外壳。
"""

import importlib
import time
from collections import Counter
from typing import Any, Callable, Dict, List, Optional

from drifox_zero.sdk import (
    BaseSettingsCard,
    Colors,
    ComboBox,
    ElidedLabel,
    HoverMotion,
    LineEdit,
    PrimaryPushButton,
    WebView,
    get_font_family_css,
    get_icon,
    install_fast_wheel,
    is_light_theme,
    qcolor_from_token,
    scale_font_size,
    use,
)
from loguru import logger
from PyQt5.QtCore import QPointF, Qt, QTimer
from PyQt5.QtGui import QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListView,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

extensions_capabilities = use("service.extension_host:capabilities")
ui_window_services = use("service.qt_frontend:window_services")

try:
    from .session_render import (
        RENDER_CSS,
        highlight_css,
        render_js_literal,
        render_log_block,
    )
except ImportError:  # pragma: no cover - 测试按单文件加载本模块
    from drifox_zero.sdk import RenderCtx, get_pygments_css, render_message, theme_manager

    def _log_to_block(log_type, content, log):
        if log_type == "ai_response":
            return {"type": "text", "text": str(content or "")}
        if log_type == "thinking":
            return {"type": "reasoning", "content": str(content or "")}
        if log_type in ("tool_call", "tool_result", "tool_error"):
            name = str(content or "工具")
            if log_type == "tool_call":
                return {
                    "type": "tool_result",
                    "name": name,
                    "arguments": log.get("args") or {},
                    "result": "",
                    "success": True,
                }
            return {
                "type": "tool_result",
                "name": name,
                "arguments": {},
                "result": str(log.get("result", "") or content or ""),
                "success": bool(log.get("success", True)) and log_type != "tool_error",
            }
        return None

    def render_log_block(log_type, content, log):
        block = _log_to_block(log_type, content, log)
        if block is None:
            return "", False
        res = render_message([block], RenderCtx(streaming=False, compact=False))
        return "".join(it.html for it in (*res.content, *res.tool)), True

    def highlight_css():
        try:
            return get_pygments_css("friendly" if theme_manager.is_light_theme() else "dracula")
        except Exception:
            return ""

    def render_js_literal():
        import json

        return json.dumps("""
(function() {
    'use strict';
    document.addEventListener('click', function(e) {
        var summary = e.target.closest && e.target.closest('.cm-collapsible__summary');
        if (summary) {
            var block = summary.closest('.cm-collapsible');
            if (block) {
                var expanded = block.getAttribute('data-expanded') !== 'true';
                block.setAttribute('data-expanded', String(expanded));
                summary.setAttribute('aria-expanded', String(expanded));
            }
        }
        var copyBtn = e.target.closest && e.target.closest('.code-btn[data-copy]');
        if (copyBtn && navigator.clipboard) {
            try {
                navigator.clipboard.writeText(decodeURIComponent(escape(atob(copyBtn.getAttribute('data-copy')))));
            } catch (_) {}
        }
    });
})();
""")

    RENDER_CSS = ""

# 日志类型到图标名的映射（统一使用 设置-subagent.svg）
LOG_ICON_NAMES = {
    "progress": "设置-subagent",
    "thinking": "设置-subagent",
    "ai_response": "设置-subagent",
    "tool_call": "设置-subagent",
    "tool_result": "设置-subagent",
    "tool_error": "设置-subagent",
    "finish": "设置-subagent",
}


def _get_subagent_icon_html(icon_name: str = "设置-subagent", size: int = 18) -> str:
    """生成子智能体图标的 HTML <img> 标签（主题感知，内联 data URI）

    不能写 ``qrc:`` 路径：Servo 宿主取不到该 scheme 的图（naturalWidth=0），
    QtWebEngine 也按 CORS 拦截，页面上只剩破图占位。读不到资源时返回空串。
    """
    try:
        from drifox_zero.sdk import qrc_icon_data_uri

        uri = qrc_icon_data_uri(icon_name)
    except Exception:
        uri = ""
    if not uri:
        return ""
    return f'<img src="{uri}" style="width:{size}px;height:{size}px;vertical-align:middle;" />'


LOG_COLORS = {
    "progress": "#9C27B0",
    "thinking": "#FF9800",
    "ai_response": "#4CAF50",
    "tool_call": "#2196F3",
    "tool_result": "#4CAF50",
    "tool_error": "#F44336",
    "finish": "#607D8B",
}

LOG_TYPE_LABELS = {
    "progress": "进度",
    "thinking": "思考",
    "ai_response": "AI 回复",
    "tool_call": "工具调用",
    "tool_result": "工具结果",
    "tool_error": "工具错误",
    "finish": "完成",
}


# 终态里属于「失败」的 DB status
_ACTIVE_STATUSES = {"running", "paused", "stopping"}
_STATUS_LABELS = {
    "running": "执行中",
    "finished": "已完成",
    "paused": "已暂停",
    "stopping": "正在停止",
    "cancelled": "已停止",
    "error": "执行失败",
    "interrupted": "已中断，可恢复",
    "stalled": "已超时",
}
_FAILED_STATUSES = frozenset({"error", "failed", "cancelled", "stalled", "timeout"})

# 历史数据兼容：旧版 worker 把执行异常降级成结果字符串（result="执行出错: xxx"），
# DB 状态仍是 finished、error 为空，只靠状态判不出来，必须看正文前缀。
_FAILED_RESULT_PREFIXES = ("执行出错:", "执行失败:", "SubAgent execution error:")
# 与主会话 chat_area_module.install_chat_scrolling 对齐：相邻两格重叠推进，首帧立即响应。
_SESSION_WHEEL_SMOOTH_MS = 160
_SESSION_STICK_RECOVER_PX = 32
_LOG_EVENT_TYPES = frozenset(
    {"progress", "thinking", "ai_response", "tool_call", "tool_result", "tool_error", "finish"}
)


def _result_is_failure(result: Any, error: Any, status: str = "") -> bool:
    """结果区是否按失败渲染：error 非空 / 终态为失败 / 正文是历史错误字符串。"""
    if str(error or "").strip():
        return True
    if str(status or "").strip().lower() in _FAILED_STATUSES:
        return True
    return str(result or "").lstrip().startswith(_FAILED_RESULT_PREFIXES)


def _runtime_hint(session_id, task_id):
    """只在用户打开子任务卡时按本轮任务查询，历史记录和临时会话没有额外依赖。"""
    if session_id and task_id:
        try:
            from collections.abc import Mapping

            from drifox_zero.sdk import pool_for

            key = "service.fox-runtime:hooks"
            pool = pool_for(surface="ui") if callable(pool_for) else None
            if isinstance(pool, Mapping) and key in pool and (row := pool[key](session_id, task_id=task_id)):
                events = " → ".join(item["event"] for item in row["events"][-8:])
                return f"Fox · {row['steps']} 步\n{events}"
        except Exception:
            pass
    return ""


def _current_facade():
    """取当前活跃窗口的子智能体门面与当前会话 id（插件未加载返回 (None, "")）。"""
    try:


        mw = extensions_capabilities.active_main_widget()
        if mw is None:
            return None, ""
        window_id = str(getattr(mw, "_window_id", "") or "")
        facade = ui_window_services.get_window_services().get("subagent", window_id)
        return facade, facade.current_session_id() if facade else ""
    except Exception:  # noqa: BLE001 - 无窗口/插件缺失按不可恢复处理
        return None, ""


class _ThreadActionBox(ComboBox):
    """保留原生键盘选择与动作数据，外观跟随主输入栏。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._hover = HoverMotion(self)
        self.setView(QListView(self))
        popup = self.view().window()
        if popup.windowType() == Qt.Popup:
            popup.setAttribute(Qt.WA_TranslucentBackground)
        self.currentTextChanged.connect(self._fit_label)

    def _fit_label(self):
        self.setFixedWidth(max(72, self.fontMetrics().horizontalAdvance(self.currentText()) + 40))

    def refresh_style(self, surface):
        size = scale_font_size(12)
        self.setFixedHeight(max(30, size + 12))
        self.setStyleSheet(f"""
            QComboBox {{ combobox-popup: 0; color: {Colors.TEXT_PRIMARY}; font-size: {size}px;
                background: {Colors.HOVER_BG}; border: 1px solid {Colors.BORDER};
                border-radius: 9px; padding: 0 24px 0 11px; }}
            QComboBox:hover {{ background: {Colors.HOVER_BG_STRONG}; border-color: {Colors.TEXT_MUTED}; }}
            QComboBox:focus, QComboBox:on {{ border-color: {Colors.TEXT_ACCENT}; }}
            QComboBox::drop-down {{ width: 0; border: none; }}
            QComboBox::down-arrow {{ image: none; }}
            QListView {{ color: {Colors.TEXT_PRIMARY}; background: {surface}; outline: none;
                border: 1px solid {Colors.BORDER}; border-radius: 10px; padding: 4px; font-size: {size}px; }}
            QListView::item {{ height: {max(30, size + 14)}px; padding: 0 10px; border-radius: 6px; }}
            QListView::item:selected {{ background: {Colors.HOVER_BG_STRONG}; color: {Colors.TEXT_ACCENT}; }}
        """)
        width = max(self.fontMetrics().horizontalAdvance(self.itemText(i)) for i in range(self.count()))
        self.view().setMinimumWidth(max(136, width + 48))
        self._fit_label()

    def paintEvent(self, event):
        super().paintEvent(event)
        opened = self.view().isVisible()
        x, y = self.width() - 14, self.height() / 2 + self._hover.progress
        dy = -1.75 if opened else 1.75
        ink = Colors.TEXT_ACCENT if opened or self.underMouse() else Colors.REALTIME_TEXT_SECONDARY
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(qcolor_from_token(ink), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(QPolygonF([QPointF(x - 3.5, y - dy), QPointF(x, y + dy), QPointF(x + 3.5, y - dy)]))


class SubAgentSessionCard(BaseSettingsCard):
    """内嵌子智能体会话卡片 - 消息滚动区和底部操作框"""

    def __init__(self, parent=None):
        super().__init__("子代理会话", "", parent=parent)
        # 标题图标改用 subagent 图形图标（设置-subagent.svg），不用 emoji
        _icon_label = QLabel()
        _icon_label.setPixmap(get_icon("设置-subagent").pixmap(20, 20))
        self.set_icon_widget(_icon_label)
        self.setMinimumHeight(200)
        self.set_height_mode("proportional")

        self._task_id = ""
        self._agent_name = ""
        self._logs: List[Dict[str, Any]] = []
        self._summary: Dict[str, Any] = {}
        self._logs_provider: Optional[Callable[[], Dict]] = None
        self._bound_session_id = ""
        self._thread_id = ""
        self._draft_action = "send"
        self._drafts: dict[tuple[str, str, str], tuple[str, str]] = {}
        self._last_log_count = 0
        self._result_appended = False
        # 当前页面是空态页（无日志内容）：
        # 后续日志到齐只能全量重建（增量路径在空态页上无目标容器）。
        self._empty_page = False
        self._poll_timer: Optional[QTimer] = None
        # 懒创建：构造不建 WebView（隐藏互斥后硬释放，renderer 是进程级开销）
        self._web_view: Optional[WebView] = None
        self._message_card = None
        # 贴底跟随状态：只由「真实用户输入窗口内的 valueChanged」改判，程序置底不会改变它。
        # away 状态机照搬主会话 scroll_follow_mixin，彻底防「被判离底后又误判回来拽底」。
        self._away_from_bottom = False
        self._dragging_bar = False
        self._user_scroll_input_until = 0.0
        self._pending_follow_new_gen = 0

        self._setup_ui()
        self._setup_session_scroll()

    @property
    def chat_scroll_area(self):
        """暴露给内嵌 MessageCard / CodeWebViewer 定位外层滚动容器。

        内嵌正文的归属裁决固定沿 ``_parent.chat_scroll_area`` 找外层。不暴露此别名时，
        正文上的滚轮无法交给本卡已装接管器的滚动区，只能冒泡被 Qt 原始 ``wheelEvent``
        一格一格瞬移或落进 Servo 内层裁剪框。
        """
        return self.scroll_area

    def _setup_session_scroll(self) -> None:
        """把 SystemCardFrame 默认的瞬跳滚轮调整为主会话平滑曲线，并接上输入感知。"""
        area = self.scroll_area
        bar = area.verticalScrollBar()
        tuning = self._scroll_tuning_module()
        install_fast_wheel(area)  # 幂等；确保 _FastWheelFilter 装在外层 viewport 上
        flt = area.__dict__.get(getattr(tuning, "_INSTALLED_ATTR", "_drifox_fast_wheel_filter"), None)
        if flt is not None:
            flt._smooth_ms = _SESSION_WHEEL_SMOOTH_MS
            flt._immediate_frame = True
        hook = getattr(tuning, "set_wheel_input_hook", None)
        if callable(hook):
            # 同时覆盖 viewport 过滤器路径与 viewer / MessageCard 转交 scroll_wheel_to 路径。
            hook(area, self._mark_user_scroll_input)
        bar.actionTriggered.connect(self._on_scrollbar_action_triggered)
        bar.sliderPressed.connect(self._on_slider_pressed)
        bar.sliderReleased.connect(self._on_slider_released)
        bar.valueChanged.connect(self._on_bar_value_changed)

    def _mark_user_scroll_input(self) -> None:
        """登记一次真实滚轮输入，为该窗口内发生的 valueChanged 盖上「用户意图」标记。"""
        self._user_scroll_input_until = time.monotonic() + 0.6

    def _on_slider_pressed(self) -> None:
        self._dragging_bar = True
        self._user_scroll_input_until = time.monotonic() + 0.6

    def _on_slider_released(self) -> None:
        self._dragging_bar = False
        self._user_scroll_input_until = time.monotonic() + 0.6
        self._on_bar_value_changed(self.scroll_area.verticalScrollBar().value())

    def _on_scrollbar_action_triggered(self, _action: int) -> None:
        # 程序 setValue 不触发 actionTriggered，保留这条可覆盖键盘翻页 / 点滑槽等输入。
        self._user_scroll_input_until = time.monotonic() + 0.6

    def _on_bar_value_changed(self, value: int) -> None:
        try:
            recent_user_input = time.monotonic() < self._user_scroll_input_until or self._dragging_bar
            # away 判据既看用户窗口内的落点，也在「程序滚底落底」时落底自愈（与老主会话一致）。
            bar = self.scroll_area.verticalScrollBar()
            if bar.maximum() - value <= _SESSION_STICK_RECOVER_PX:
                self._away_from_bottom = False
            elif recent_user_input:
                self._away_from_bottom = True
                self._invalidate_pending_follow_scroll()
        except RuntimeError:
            pass

    def _invalidate_pending_follow_scroll(self) -> None:
        self._pending_follow_new_gen += 1

    def _can_scroll_with_latest(self) -> bool:
        """轮询更新完成后，是否允许把视口拉到底部。"""
        if self._dragging_bar or self._away_from_bottom:
            return False
        try:
            bar = self.scroll_area.verticalScrollBar()
            # 即便标志尚未置 away（比如还没离开容差带），只要正处于用户滚轮推进中就不抢
            if bar.value() < bar.maximum() and time.monotonic() < self._user_scroll_input_until:
                return False
        except RuntimeError:
            pass
        return True

    def _setup_ui(self):
        """初始化内容区：摘要信息栏 + 日志内容 WebView"""
        Colors.refresh()
        # 短日志也从顶部开始排列。
        self.scroll_area.setAlignment(Qt.AlignTop)

        # 主会话下沿留白为面板 6px 加输入区 10px，工作台外框已经留出 3px。
        self.layout().setContentsMargins(10, 8, 10, 13)
        self._header_layout.setContentsMargins(5, 0, 0, 0)
        self._header_layout.setSpacing(8)
        self.title_label.setMinimumWidth(1)
        self.content_layout.setAlignment(Qt.AlignTop)
        self._no_task = QLabel(
            "还没有选中子代理任务\n\n在对话中请助手派发子任务，再点击回复下方的任务行，就能查看进度和会话记录。",
            self.content_widget,
        )
        self._no_task.setWordWrap(True)
        self._no_task.setAlignment(Qt.AlignCenter)
        self._no_task.setMinimumWidth(1)
        self.content_layout.addWidget(self._no_task)
        self._summary_bar = self._build_summary_bar()
        self.layout().insertWidget(self.layout().indexOf(self.scroll_area), self._summary_bar)
        self._assignment = QFrame(self.content_widget)
        self._assignment.setObjectName("assignment")
        assignment = QHBoxLayout(self._assignment)
        assignment.setContentsMargins(10, 7, 8, 7)
        self._brief = ElidedLabel("", self._assignment, elide_mode=Qt.ElideRight)
        self._brief.setTextFormat(Qt.PlainText)
        self._full_task = QLabel(self._assignment)
        self._full_task.setTextFormat(Qt.PlainText)
        self._full_task.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._full_task.setWordWrap(True)
        self._full_task.setMinimumWidth(1)
        self._full_task.hide()
        self._read_task = QPushButton("全文", self._assignment)
        self._read_task.setCheckable(True)
        self._read_task.setCursor(Qt.PointingHandCursor)
        self._read_task.toggled.connect(self._show_full_task)
        assignment.addWidget(self._brief, 1)
        assignment.addWidget(self._full_task, 1)
        assignment.addWidget(self._read_task, 0, Qt.AlignTop)
        self._assignment.hide()
        self.content_layout.addWidget(self._assignment)

        # 操作区与消息滚动区平级，行数、滚动、切换动作均不会挪动底边。
        self._thread_controls = QFrame(self)
        self._thread_controls.setObjectName("threadComposer")
        self._thread_controls.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        composer = QVBoxLayout(self._thread_controls)
        composer.setContentsMargins(10, 7, 10, 9)
        composer.setSpacing(7)
        layout = QHBoxLayout()
        layout.setSpacing(8)
        self._action = _ThreadActionBox(self._thread_controls)
        for label, action in (
            ("追问", "send"),
            ("答复问题", "answer"),
            ("从此轮分叉", "fork"),
            ("暂停", "pause"),
            ("恢复", "resume"),
            ("停止", "stop"),
            ("重试", "retry"),
        ):
            self._action.addItem(label, userData=action)
        self._message = LineEdit(self._thread_controls)
        self._message.setPlaceholderText("给子代理的消息")
        self._action.currentIndexChanged.connect(self._update_input)
        self._message.returnPressed.connect(self._control_thread)
        apply_button = PrimaryPushButton("执行", self._thread_controls)
        self._apply_button = apply_button
        apply_button.clicked.connect(self._control_thread)
        self._message.setAccessibleName("给子代理的消息")
        self._action.setAccessibleName("子代理操作")
        apply_button.setFixedSize(58, 31)
        self._message.setMinimumWidth(0)
        composer.addWidget(self._message)
        composer.addStretch()
        composer.addLayout(layout)
        layout.addWidget(self._action)
        layout.addStretch()
        layout.addWidget(apply_button)
        self._thread_feedback = QLabel()
        self._thread_feedback.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._thread_feedback.setWordWrap(True)
        self._thread_feedback.setTextFormat(Qt.PlainText)
        self.layout().addWidget(self._thread_feedback)
        self.layout().addWidget(self._thread_controls)
        self._style_session()
        self._thread_controls.hide()
        self._thread_feedback.hide()

        # ── 日志内容 WebView：懒创建（首次 load 时 _ensure_web_view）──

    def _show_full_task(self, expanded):
        self._read_task.setText("收起" if expanded else "全文")
        self._brief.setVisible(not expanded)
        self._full_task.setVisible(expanded)

    def _update_input(self):
        action = self._action.currentData()
        editable = action in {"send", "fork", "answer"}
        if editable:
            self._draft_action = action
        self._message.setEnabled(editable)
        self._message.setPlaceholderText(
            {
                "send": "给子代理的消息",
                "fork": "从当前轮次开始新分支",
                "answer": "输入答复，执行时选择问题",
            }.get(action, f"对当前子代理执行「{self._action.currentText()}」")
        )

    def _control_thread(self):
        facade, session_id = _current_facade()
        action = self._action.currentData()
        try:
            if not facade or session_id != self._bound_session_id:
                raise ValueError("请在该任务所属的会话中操作")
            message = self._message.text().strip() if self._message.isEnabled() else ""
            extra = {} if action == "send" else {"turn_id": self._task_id}
            if action == "answer":
                status = facade.control_thread(session_id, "status", self._thread_id, turn_id=self._task_id)
                questions = status["questions"]
                if not questions:
                    raise ValueError("这一轮没有待答复的问题")
                labels = [f"{index}. {q['body']}" for index, q in enumerate(questions, 1)]
                selected, ok = QInputDialog.getItem(self, "答复子代理", "选择要回答的问题", labels, 0, False)
                if not ok:
                    return
                extra["question_id"] = questions[labels.index(selected)]["event_id"]
                action = "send"
            response = facade.control_thread(session_id, action, self._thread_id, message=message, **extra)
            # show_session 可能同步切换到下一轮；先清除已投递内容，避免它被存回旧草稿。
            if message:
                self._message.clear()
            if response.get("task_ids"):
                facade.show_session(response["turn_id"], self._agent_name)
                feedback = ""
            else:
                feedback = {"running": "已恢复", "paused": "已请求暂停", "stopping": "正在停止"}.get(
                    response.get("status"), "消息已送入子线程" if response.get("queued") else "操作已完成"
                )
            if response.get("resume_error"):
                feedback = "答复已保存。恢复失败：" + response["resume_error"]
        except (ValueError, TypeError, RuntimeError) as exc:
            feedback = str(exc)
        self._thread_feedback.setText(feedback)
        self._thread_feedback.setVisible(bool(feedback))

    def _ensure_web_view(self):
        """懒创建正常会话消息卡片（幂等）：首次 load 时建，隐藏时释放。"""
        if self._message_card is not None:
            return
        from drifox_zero.sdk import MessageCard

        self._message_card = MessageCard(
            role="assistant",
            model_name=self._agent_name or "",
            parent=self.content_widget,
            animate_entry=False,
            chat_host=self,
            show_footer=False,
        )
        self._message_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._message_card.hide()
        # 让消息卡片按正文自然高度参与外层滚动。加入 stretch 会把卡片拉满
        # 整个视口，MessageCard 的正文 viewer 只有自然高度时就会垂直居中，
        # 产生截图中顶部的大段空白。
        self.content_layout.addWidget(self._message_card, 0, Qt.AlignTop)
        # 兼容旧字段。实际正文由 MessageCard 自己管理 viewer 生命周期。
        self._web_view = self._message_card  # type: ignore[assignment]

    def _logs_to_message_blocks(self) -> List[Dict[str, Any]]:
        """把子智能体日志转换为正常 MessageCard 的内容块。

        tool_call 与随后的 tool_result 合并成一个工具块：分开渲染会让每次
        工具调用多出一个无参数的空框（inline 工具预览为空）。
        """
        blocks: List[Dict[str, Any]] = []
        pending_tool: Optional[Dict[str, Any]] = None

        def flush_pending() -> None:
            nonlocal pending_tool
            if pending_tool is not None:
                blocks.append(pending_tool)
                pending_tool = None

        result_index = None
        current_turn = ""
        for log in self._logs:
            log_type = str(log.get("type", "progress") or "progress")
            content = str(log.get("content", "") or "")
            if log_type == "turn":
                flush_pending()
                if current_turn and current_turn == self._task_id:
                    result_index = len(blocks)
                current_turn = log["turn_id"]
                blocks.append({"type": "custom", "custom_type": "subagent_turn", "data": log["data"]})
                continue
            if current_turn and log_type == "progress" and content.startswith("开始执行子任务: "):
                continue
            if log_type == "input":
                flush_pending()
                blocks.append({"type": "custom", "custom_type": "subagent_input", "data": {"input": content}})
                continue
            if log_type in ("ai_response", "thinking") and not content.strip():
                continue
            if log_type == "thinking":
                flush_pending()
                blocks.append({"type": "reasoning", "content": content})
            elif log_type == "tool_call":
                flush_pending()
                pending_tool = {
                    "type": "tool_result",
                    "name": str(content or log.get("tool_name") or "工具"),
                    "arguments": log.get("args") or {},
                    "result": "",
                    "success": True,
                }
            elif log_type in ("tool_result", "tool_error"):
                name = str(content or log.get("tool_name") or "工具")
                success = bool(log.get("success", True)) and log_type != "tool_error"
                result = str(log.get("result", "") or content)
                if pending_tool is not None and pending_tool["name"] == name:
                    pending_tool["result"] = result
                    pending_tool["success"] = success
                    blocks.append(pending_tool)
                    pending_tool = None
                else:
                    flush_pending()
                    blocks.append(
                        {
                            "type": "tool_result",
                            "name": name,
                            "arguments": {},
                            "result": result,
                            "success": success,
                        }
                    )
            elif content:
                flush_pending()
                blocks.append({"type": "text", "text": content})
        flush_pending()

        result = str(self._summary.get("result", "") or "")
        error = str(self._summary.get("error", "") or "")

        def is_already_logged(value: str) -> bool:
            normalized = value.strip()
            if not normalized:
                return False
            candidates = [normalized]
            if "</think>" in normalized:
                candidates.append(normalized.rsplit("</think>", 1)[-1].strip())
            return any(
                candidate and candidate == str(log.get(field, "") or "").strip()
                for log in self._logs
                if log.get("turn_id", self._task_id) == self._task_id
                for candidate in candidates
                for field in ("content", "result")
            )

        result_seen = is_already_logged(result)
        error_seen = is_already_logged(error)
        fallback = error if error and not error_seen else result if result and not result_seen else ""
        if fallback:
            failed = _result_is_failure(result, error, self._summary.get("status", ""))
            title = "❌ 执行失败" if failed else "✅ 执行结果"
            pos = len(blocks) if result_index is None else result_index
            blocks.insert(pos, {"type": "text", "text": f"{title}\n\n{fallback}"})
        if not blocks:
            blocks.append({"type": "text", "text": "暂无会话日志"})
        return blocks

    def _sync_message_card(self) -> None:
        """把日志快照灌入 MessageCard，并保持普通会话的历史折叠语义。"""
        card = self._message_card
        if card is None:
            return
        status = str(self._summary.get("status", "") or "")
        active = status in _ACTIVE_STATUSES
        card._streaming = active
        card._streaming_finished = not active
        card.set_content(self._logs_to_message_blocks())
        card.show()
        card.ensure_rendered()
        if getattr(card, "_render_deferred", False):
            # 卡片刚显示时父链可能还没切到覆盖层页，ensure_rendered 被可见性守卫
            # 推迟后不会再收到 showEvent（卡片已 show 过）→ 永久空白。下一拍补一次。
            def _retry() -> None:
                try:
                    if card is self._message_card:
                        card.ensure_rendered()
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _retry)

    @staticmethod
    def _log_key(log: Dict[str, Any]) -> tuple:
        """返回日志去重键，允许任务表日志与 thread_store 事件合并。"""
        return (
            str(log.get("type", "") or ""),
            str(log.get("timestamp", "") or ""),
            str(log.get("content", "") or ""),
            str(log.get("tool_call_id", "") or ""),
            str(log.get("result", "") or ""),
        )

    @staticmethod
    def _append_log_event(rows, event, turn):
        payload = event.get("payload")
        if event.get("kind") == "input" and isinstance(payload, str):
            row = {"type": "input", "content": payload}
        elif event.get("kind") in _LOG_EVENT_TYPES and isinstance(payload, dict):
            row = dict(payload)
        else:
            return
        if turn:
            row["turn_id"] = turn
        rows.append(row)

    def _read_log_delta(self, store, session_id, thread_id, heads):
        """复用当前卡片已展示的行，保留原来的全线程 50 × 200 条事件上限。"""
        from weakref import ref

        headers = {row["turn_id"]: row for row in heads}
        bounds = {turn: (row["first_seq"] or 0, row["last_seq"] or 0) for turn, row in headers.items()}
        cursor, self._log_cursor = getattr(self, "_log_cursor", None), None
        after, count = 0, 0
        by_turn = {turn: [] for turn in headers}
        if cursor is not None:
            owner, scope, previous, last, size, groups = cursor
            if (
                owner() is store
                and scope == (session_id, thread_id)
                and all(
                    turn in bounds and bounds[turn][0] == start and bounds[turn][1] >= end
                    for turn, (start, end) in previous.items()
                )
                and all(turn in previous or start > last for turn, (start, _) in bounds.items())
            ):
                after, count = last, size
                by_turn.update(groups)

        # 连续轮次按轮查索引，避免每一页都让 SQLite 对其它轮的长正文排序。
        # 跨轮迟到的日志按全线程序号取页，保持事件截断位置和原始显示顺序。
        spans = sorted((start, end, turn) for turn, (start, end) in bounds.items() if end > after)
        if len(spans) > 50 or any(a[1] >= b[0] for a, b in zip(spans, spans[1:])):
            spans = [(0, max(span[1] for span in spans), "")]
        for _, end, turn in spans:
            while after < end and count < 10_000:
                events = store.log_page(session_id, thread_id, after, end, min(200, 10_000 - count), turn)
                if not events:
                    raise ValueError("读取时日志范围发生变化")
                for event in events:
                    seq = event["seq"]
                    if not after < seq <= end:
                        raise ValueError("事件序号未递增")
                    owner_turn = event["turn_id"]
                    self._append_log_event(by_turn[owner_turn], event, headers[owner_turn]["turn_id"])
                    after = seq
                    count += 1
        self._log_cursor = (ref(store), (session_id, thread_id), bounds, after, count, by_turn)
        return headers, by_turn.copy()

    def _read_log_pages(self, store: Any, session_id: str, thread_id: str):
        history = store.history
        headers = {}
        by_turn = {}
        if callable(getattr(store, "turn_headers", None)):
            try:
                headers = {row["turn_id"]: row for row in store.turn_headers(session_id, thread_id)}
                by_turn = {key: [] for key in headers}
            except (TypeError, ValueError, RuntimeError) as exc:
                logger.debug(f"[system-subagent] 读取轮次标题失败: {exc}")
        after = 0
        # manager 对单页查询有 200 条上限，翻页读取，直到事件耗尽。
        for _ in range(50):
            try:
                events = history(session_id, thread_id, after, 200)
            except AttributeError, TypeError, ValueError, RuntimeError:
                break
            if not events:
                break
            page_max = after
            for event in events:
                page_max = max(page_max, int(event.get("seq", 0) or 0))
                turn = str(event.get("turn_id") or "")
                rows = by_turn.setdefault(turn, [])
                self._append_log_event(rows, event, turn)
            if page_max <= after:
                break
            after = page_max
            if len(events) < 200:
                break

        return headers, by_turn

    def _unpersisted_logs(self, rows, logs, active):
        """任务表通常只带最近 200 条。匹配完尾部即停止，不为整轮历史创建去重表。"""
        if not logs:
            return []
        pending = [(self._log_key(log), log) for log in logs if isinstance(log, dict)]
        needed = Counter(key for key, _ in pending)
        unmatched = len(pending)
        for row in reversed(rows):
            key = self._log_key(row)
            if needed[key]:
                needed[key] -= 1
                unmatched -= 1
                if not unmatched:
                    return []

        # 按原先从前向后抵消的语义保留同键的最后几条，附加字段可能不同。
        overlay = []
        for key, log in reversed(pending):
            if needed[key]:
                needed[key] -= 1
                overlay.append(dict(log, turn_id=active) if active else dict(log))
        overlay.reverse()
        return overlay

    def _merge_thread_logs(
        self,
        facade: Any,
        session_id: str,
        thread_id: str,
        logs: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """读取同一子线程的全部轮次，避免追问后只显示新轮次。"""
        store = getattr(facade, "thread_store", None)
        history = getattr(store, "history", None)
        if not callable(history) or not thread_id:
            self._log_cursor = None
            return list(logs or [])
        # 只有明确提供追加日志边界的存储才复用已读行。旧服务、热替换和异常均保留完整读取路径。
        read_headers = getattr(store, "log_headers", None)
        if callable(read_headers) and callable(getattr(store, "log_page", None)):
            try:
                heads = read_headers(session_id, thread_id)
                headers, by_turn = self._read_log_delta(store, session_id, thread_id, heads)
            except (AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
                logger.debug(f"[system-subagent] 日志增量读取失败，重新加载: {exc}")
                self._log_cursor = None
                headers, by_turn = self._read_log_pages(store, session_id, thread_id)
        else:
            self._log_cursor = None
            headers, by_turn = self._read_log_pages(store, session_id, thread_id)

        # task_store 只覆盖当前 turn。按出现次数抵消已经记过的事件，
        # 同一轮的重复输出和各轮同名工具均原样保留。
        if not by_turn:
            return list(logs or [])
        active = (self._task_id or next(reversed(by_turn))) if any(by_turn) else ""
        rows = by_turn.setdefault(active, [])
        # 临时任务表可能原位改写或撤回流式尾部，绝不把这部分并入持久事件游标。
        overlay = self._unpersisted_logs(rows, logs, active)

        merged = []
        for number, (turn, entries) in enumerate(by_turn.items(), 1):
            if not turn:
                merged.extend(entries)
                if not active:
                    merged.extend(overlay)
                continue
            header = headers.get(turn, {})
            merged.append({
                "type": "turn",
                "turn_id": turn,
                "data": {"number": number, "prompt": header.get("prompt", ""), "status": header.get("status", "")},
            })
            merged.extend(entries)
            if turn == active:
                merged.extend(overlay)
        return merged

    # ───────────────────────────────────────────────────────────
    # 对外接口
    # ───────────────────────────────────────────────────────────

    def _save_draft(self) -> None:
        """卡片在不同任务之间复用。仅在卡片内存中保留最近的草稿。"""
        text = self._message.text()
        if not text or not self._thread_id or not self._bound_session_id or not self._task_id:
            return
        key = (self._bound_session_id, self._thread_id, self._task_id)
        self._drafts[key] = (self._draft_action, text)
        if len(self._drafts) > 32:
            self._drafts.pop(next(iter(self._drafts)))

    def load(
        self,
        task_id: str,
        agent_name: str,
        logs: List[Dict[str, Any]],
        summary: Dict[str, Any] = None,
        logs_provider: Optional[Callable[[], Dict]] = None,
    ):
        """加载子智能体会话日志并显示

        Args:
            task_id: 任务ID
            agent_name: 智能体名称
            logs: 初始日志列表
            summary: 任务摘要
            logs_provider: 可选。获取最新日志的回调，返回 get_task_logs() 的 dict。
                          提供后若任务状态为 running，自动启动定时轮询实现实时更新。
        """
        # 重置状态（卡片复用：可能切换到另一个任务）
        self._stop_polling()
        self._log_cursor = None
        self._save_draft()
        self._task_id = task_id
        self._no_task.hide()
        self._read_task.setChecked(False)
        facade, self._bound_session_id = _current_facade()
        store = getattr(facade, "thread_store", None)
        try:
            row = store.find_turn(self._bound_session_id, task_id) if store else None
            if row is None and store and hasattr(facade, "inherited_turn"):
                row = facade.inherited_turn(self._bound_session_id, turn_id=task_id)
            self._thread_id = row["thread_id"] if row else ""
        except RuntimeError as exc:
            logger.warning(f"[system-subagent] 读取子线程失败: {exc}")
            self._thread_id = ""
        self._align_composer()
        self._thread_controls.setVisible(bool(self._thread_id))
        key = (self._bound_session_id, self._thread_id, self._task_id)
        action, draft = self._drafts.pop(key, ("send", ""))
        self._action.setCurrentIndex(self._action.findData(action))
        self._message.setText(draft)
        self._thread_feedback.hide()
        self._agent_name = (summary or {}).get("display_name") or agent_name
        self._ensure_web_view()
        if self._message_card is not None:
            self._message_card.set_model_name(self._agent_name)
        self._logs = self._merge_thread_logs(facade, self._bound_session_id, self._thread_id, logs)
        self._summary = summary or {}
        self._logs_provider = logs_provider
        self._last_log_count = len(self._logs)
        self._result_appended = bool(self._summary.get("result") or self._summary.get("error"))

        self._update_summary_bar()
        self.title_label.setTextFormat(Qt.PlainText)
        self.set_title_text(f"{self._agent_name} — 会话日志")
        self._reset_session_scroll_on_load()
        self._render_logs()

        # ── 如果任务还在运行且提供了 logs_provider，启动定时轮询 ──
        self._start_polling()

    def _reset_session_scroll_on_load(self) -> None:
        """重新加载任务时取消旧滚轮余量与旧排队贴底，恢复到开头/新跟随态。"""
        self._away_from_bottom = False
        self._dragging_bar = False
        self._user_scroll_input_until = 0.0
        self._invalidate_pending_follow_scroll()
        try:
            bar = self.scroll_area.verticalScrollBar()
            tuning = self._scroll_tuning_module()
            flt = self.scroll_area.__dict__.get(getattr(tuning, "_INSTALLED_ATTR", "_drifox_fast_wheel_filter"), None)
            if flt is not None:
                flt._stop_animation()
            bar.setValue(bar.minimum())
        except RuntimeError:
            pass

    def _has_active_turn(self) -> bool:
        # 从早先的来信打开线程时，所选任务可能已经结束，后续轮次仍在执行。
        return any(
            row.get("type") == "turn" and row["data"].get("status") in _ACTIVE_STATUSES
            for row in self._logs
        )

    def _start_polling(self):
        """启动定时轮询（幂等）：线程还有未结束的任务且已提供 logs_provider 时生效。"""
        if self._poll_timer is not None:
            return
        if self._logs_provider is None:
            return
        status = str(self._summary.get("status", "") or "")
        if status and status not in _ACTIVE_STATUSES and not self._has_active_turn():
            return
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(3000)  # 3 秒轮询（减少卡顿）
        self._poll_timer.timeout.connect(self._poll_update)
        self._poll_timer.setSingleShot(False)
        self._poll_timer.start()

    def clear(self):
        """清除内容，停止轮询，释放 WebEngine 页面与临时文件"""
        self._stop_polling()
        self._away_from_bottom = False
        self._dragging_bar = False
        self._user_scroll_input_until = 0.0
        self._invalidate_pending_follow_scroll()
        self._log_cursor = None
        self._task_id = ""
        self._no_task.show()
        self._thread_controls.hide()
        self._thread_feedback.hide()
        self._logs = []
        self._summary = {}
        self._assignment.hide()
        self._summary_bar.hide()
        self.set_title_text("子代理会话")
        self._message.clear()
        self._logs_provider = None
        self._last_log_count = 0
        self._result_appended = False
        self._empty_page = False
        if self._message_card is not None:
            try:
                self._message_card.set_content([])
                self._message_card.hide()
            except RuntimeError:
                pass

    # ── 生命周期 ──

    def _on_close(self):
        """关闭时停止轮询（SystemCardFrame 关闭按钮回调）"""
        self._stop_polling()
        super()._on_close()

    def hideEvent(self, event):
        """隐藏时停止轮询 + 硬释放 WebView（经 CardManager hide_card / 系统卡片互斥隐藏时）。

        硬释放而非 setHtml 空页：renderer 是进程级开销（about:blank 仍占
        20-50MB）。恢复链（showEvent → _recover_for_current_session → load）
        全量重灌不依赖内存态，runJavaScript 三处消费点均有 None 早退守卫。
        """
        self._stop_polling()
        self._log_cursor = None
        if self._message_card is not None:
            self._message_card.deleteLater()
            self._message_card = None
        self._web_view = None
        super().hideEvent(event)

    def showEvent(self, event):
        """重新显示时：恢复轮询 + 按当前会话恢复内容（同成果框语义）。"""
        super().showEvent(event)
        self._recover_for_current_session()
        self._start_polling()

    def _recover_for_current_session(self) -> None:
        """按当前会话恢复会话卡内容（空卡或会话已切换时）。

        「恢复」= 打开卡片时从当前会话取最近一个子智能体任务重新灌入，
        与成果框（artifacts）每次显示时按当前会话拉数据同构；不依赖上
        一次的内存状态。
        """
        facade, session_id = _current_facade()
        if facade is None:
            return
        if self._task_id and self._bound_session_id == session_id:
            # 已绑定同一会话的任务，不打扰；但 hideEvent 可能已硬释放 WebView
            # （系统卡互斥隐藏后重开），须重建再渲染，否则日志区永久空白
            # （摘要栏在、日志区空）。_logs/_summary 内存态仍在，全量重灌即可。
            if self._web_view is None:
                self._ensure_web_view()
                if self._logs_provider is None or not self._poll_update():
                    self._render_logs()
            return
        try:
            data = facade.latest_task()
        except Exception as e:  # noqa: BLE001 - 恢复失败保持现状
            logger.debug(f"[system-subagent] 会话卡恢复失败: {e}")
            return
        if not data or not data.get("found"):
            if self._bound_session_id != session_id:
                self._save_draft()
                self.clear()
            return
        task_id = data.get("task_id", "")
        self._bound_session_id = session_id
        summary = dict(data.get("summary") or {})
        summary.setdefault("status", data.get("status", ""))
        self.load(
            task_id,
            data.get("agent_name", ""),
            data.get("logs", []),
            summary,
            lambda: facade.get_task_logs(task_id),
        )

    def _stop_polling(self):
        """停止轮询定时器"""
        timer, self._poll_timer = self._poll_timer, None
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass

    # ───────────────────────────────────────────────────────────
    # 轮询实时更新
    # ───────────────────────────────────────────────────────────

    def _poll_update(self) -> bool:
        """返回本次是否已经渲染正文，避免重新打开卡片时重复排版。"""
        if self._logs_provider is None:
            self._stop_polling()
            return False

        try:
            data = self._logs_provider()
            if not data or not data.get("found"):
                return False

            logs = data.get("logs", [])
            summary = dict(data.get("summary") or {})
            status = data.get("status", summary.get("status", "running"))
            summary["status"] = status
            summary.setdefault("task_description", self._summary.get("task_description", ""))
            facade, _ = _current_facade()
            logs = self._merge_thread_logs(facade, self._bound_session_id, self._thread_id, logs)

            if self._empty_page:
                # 追问新轮次刚派发时日志为空 → 空态页；轮询首次拿到日志/终态必须
                # 全量重建，否则页面永远停在「暂无会话日志」。
                self._summary = summary
                self._update_summary_bar()
                if logs or status not in _ACTIVE_STATUSES:
                    self._logs = logs
                    self._last_log_count = len(logs)
                    self._result_appended = bool(summary.get("result") or summary.get("error"))
                    self._render_logs()
                    if status not in _ACTIVE_STATUSES and not self._has_active_turn():
                        self._stop_polling()
                    elif self._can_scroll_with_latest():
                        self._auto_scroll_latest()
                    return True
                return False

            # 流式片段可能原位增长，终态也可能只更新结果和轮次标题。
            if logs == self._logs and all(
                summary.get(field) == self._summary.get(field) for field in ("status", "result", "error")
            ):
                self._summary = summary
                self._update_summary_bar()
                if status not in _ACTIVE_STATUSES and not self._has_active_turn():
                    self._stop_polling()
                return False

            # ── 有更新 → 检查用户是否在底部（自动滚动） ──
            self._check_and_update(logs, summary, status)
            return bool(logs) and self._message_card is not None

        except Exception as e:
            import logging

            logging.warning(f"[SubAgentSessionCard] 轮询更新失败: {e}")
            return False

    def _check_and_update(self, logs, summary, status):
        """检查用户滚动位置后执行更新。"""
        if self._message_card is None:
            return
        try:
            scrollbar = self.scroll_area.verticalScrollBar()
            near_bottom = scrollbar.maximum() - scrollbar.value() < 120
        except RuntimeError:
            near_bottom = True
        self._apply_update(logs, summary, status, near_bottom)

    def _apply_update(self, logs, summary, status, near_bottom: bool):
        """增量更新 — 只追加新增日志，不重建页面，导航和滚动位置不变"""
        has_new_logs = logs != self._logs

        # 检查是否有结果需要追加（任务刚完成）
        result = summary.get("result", "")
        error = summary.get("error", "")
        just_finished = status not in _ACTIVE_STATUSES and not self._result_appended
        if just_finished and (bool(result) or bool(error)):
            self._result_appended = True

        # 更新内存状态
        self._logs = logs
        self._summary = summary
        self._last_log_count = len(logs)

        # 正文由 MessageCard 统一重渲染。它会沿用普通会话的工具块、思考块、
        # Markdown 和主题样式，不再向独立日志页注入另一套 HTML。
        self._sync_message_card()

        # 更新摘要栏
        self._update_summary_bar()

        # 是否贴底跟随统一由 _away_from_bottom（用户意图状态机）与输入窗口裁决，
        # 不再叠加旧的固定 120px 几何容差（平滑过渡推进途中会瞬时远离终点，
        # 导致转动中的常规跟随反而被取消）。
        if has_new_logs or just_finished:
            if self._can_scroll_with_latest():
                self._auto_scroll_latest()

        # 如果任务完成，停止轮询
        if status not in _ACTIVE_STATUSES and not self._has_active_turn():
            self._stop_polling()

    def _auto_scroll_latest(self):
        """增量更新后自动滚动到底部：仅在用户仍处于贴底跟随时执行。

        用代际令牌 + 执行时二次复核跟随态，防止 100ms 延迟内用户已上滚离开，
        旧排队回调仍把视口拽回底部打断阅读。
        """
        if self._message_card is None:
            self._invalidate_pending_follow_scroll()
            return
        gen = self._pending_follow_new_gen

        def _scroll() -> None:
            if gen != self._pending_follow_new_gen or not self._can_scroll_with_latest():
                return
            try:
                bar = self.scroll_area.verticalScrollBar()
                area = self.scroll_area
                tuning = self._scroll_tuning_module()
                flt = area.__dict__.get(getattr(tuning, "_INSTALLED_ATTR", "_drifox_fast_wheel_filter"), None)
                if flt is not None:
                    flt._stop_animation()
                bar.setValue(bar.maximum())
            except RuntimeError:
                pass  # 卡片已销毁，延迟回调直接跳过

        QTimer.singleShot(100, _scroll)

    @staticmethod
    def _scroll_tuning_module():
        return importlib.import_module(install_fast_wheel.__module__)

    def _update_summary_bar(self):
        self._summary_bar.show()
        status = self._summary.get("status", "running" if self._logs_provider else "finished")
        self._status_lbl.setText(_STATUS_LABELS.get(status, status))
        self._status_lbl.setProperty("state", status)
        model = self._summary.get("model_name", "")
        self._model_lbl.setText(str(model or ""))
        self._model_lbl.setToolTip("")
        self._model_lbl.setVisible(bool(model))
        self._style_status()
        count = self._summary.get("tool_call_count", 0)
        self._tool_count_lbl.setText(f"{count} 次工具调用")
        self._tool_count_lbl.setToolTip(_runtime_hint(self._bound_session_id, self._task_id))
        mins, secs = divmod(int(self._summary.get("elapsed_seconds") or 0), 60)
        self._elapsed_lbl.setText(f"{mins:02d}:{secs:02d}")
        desc = str(self._summary.get("task_description") or "").strip()
        if desc != self._full_task.text():
            self._brief.setText(" ".join(desc.splitlines()))
            self._brief.setToolTip("")
            self._full_task.setText(desc)
        self._assignment.setVisible(bool(desc))

    def _build_summary_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("SessionSummary")
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 2, 6, 9)
        layout.setSpacing(14)
        self._status_lbl = QLabel(bar)
        self._tool_count_lbl = QLabel(bar)
        self._elapsed_lbl = QLabel(bar)
        layout.addWidget(self._status_lbl)
        layout.addWidget(self._tool_count_lbl)
        self._model_lbl = ElidedLabel("", bar, elide_mode=Qt.ElideLeft)
        layout.addWidget(self._model_lbl, 1)
        layout.addWidget(self._elapsed_lbl)
        bar.hide()
        return bar

    def _style_status(self):
        status = self._status_lbl.property("state")
        color = Colors.TEXT_ACCENT if status in _ACTIVE_STATUSES else Colors.REALTIME_TEXT_SECONDARY
        if status in _FAILED_STATUSES:
            color = Colors.SYNTAX_ERROR
        style = f"color: {color}; font-weight: 500;"
        if self._status_lbl.styleSheet() != style:
            self._status_lbl.setStyleSheet(style)

    def _align_composer(self):
        # 主输入卡上下各 8px 内边距，底部工具栏 44px。只跟随单行高度，避免草稿撑高右侧。


        editor = getattr(extensions_capabilities.active_main_widget(), "input_area", None)
        measure = getattr(editor, "single_line_height", None)
        self._thread_controls.setMinimumHeight((measure() if callable(measure) else 44) + 16 + 44)

    def _style_session(self):
        self._align_composer()
        self.title_label.setStyleSheet(f"color: {Colors.TEXT_PRIMARY}; font-weight: 600;")
        secondary = f"color: {Colors.REALTIME_TEXT_SECONDARY}; font-size: {scale_font_size(11)}px;"
        self._summary_bar.setStyleSheet(f"""
            QFrame#SessionSummary {{ border: none; border-bottom: 1px solid {Colors.BORDER}; }}
            QLabel {{ {secondary} background: transparent; border: none; }}
        """)
        self._style_status()
        self._assignment.setStyleSheet(f"""
            QFrame#assignment {{ background: {Colors.HOVER_BG}; border-radius: 9px; }}
            QLabel {{ background: transparent; color: {Colors.TEXT_PRIMARY}; font-size: {scale_font_size(12)}px; }}
            QPushButton {{ {secondary} background: transparent; padding: 2px 3px; border: none; }}
            QPushButton:hover, QPushButton:focus {{ color: {Colors.TEXT_ACCENT}; }}
        """)
        surface = qcolor_from_token(Colors.INPUT_BG_START if is_light_theme() else Colors.INPUT_BG_END).name()
        self._thread_controls.setStyleSheet(f"""
            QFrame#threadComposer {{ background: {surface}; border: 1px solid {Colors.INPUT_BORDER};
                                    border-radius: 18px; }}
        """)
        self._action.refresh_style(surface)
        self._apply_button.setStyleSheet(f"""
            QPushButton {{ background: {Colors.TEXT_PRIMARY}; color: {surface}; border: none;
                font-size: {scale_font_size(12)}px; font-weight: 500; border-radius: 14px; }}
            QPushButton:hover, QPushButton:focus {{ background: {Colors.TEXT_ACCENT}; }}
        """)
        self._message.setStyleSheet(f"""
            QLineEdit {{ background: transparent; border: none; padding: 2px 4px; color: {Colors.TEXT_PRIMARY};
                         font-size: {scale_font_size(13)}px; }}
        """)
        self._thread_feedback.setStyleSheet(f"{secondary} padding: 4px;")
        self._no_task.setStyleSheet(
            f"color: {Colors.REALTIME_TEXT_SECONDARY}; font-size: {scale_font_size(13)}px; padding: 32px 16px;"
        )

    def refresh_style(self):
        super().refresh_style()
        if hasattr(self, "_thread_feedback"):
            self._style_session()

    # ───────────────────────────────────────────────────────────
    # 日志渲染
    # ───────────────────────────────────────────────────────────

    def _render_logs(self):
        """以 MessageCard 同款样式渲染日志"""
        self._empty_page = not self._logs
        # MessageCard 不消费独立页面。仅旧版 WebView 或覆写了加载入口的接收方需要这份 HTML。
        load = self._load_html
        if hasattr(self._web_view, "setHtml") or getattr(load, "__func__", None) is not SubAgentSessionCard._load_html:
            if self._logs:
                load(self._build_html())
            elif self._summary.get("status") == "finished":
                load(self._build_empty_html(msg="该任务已完成，但日志记录为空（可能是旧数据）。"))
            else:
                load(self._build_empty_html())
        self._sync_message_card()

    def _load_html(self, html: str):
        # ``_load_html`` 是旧独立 WebView 的兼容入口。MessageCard 不接受外部
        # HTML，正文统一从 _sync_message_card 进入标准渲染链。
        if self._web_view is not None and hasattr(self._web_view, "setHtml"):
            self._web_view.setHtml(html)

    def _build_empty_html(self, msg: str = "") -> str:
        """构建无日志时的 HTML"""
        Colors.refresh()
        display_msg = msg or "暂无会话日志"
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    body {{
        font-family: {get_font_family_css()};
        background-color: {Colors.REALTIME_BG};
        color: {Colors.TEXT_MUTED};
        margin: 0;
        padding: 40px 20px;
        text-align: center;
    }}
    .hint {{
        font-size: 13px;
        color: {Colors.TEXT_SECONDARY};
        margin-top: 8px;
    }}
</style>
</head>
<body>
    <p>📋 {self._escape_html(display_msg)}</p>
    <p class="hint">任务状态：{self._summary.get("status", "unknown")}</p>
</body>
</html>"""

    def _build_html(self) -> str:
        """构建完整的日志 HTML — 消息滚动区和底部操作框"""
        Colors.refresh()

        task_desc = self._summary.get("task_description", "")
        log_count = len(self._logs)

        # ── 生成导览项 + 内容区 ──
        nav_items_html = ""
        content_sections_html = ""

        for i, log in enumerate(self._logs):
            log_type = log.get("type", "progress")
            content = log.get("content", "")
            # 跳过无内容的 ai_response/thinking（纯工具调用轮次无文本或仅有空白）
            if log_type in ("ai_response", "thinking") and not (content or "").strip():
                continue

            nav_items_html += self._build_nav_item(log_type, content, log, i)
            content_sections_html += self._build_content_section(log_type, content, log, i)

        # ── 最终结果块（作为独立导览项 + 内容区） ──
        result = self._summary.get("result", "")
        error = self._summary.get("error", "")
        has_result = bool(result) or bool(error)

        if has_result:
            failed = _result_is_failure(result, error, self._summary.get("status", ""))
            title = "❌ 执行失败" if failed else "✅ 执行结果"
            body = (error or result) if failed else result
            color = "#F44336" if failed else "#4CAF50"
            nav_items_html += self._build_result_nav_item(title, log_count)
            content_sections_html += self._build_result_section(title, body, color, log_count)

        # ── 主题色变量 ──
        from drifox_zero.sdk import ensure_bubble_contrast

        bg_color = ensure_bubble_contrast(Colors.ASSISTANT_CARD_BG, Colors.CONTENT_BG, "assistant")
        border_color = Colors.REALTIME_BORDER
        text_primary = Colors.TEXT_PRIMARY
        text_secondary = Colors.TEXT_SECONDARY
        text_muted = Colors.TEXT_MUTED
        accent_color = Colors.REALTIME_ACCENT

        from drifox_zero.sdk import chat_font_family

        _font_name = chat_font_family()

        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{self._escape_html(self._agent_name)} - 会话日志</title>
<style>
    :root {{
        --bg: {bg_color};
        --border: {border_color};
        --text: {text_primary};
        --text-secondary: {text_secondary};
        --text-muted: {text_muted};
        --accent: {accent_color};
        --font: '{_font_name}', -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
        --mono-font: "Cascadia Code", "Fira Code", "Consolas", "SFMono-Regular", monospace;
        --font-size: {scale_font_size(14)}px;
        --code-font-size: {scale_font_size(12)}px;
    }}
    * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
        font-family: var(--font);
        background-color: var(--bg);
        color: var(--text);
        font-size: var(--font-size);
        line-height: 1.7;
        -webkit-font-smoothing: antialiased;
        height: 100vh;
        overflow: hidden;
    }}

    /* ── 普通会话式连续消息流 ── */
    .layout {{
        display: block;
        height: 100vh;
        background: var(--bg);
    }}

    /* ── 左侧导览栏 ── */
    .sidebar {{
        display: none;
    }}
    .sidebar-header {{
        padding: 10px 12px 6px;
        border-bottom: 1px solid var(--border);
        flex-shrink: 0;
    }}
    .sidebar-title {{
        font-size: {scale_font_size(11)}px;
        font-weight: 700;
        color: var(--text-muted);
        letter-spacing: .04em;
    }}
    .sidebar-title .count {{
        color: var(--accent);
        font-weight: 600;
    }}
    .sidebar-nav {{
        flex: 1;
        overflow-y: auto;
        padding: 6px 8px 12px;
        scrollbar-width: thin;
    }}
    .sidebar-nav::-webkit-scrollbar {{ width: 5px; }}
    .sidebar-nav::-webkit-scrollbar-thumb {{ background: var(--border); border-radius: 3px; }}

    .nav-item {{
        display: flex;
        align-items: center;
        gap: 8px;
        flex-shrink: 0;
        padding: 6px 10px;
        margin-bottom: 2px;
        border-radius: 6px;
        text-decoration: none;
        color: var(--text-secondary);
        cursor: pointer;
        transition: background .12s ease, color .12s ease;
        border-left: 2px solid transparent;
        min-height: 32px;
    }}
    .nav-item:hover {{
        background: rgba(255,255,255,0.04);
        color: var(--text);
    }}
    .nav-item.active {{
        background: rgba(102,198,255,0.10);
        color: var(--text);
        border-left-color: var(--accent);
    }}
    .nav-item.nav-result {{
        margin-top: 4px;
        border-top: 1px solid var(--border);
        padding-top: 8px;
        border-radius: 0 0 6px 6px;
    }}
    .nav-icon {{
        width: 24px; height: 24px; border-radius: 50%;
        display: flex; align-items: center; justify-content: center;
        font-size: 11px; flex-shrink: 0;
        background: rgba(255,255,255,0.08);
    }}
    .nav-item[data-type="progress"] .nav-icon {{ background: rgba(156,39,176,0.18); }}
    .nav-item[data-type="thinking"] .nav-icon {{ background: rgba(255,152,0,0.18); }}
    .nav-item[data-type="ai_response"] .nav-icon {{ background: rgba(76,175,80,0.18); }}
    .nav-item[data-type="tool_call"] .nav-icon {{ background: rgba(33,150,243,0.18); }}
    .nav-item[data-type="tool_result"] .nav-icon {{ background: rgba(76,175,80,0.18); }}
    .nav-item[data-type="tool_error"] .nav-icon {{ background: rgba(244,67,54,0.18); }}
    .nav-item[data-type="finish"] .nav-icon {{ background: rgba(96,125,139,0.18); }}
    .nav-text {{
        display: flex;
        flex-direction: column;
        min-width: 0;
        line-height: 1.2;
        flex: 1;
        min-height: 46px;
        justify-content: center;
    }}
    .nav-role {{
        font-size: {scale_font_size(12)}px;
        font-weight: 600;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }}
    .nav-time {{
        font-size: {scale_font_size(10)}px;
        color: var(--text-muted);
        white-space: nowrap;
    }}
    .nav-snip {{
        font-size: {scale_font_size(11)}px;
        color: var(--text-muted);
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        max-width: 160px;
    }}

    /* ── 右侧主内容区 ── */
    .main {{
        display: block;
        width: 100%;
        height: 100%;
        min-width: 0;
        overflow-y: auto;
        padding: 8px 14px 20px;
        scrollbar-width: thin;
    }}
    .main::-webkit-scrollbar {{ width: 6px; }}
    .main::-webkit-scrollbar-thumb {{ background: var(--border); border-radius: 3px; }}

    .task-description {{
        margin: 0 0 8px;
        padding: 2px 0 8px;
        background: transparent;
        border-radius: 0;
        font-size: {scale_font_size(12)}px;
        color: var(--text-muted);
        border: none;
        border-bottom: 1px solid var(--border);
    }}

    /* ── 内容区 — 全部可见，导航点击滚动定位 ── */
    .content-section {{
        display: block;
        margin: 0;
        scroll-margin-top: 8px;
        transition: background 0.3s ease;
    }}
    .content-section.highlight {{
        background: rgba(255,255,255,0.04);
        border-radius: 8px;
    }}
    .log-entry {{
        padding: 0;
        border-radius: 0;
        background: transparent;
        border: none;
        transition: none;
    }}
    .log-entry:hover {{
        background: transparent;
    }}
    .log-header {{
        display: none;
    }}
    .log-time {{
        color: var(--text-muted);
        font-size: {scale_font_size(11)}px;
        font-weight: normal;
        margin-left: auto;
    }}
    .log-content {{
        font-size: {scale_font_size(14)}px;
        line-height: 1.7;
        white-space: pre-wrap;
        word-wrap: break-word;
    }}
    .log-content code {{
        background: rgba(0,0,0,0.08);
        border-radius: 3px;
        padding: 1px 4px;
        font-family: var(--mono-font);
        font-size: {scale_font_size(12)}px;
    }}
    .log-content pre {{
        background: rgba(0,0,0,0.06);
        border-radius: 6px;
        padding: 10px 14px;
        overflow-x: auto;
        font-family: var(--mono-font);
        font-size: {scale_font_size(12)}px;
        line-height: 1.45;
        border: 1px solid rgba(255,255,255,0.06);
        margin: 6px 0;
    }}
    .log-content p {{
        margin: 6px 0;
    }}
    {RENDER_CSS}
    {highlight_css()}
    .log-content .content-text {{
        white-space: pre-wrap;
        word-wrap: break-word;
        font-family: var(--font);
        font-size: {scale_font_size(13)}px;
        line-height: 1.7;
        margin: 6px 0;
    }}
    .result-section {{
        display: block;
        margin-top: 8px;
        padding: 10px 0 0;
        border-radius: 0;
        border: none;
        border-top: 1px solid currentColor;
        background: transparent;
        scroll-margin-top: 16px;
    }}
    .result-title {{
        font-weight: 700;
        font-size: {scale_font_size(13)}px;
        margin-bottom: 8px;
    }}
    .result-content {{
        font-size: {scale_font_size(13)}px;
        line-height: 1.7;
        white-space: pre-wrap;
        word-wrap: break-word;
    }}
    .result-content .content-text {{
        background: rgba(0,0,0,0.06);
        border-radius: 6px;
        padding: 10px 14px;
        overflow-x: auto;
        font-family: var(--font);
        font-size: {scale_font_size(13)}px;
        line-height: 1.65;
        border: 1px solid rgba(255,255,255,0.06);
        margin: 6px 0;
        white-space: pre-wrap;
        word-wrap: break-word;
    }}

    /* ── 空状态 ── */
    .empty-state {{
        display: flex;
        align-items: center;
        justify-content: center;
        height: 60vh;
        color: var(--text-muted);
        font-size: {scale_font_size(15)}px;
    }}

    /* ── 导航高亮脉冲动画 ── */
    @keyframes highlight-pulse {{
        0% {{ background: rgba(255,255,255,0.06); }}
        100% {{ background: rgba(255,255,255,0); }}
    }}
    .content-section.pulse {{
        animation: highlight-pulse 1.2s ease-out;
    }}

    /* ── 响应式：小屏幕时导览栏折叠到顶部 ── */
    @media (max-width: 700px) {{
        .layout {{ flex-direction: column; }}
        .sidebar {{
            width: 100%;
            max-height: 180px;
            border-right: none;
            border-bottom: 1px solid var(--border);
        }}
        .sidebar-nav {{
            display: flex;
            flex-direction: column;
        }}
    }}
</style>
</head>
<body>
<div class="layout">
    <!-- 左侧导览栏 -->
    <div class="sidebar">
        <div class="sidebar-header">
            <div class="sidebar-title">
                会话日志 · <span class="count">{log_count + (1 if has_result else 0)}</span> 条
            </div>
        </div>
        <div class="sidebar-nav">
            {nav_items_html}
        </div>
    </div>

    <!-- 右侧主内容区 -->
    <div class="main" id="mainContent">
        <div class="task-description">📋 任务：{self._escape_html(task_desc)}</div>
        {content_sections_html}
    </div>
</div>

<script>
(function() {{
    'use strict';
    var navItems = document.querySelectorAll('.nav-item');
    var mainContent = document.getElementById('mainContent');

    function allSections() {{
        return document.querySelectorAll('.content-section, .result-section');
    }}

    // 高亮导航项，并把不在可视区的条目滚进侧栏
    function setActive(targetId) {{
        document.querySelectorAll('.nav-item').forEach(function(item) {{
            if (item.getAttribute('data-target') === targetId) {{
                item.classList.add('active');
                var sidebar = item.closest('.sidebar-nav');
                if (sidebar) {{
                    var itemRect = item.getBoundingClientRect();
                    var sidebarRect = sidebar.getBoundingClientRect();
                    if (itemRect.top < sidebarRect.top || itemRect.bottom > sidebarRect.bottom) {{
                        item.scrollIntoView({{ block: 'nearest' }});
                    }}
                }}
            }} else {{
                item.classList.remove('active');
            }}
        }});
    }}

    // 滚动高亮：不能用 IntersectionObserver —— Servo 0.8 未实现，
    // 引用即抛 ReferenceError，整段脚本会在绑定点击前就中断（点击无反应）。
    function refreshHighlight() {{
        var list = allSections();
        if (!list.length) return;
        var mainRect = mainContent.getBoundingClientRect();
        var threshold = mainRect.top + mainRect.height * 0.25;
        var current = list[0].id;
        for (var i = 0; i < list.length; i++) {{
            if (list[i].getBoundingClientRect().top <= threshold) current = list[i].id;
        }}
        setActive(current);
    }}
    window._refreshHighlight = refreshHighlight;

    var highlightPending = false;
    mainContent.addEventListener('scroll', function() {{
        if (highlightPending) return;
        highlightPending = true;
        requestAnimationFrame(function() {{
            highlightPending = false;
            refreshHighlight();
        }});
    }});

    function scrollTo(targetId) {{
        var target = document.getElementById(targetId);
        if (target) {{
            target.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
            target.classList.remove('pulse');
            void target.offsetWidth;
            target.classList.add('pulse');
        }}
        setActive(targetId);
    }}

    // 点击导览项 → 滚动到对应内容区
    navItems.forEach(function(item) {{
        item.addEventListener('click', function(e) {{
            e.preventDefault();
            var targetId = this.getAttribute('data-target');
            if (targetId) scrollTo(targetId);
        }});
    }});

    // 块渲染折叠/复制交互（与正常会话同款）
    {render_js_literal()}

    // 初始激活
    setTimeout(refreshHighlight, 100);

    // 键盘上下键导航
    document.addEventListener('keydown', function(e) {{
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {{
            var currentActive = document.querySelector('.nav-item.active');
            if (!currentActive) return;
            var siblings = Array.from(document.querySelectorAll('.nav-item'));
            var idx = siblings.indexOf(currentActive);
            if (idx === -1) return;
            var nextIdx = (e.key === 'ArrowDown') ? idx + 1 : idx - 1;
            if (nextIdx >= 0 && nextIdx < siblings.length) {{
                var tid = siblings[nextIdx].getAttribute('data-target');
                if (tid) scrollTo(tid);
            }}
            e.preventDefault();
        }}
    }});
}})();
</script>
</body>
</html>"""

    def _build_nav_item(self, log_type: str, content: str, log: Dict, index: int) -> str:
        """构建左侧导览项"""
        icon_name = LOG_ICON_NAMES.get(log_type, "设置-subagent")
        icon_html = _get_subagent_icon_html(icon_name, size=16)
        label = LOG_TYPE_LABELS.get(log_type, log_type)
        color = LOG_COLORS.get(log_type, "#888")

        # 摘要（截取首段）
        snippet = self._make_snippet(log_type, content, log)

        target_id = f"section-{index}"
        return f"""<a class="nav-item" data-target="{target_id}" data-type="{log_type}" style="border-left-color: {color};">
    <span class="nav-icon">{icon_html}</span>
    <span class="nav-text">
        <span class="nav-role" style="color: {color};">{label}</span>
        <span class="nav-snip">{self._escape_html(snippet)}</span>
    </span>
</a>"""

    def _build_result_nav_item(self, title: str, index: int) -> str:
        """构建最终结果的导览项"""
        color = "#888"
        icon_html = _get_subagent_icon_html("设置-subagent", size=16)
        target_id = "section-result"
        return f"""<a class="nav-item nav-result" data-target="{target_id}" data-type="result" style="border-left-color: {color};">
    <span class="nav-icon">{icon_html}</span>
    <span class="nav-text">
        <span class="nav-role">{title}</span>
        <span class="nav-snip">执行结果</span>
    </span>
</a>"""

    def _build_content_section(self, log_type: str, content: str, log: Dict, index: int) -> str:
        """构建右侧内容区（一条日志条目）"""
        icon_name = LOG_ICON_NAMES.get(log_type, "设置-subagent")
        icon_html = _get_subagent_icon_html(icon_name, size=18)
        color = LOG_COLORS.get(log_type, "#888")
        label = LOG_TYPE_LABELS.get(log_type, log_type)

        # 时间戳
        ts = log.get("timestamp", 0)
        time_str = ""
        if ts:
            local_t = time.localtime(ts)
            time_str = f"{local_t.tm_hour:02d}:{local_t.tm_min:02d}:{local_t.tm_sec:02d}"

        # 格式化内容（ai_response/thinking/工具走正常会话块渲染，进度类保留纯文本）
        content_html, is_block = self._format_content_full(log_type, content, log)

        target_id = f"section-{index}"
        return f"""<div class="content-section" id="{target_id}">
    <div class="log-entry" style="border-left-color: {color};">
        <div class="log-header" style="color: {color};">
            <span>{icon_html}</span>
            <span>{label}</span>
            <span class="log-time">{time_str}</span>
        </div>
        <div class="log-content{" log-block" if is_block else ""}">{content_html}</div>
    </div>
</div>"""

    def _build_result_section(self, title: str, content: str, color: str, index: int) -> str:
        """构建最终结果内容区"""
        body_html, _ = render_log_block("ai_response", content, {})
        if not body_html:
            body_html = f'<div class="content-text">{self._escape_html(content)}</div>'
        return f"""<div class="result-section" id="section-result">
    <div class="result-title" style="color: {color};">{title}</div>
    <div class="result-content">{body_html}</div>
</div>"""

    def _make_snippet(self, log_type: str, content: str, log: Dict, max_len: int = 40) -> str:
        """生成导览项摘要文本"""
        if not content:
            return "（空）"

        if log_type == "tool_call":
            # 工具调用：显示工具名
            return f"调用工具：{content[:max_len]}"

        if log_type == "tool_result":
            # 工具结果
            success = log.get("success", True)
            result_text = str(log.get("result", content))[:max_len]
            return f"{'✅' if success else '❌'} {result_text}"

        if log_type == "progress":
            return content[:max_len]

        # 通用：纯文本截取
        text = content.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        text = " ".join(text.split())
        if len(text) > max_len:
            text = text[:max_len] + "…"
        return text.strip()

    def _format_content_full(self, log_type: str, content: str, log: Dict) -> tuple[str, bool]:
        """格式化日志内容（ai_response/thinking/工具走正常会话块渲染）。

        Returns:
            (html, is_block)：``is_block`` 标记是否用了块渲染器，供内容区加作用域类名。
        """
        if log_type in ("ai_response", "thinking", "tool_call", "tool_result", "tool_error"):
            html, is_block = render_log_block(log_type, content, log)
            if is_block:
                return html, True

        # 进度/完成/空内容：保持原有纯文本渲染
        if not content:
            if log_type in ("thinking", "ai_response"):
                return '<p style="color: var(--text-muted); font-style: italic;">（无文本内容）</p>', False
            return '<p style="color: var(--text-muted); font-style: italic;">（空）</p>', False

        # 限制超长内容的显示，防止 DOM 过大导致卡顿
        if log_type in ("thinking", "ai_response") and len(content) > 10000:
            escaped = self._escape_html(content[:10000])
            return (
                f'<div class="content-text">{escaped}…</div><p style="color: var(--text-muted); font-size: 11px;">（内容过长，仅显示前 10000 字符）</p>',
                False,
            )

        escaped = self._escape_html(content)

        if log_type == "thinking":
            return f'<div class="content-text">{escaped}</div>', False

        elif log_type == "ai_response":
            return f'<div class="content-text">{escaped}</div>', False

        elif log_type == "tool_call":
            args = log.get("args")
            args_html = ""
            if args:
                import orjson as json

                try:
                    args_str = json.dumps(args, option=json.OPT_INDENT_2).decode("utf-8")
                    if len(args_str) > 3000:
                        args_str = args_str[:3000] + "\n…（参数过长，已截断）"
                    args_html = f"<pre>{self._escape_html(args_str)}</pre>"
                except Exception:
                    args_html = f"<pre>{self._escape_html(str(args)[:3000])}</pre>"
            return f"<p><strong>工具：</strong>{escaped}</p>{args_html}", False

        elif log_type == "tool_result":
            success = log.get("success", True)
            icon = "✅" if success else "❌"
            result_text = str(log.get("result", content))
            truncated = False
            if len(result_text) > 2000:
                result_text = result_text[:2000]
                truncated = True
            html = f'<p>{icon} <strong>{escaped}</strong></p><div class="content-text">{self._escape_html(result_text)}</div>'
            if truncated:
                html += '<p style="color: var(--text-muted); font-size: 11px;">（结果过长，仅显示前 2000 字符）</p>'
            return html, False

        elif log_type == "progress":
            return f"<p>{escaped}</p>", False

        elif log_type == "finish":
            return f"<p>{escaped}</p>", False

        return f"<p>{escaped}</p>", False

    @staticmethod
    def _escape_html(text: str) -> str:
        """转义 HTML 特殊字符"""
        if not text:
            return ""
        text = text.replace("&", "&amp;")
        text = text.replace("<", "&lt;")
        text = text.replace(">", "&gt;")
        text = text.replace('"', "&quot;")
        text = text.replace("'", "&#39;")
        return text
