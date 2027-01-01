# -*- coding: utf-8 -*-
"""子智能体运行面板（消息卡内嵌面板形态）

挂在回复末尾，与任务、更改共用一排标签。整行直达会话，单独停止当前轮次。
超过高度上限时列表内部滚动。独立显示时手动收放优先于自动收放。

数据入口全部是显式方法（宿主/桥接层直推），高度变化经 ``heightChanged`` 上报
（契约同 ``InlineTodoPanel``：必须报实际占高，宿主据此做外层滚动锚定补偿）。
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFrame, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from drifox_zero.sdk import LoopTimer
from drifox_zero.sdk import install_fast_wheel
from drifox_zero.sdk import Colors, InlinePanelHeader, get_unified_scrollbar_style
from drifox_zero.sdk import DisclosureMotion

from .agent_row import AgentTaskRow, type_size

_ROTATION_TICK_MS = 60

# 子代理栏最大高度（含标题头）：行区超出后面板不再长高，改用内部滚轮滚动
_MAX_PANEL_HEIGHT = 320

# 完成行 FIFO 上限：单行 ≈139KB（QWidget+标签实测，plan #10），50 行 ≈7MB 封顶；
# 超限淘汰最老完成行（进行中行永不参与）。历史回填（restore_items 批量补几十行）
# 是无上限增长的主通道。
MAX_FINISHED_ROWS = 50


# 面板构造钩子：历史回填（registry.hydrate_inline_panels → ensure_inline_panel）创建的面板
# 不经过运行态投影，桥接层（SubAgentRunBridge）靠这个钩子在构造时补接线，
# 否则历史行上的「进入会话」信号无人接收，点击无任何反应。
_panel_created_hooks: List[Callable[[Any], None]] = []


def register_panel_created_hook(hook: Callable[[Any], None]) -> None:
    if hook not in _panel_created_hooks:
        _panel_created_hooks.append(hook)


def unregister_panel_created_hook(hook: Callable[[Any], None]) -> None:
    try:
        _panel_created_hooks.remove(hook)
    except ValueError:
        pass


def _notify_panel_created(panel: Any) -> None:
    for hook in list(_panel_created_hooks):
        try:
            hook(panel)
        except Exception as e:  # noqa: BLE001 - 接线失败不拖垮面板创建
            logger.debug(f"[system-subagent] 面板构造钩子失败: {e}")


class _RunScrollArea(QScrollArea):
    """行区滚动容器：高度由内容（上限内）决定，超出走内部滚轮。

    QScrollArea 默认 sizeHint 依赖内部 widgetSize 缓存（只在 resize 时刷新），
    动态增删行后返回滞后值乃至 0，宿主高度链会拿到错误面板高度。这里按显式
    目标高（面板根据_行布局自然高与上限算出）返回 sizeHint，与缓存无关。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._target_height = 0

    def set_target_height(self, height: int) -> None:
        height = max(0, int(height))
        if self._target_height == height:
            return
        self._target_height = height
        self.updateGeometry()

    def target_height(self) -> int:
        return self._target_height

    def sizeHint(self):  # noqa: N802 - Qt 命名
        return QSize(super().sizeHint().width(), self._target_height)

    def minimumSizeHint(self):  # noqa: N802 - Qt 命名
        # 默认最小值会搒住折叠动画（把滚动区压不刐 0）
        return QSize(0, 0)


@dataclass
class _ViewState:
    """只随运行中的任务迁卡，不持有旧卡控件。"""

    manual_collapsed: bool | None = None


class SubAgentRunPanel(QWidget):
    """子智能体运行态面板：列表统一收放。"""

    # 面板可见高度变化 → 宿主（MessageCard）重算卡片高度与外层锚定
    heightChanged = pyqtSignal()
    # 行内「进入会话」（task_id, agent_name）
    enterSessionRequested = pyqtSignal(str, str)
    # 行内「停止」（task_id）
    stopRequested = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._rows: Dict[str, AgentTaskRow] = {}
        # 完成行 FIFO 序（完成时刻序，非插入序）：超 MAX_FINISHED_ROWS 淘汰最老
        self._finished_order: List[str] = []
        self._view_state = _ViewState()
        self._collapsed = False
        self._tabbed = False
        self._rotation_angle = 0

        # 旋转与耗时都以「有运行中行且面板可见」为门控：不可见时零回调。
        self._rotation_timer = LoopTimer(self, _ROTATION_TICK_MS, self._tick_rotation, gate=self._needs_tick)
        self._time_timer = LoopTimer(self, 1000, self._tick_elapsed, gate=self._needs_tick)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # ── 头部：图标 + 标题 + 统计 + 折叠按钮 ──
        self._header = InlinePanelHeader("子代理", "设置-subagent", self, summary_beside_title=False)
        self._total = QLabel(self._header)
        self._total.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout = self._header.layout()
        header_layout.insertWidget(header_layout.indexOf(self._header._title_label) + 1, self._total)
        self._header._extra_label.setMinimumWidth(1)
        self._style_header()
        self._collapse_btn = self._header.disclosure
        self._header.clicked.connect(self._on_collapse_clicked)
        self._header.set_expanded(True)
        layout.addWidget(self._header)

        # ── 行容器（展开态可见；超过面板上限时内部滚动，滚轮滚动）──
        self._body_wrap = QWidget(self)
        self._body_wrap.setObjectName("subAgentRunBody")
        self._body_layout = QVBoxLayout(self._body_wrap)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(0)

        self._scroll = _RunScrollArea(self)
        self._scroll.setObjectName("subAgentRunScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        viewport = self._scroll.viewport()
        if viewport is not None:
            viewport.setAutoFillBackground(False)
        install_fast_wheel(self._scroll)
        self._apply_scroll_style()
        self._scroll.setWidget(self._body_wrap)
        layout.addWidget(self._scroll)

        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._notify_height)
        self._motion = DisclosureMotion(self._scroll, self._notify_height, self._settled)
        self._motion.progressChanged.connect(self._collapse_btn.set_progress)
        self._collapse_btn.set_progress(1.0)

        self.hide()  # 无任务整区隐藏
        _notify_panel_created(self)

    # ── 样式 / 高度 ──

    def _apply_scroll_style(self) -> None:
        """行区滚动容器样式：透明底 + 细滚动条（主题刷新时随 Colors 重建）。"""
        self._scroll.setStyleSheet("""
            QScrollArea#subAgentRunScroll { background: transparent; border: none; }
            QScrollArea#subAgentRunScroll > QWidget, QWidget#subAgentRunBody { background: transparent; }
        """)
        bar = self._scroll.verticalScrollBar()
        if bar is not None:
            bar.setStyleSheet(get_unified_scrollbar_style(5))

    def _sync_scroll_height(self) -> None:
        """行区高度 = min(行高之和, 面板上限 - 头部高 - 间距)。

        不读 _body_layout.sizeHint：刚 addWidget 的行在已显示的父上会短暂
        hidden，layout.sizeHint 把它们按 0 算（事件循环后才恢复），目标高
        会被误设为 0 压在底部。行自身 sizeHint 与显隐无关。
        """
        rows = list(self._rows.values())
        if not rows:
            natural = 0
        else:
            row_spacing = max(0, int(self._body_layout.spacing()))
            natural = sum(max(0, int(r.sizeHint().height())) for r in rows) + row_spacing * (len(rows) - 1)
        header_h = int(self._header.sizeHint().height())
        lay = self.layout()
        lay_spacing = max(0, int(lay.spacing())) if lay is not None else 0
        max_body = max(0, _MAX_PANEL_HEIGHT - header_h - lay_spacing)
        self._scroll.set_target_height(min(natural, max_body))
        # QScrollArea(widgetResizable) 按内容控件的最小尺寸定滚动范围（不看
        # sizeHint）：普通 layout 的最小高放不下整列行，需把内容最小高钉到
        # 行自然高，超出视口时才能滚
        if self._body_wrap.minimumHeight() != natural:
            self._body_wrap.setMinimumHeight(natural)

    # ── 公共查询 ──

    def has_task(self, task_id: str) -> bool:
        """该任务是否已有行（补历史数据去重用）。"""
        return task_id in self._rows

    def task_ids(self) -> List[str]:
        return list(self._rows.keys())

    def inline_tab(self):
        if not self._rows:
            return None
        running = sum(row.is_running for row in self._rows.values())
        failed = sum(row.failed for row in self._rows.values())
        marker = ""
        if failed:
            marker = f'<span style="color:{Colors.SYNTAX_ERROR}">{failed} 异常</span>'
        return dict(
            title="子代理",
            icon="设置-subagent",
            count=str(len(self._rows)),
            extra=marker,
            live=bool(running or failed),
            failed=bool(failed),
            summary=self._total.accessibleDescription(),
            open=not self._collapsed,
        )

    def set_tabbed(self, tabbed):
        self._tabbed = tabbed
        for row in self._rows.values():
            row.set_inline(tabbed)
        self._sync_scroll_height()
        self._header.setVisible(not tabbed)
        self._motion.set_expanded(tabbed or not self._collapsed, animate=False)

    def is_collapsed(self) -> bool:
        return self._collapsed

    def restore_task_view(self, task_id: str, previous: _ViewState | None) -> _ViewState:
        """迁卡后沿用手动折叠偏好。"""
        if previous is not None and self._view_state.manual_collapsed is None:
            self._view_state.manual_collapsed = previous.manual_collapsed
        return self._view_state

    # ── 数据入口 ──

    def add_task(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        model_name: str = "",
        elapsed_seconds: int = 0,
        current_task_id: str = "",
    ) -> None:
        """添加运行中任务行；已存在则只补模型名（保留已有统计，重开不重置）。

        elapsed_seconds：迁卡补投影时传任务已运行秒数，新行回拨计时起点，
        保证「跟最新卡」后耗时连续不归零（与 show_completed_task 同语义）。
        current_task_id：当前轮次的 task_id（行 key 是子线程 id，追问换 turn 不换行）。
        """
        existing = self._rows.get(task_id)
        if existing is not None:
            if model_name:
                existing.set_model_name(model_name)
            self._emit_height()
            return

        row = AgentTaskRow(
            task_id,
            agent_name,
            task_description,
            model_name,
            self._body_wrap,
            current_task_id=current_task_id,
            inline=self._tabbed,
        )
        row.enter_session_requested.connect(self._on_row_enter_session)
        row.stop_requested.connect(self._on_row_stop)
        self._rows[task_id] = row
        self._body_layout.addWidget(row)

        if elapsed_seconds > 0:
            import time as _time

            row._start_time = _time.time() - elapsed_seconds
            mins, secs = divmod(int(elapsed_seconds), 60)
            row.time_label.setText(f"{mins:02d}:{secs:02d}")

        ctx_info = self._resolve_context_info(model_name)
        if ctx_info:
            row.set_context_info(ctx_info)

        self._sync_running_row()

    def _sync_running_row(self) -> None:
        self._set_collapsed(bool(self._view_state.manual_collapsed))
        self._sync_visibility()
        self._update_stats()
        self._start_ticks()
        # 首行决定挂载高度。并发新增的其余行共用一次外层布局和滚动锚点补偿。
        if len(self._rows) == 1:
            self._emit_height()
        else:
            # 滚动范围必须立即与新行一致，延后内部几何会在首次展开时丢失末行锚点。
            self._sync_scroll_height()
            self._motion.refresh_target()
            if not self._layout_timer.isActive():
                self._layout_timer.start(0)

    def finish_task(self, task_id: str, success: bool = True) -> None:
        """全部完成时仅自动模式收起。"""
        row = self._rows.get(task_id)
        if row is None:
            return
        row.finish(success)
        if task_id not in self._finished_order:
            self._finished_order.append(task_id)
        self._enforce_finished_fifo()
        self._update_stats()
        if self._has_running():
            # 结束单行只更新状态和标题。最后一行负责同步结算高度与折叠动画。
            if not self._layout_timer.isActive():
                self._layout_timer.start(0)
            return
        self._stop_ticks()
        if self._view_state.manual_collapsed is None:
            self._set_collapsed(True, animate=True)
        self._emit_height()

    def reopen_task(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        model_name: str = "",
        elapsed_seconds: int = 0,
        current_task_id: str = "",
    ) -> None:
        """同一子代理续聊：复用已有行并切回运行中（不新增子代理行）。

        行 key 是子线程 thread_id，追问/重试/恢复换的是 current_task_id。
        行不存在（新卡/已淘汰）时退化为 add_task。
        """
        row = self._rows.get(task_id)
        if row is None:
            self.add_task(
                task_id,
                agent_name,
                task_description,
                model_name,
                elapsed_seconds,
                current_task_id=current_task_id,
            )
            return
        row.reopen(task_description, model_name, current_task_id)
        if task_id in self._finished_order:
            self._finished_order = [tid for tid in self._finished_order if tid != task_id]
        self._sync_running_row()

    def add_tool_call(self, task_id: str, tool_name: str = "", args: Optional[dict] = None) -> None:
        """记录一次工具调用（只推进计数，工具名/参数在详情里不展示）。"""
        row = self._rows.get(task_id)
        if row is not None:
            row.increment_tool_count()

    def set_task_tool_count(self, task_id: str, count: int) -> None:
        """直接设定工具调用次数（迁卡后按桥里的累计值对齐，不做增量累加）。"""
        row = self._rows.get(task_id)
        if row is not None:
            row.set_tool_count(count)

    def set_task_context(self, task_id: str, info: str) -> None:
        """设置任务的上下文用量文字（如 ``12.5K tokens``）。"""
        row = self._rows.get(task_id)
        if row is not None:
            row.set_context_info(info)

    def set_task_status(self, task_id: str, text: str) -> None:
        """设置运行期提示（如 API 重试进度）；空串清除。"""
        row = self._rows.get(task_id)
        if row is not None:
            row.set_status_hint(text)

    def set_task_delivery_status(self, task_id: str, text: str) -> None:
        """设置已完成任务的结果投递状态。"""
        row = self._rows.get(task_id)
        if row is not None:
            row.set_delivery_status(text)

    def set_task_model(self, task_id: str, model_name: str) -> None:
        """运行中补设模型名（派发时还拿不到配置的场景）。"""
        row = self._rows.get(task_id)
        if row is not None and model_name:
            row.set_model_name(model_name)

    def remove_task(self, task_id: str) -> None:
        """移除单行（FIFO 淘汰 / 新批次清理已完成任务时用，全链清理）。"""
        row = self._rows.pop(task_id, None)
        if row is None:
            return
        self._finished_order = [tid for tid in self._finished_order if tid != task_id]
        self._body_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._sync_visibility()
        self._update_stats()
        self._emit_height()

    def _enforce_finished_fifo(self) -> None:
        """完成行 FIFO 淘汰：超 MAX_FINISHED_ROWS 时清最老完成行（remove_task 全链）。"""
        overflow = len(self._finished_order) - MAX_FINISHED_ROWS
        if overflow <= 0:
            return
        for task_id in self._finished_order[:overflow]:
            self.remove_task(task_id)

    def clear(self) -> None:
        """清空全部行并隐藏面板（会话切换 / 插件卸载）。"""
        for row in self._rows.values():
            self._body_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._rows.clear()
        self._finished_order.clear()
        self._rotation_angle = 0
        self._sync_visibility()
        self._update_stats()
        self._emit_height()

    # ── 历史回填（会话重载）──

    def restore_items(self, items: List[Dict[str, Any]]) -> None:
        """按历史条目重建已完成行（会话重载路径，幂等）。

        行数据来自工具结果落库的 task_ids（插件 loader 查表整理成 item），
        与运行态投影（桥接层 ``add_task``）互不重叠：本方法只补已完成行。

        Args:
            items: [{task_id, agent_name, description, model_name?, tool_call_count?,
                     elapsed_seconds?, context_usage?, success?}, ...]
        """
        changed = False
        for item in items or []:
            if not isinstance(item, dict):
                continue
            task_id = str(item.get("task_id") or "")
            if not task_id or task_id in self._rows:
                continue
            self.show_completed_task(
                task_id,
                str(item.get("agent_name") or ""),
                str(item.get("description") or ""),
                model_name=str(item.get("model_name") or ""),
                tool_call_count=int(item.get("tool_call_count") or 0),
                elapsed_seconds=int(item.get("elapsed_seconds") or 0),
                context_usage=str(item.get("context_usage") or ""),
                success=bool(item.get("success", True)),
                current_task_id=str(item.get("current_task_id") or ""),
                _batch=True,
            )
            changed = True
        if changed:
            self._sync_completed_rows()

    def show_completed_task(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        model_name: str = "",
        tool_call_count: int = 0,
        elapsed_seconds: int = 0,
        context_usage: str = "",
        success: bool = True,
        current_task_id: str = "",
        *,
        _batch: bool = False,
    ) -> None:
        """补一条已完成任务行（会话重载 / 历史回看）。

        Args:
            success: 是否成功完成（失败/中止的行显示 ❌）
            current_task_id: 该子线程最新轮次的 task_id（进入会话/停止按此定位）
        """
        if task_id in self._rows:
            return
        import time as _time

        row = AgentTaskRow(
            task_id,
            agent_name,
            task_description,
            model_name,
            self._body_wrap,
            current_task_id=current_task_id,
            inline=self._tabbed,
        )
        row.enter_session_requested.connect(self._on_row_enter_session)
        row.stop_requested.connect(self._on_row_stop)
        self._rows[task_id] = row
        self._body_layout.addWidget(row)

        row.set_tool_count(tool_call_count)
        if elapsed_seconds > 0:
            row._start_time = _time.time() - elapsed_seconds
            mins, secs = divmod(int(elapsed_seconds), 60)
            row.time_label.setText(f"{mins:02d}:{secs:02d}")
        if model_name:
            row.set_model_name(model_name)
        if context_usage:
            row.set_context_info(context_usage)
        row.finish(success=success)
        if task_id not in self._finished_order:
            self._finished_order.append(task_id)
        self._enforce_finished_fifo()
        if not _batch:
            self._sync_completed_rows()

    def _sync_completed_rows(self):
        if self._view_state.manual_collapsed is None and not self._has_running():
            self._set_collapsed(True)
        self._sync_visibility()
        self._update_stats()
        self._emit_height()

    # ── 视觉刷新 ──

    def refresh_style(self) -> None:
        """主题切换：头部、行区滚动容器与所有行重放固定 QSS（宿主在主题切换时调用）。"""
        try:
            self._header.refresh_style()
            self._style_header()
            self._apply_scroll_style()
            for row in self._rows.values():
                row.refresh_row_style()
            self._update_stats()
            self._emit_height()
        except RuntimeError:
            pass

    # ── 内部：折叠 / 可见性 / 统计 ──

    def _on_collapse_clicked(self) -> None:
        self._view_state.manual_collapsed = not self._collapsed
        self._set_collapsed(self._view_state.manual_collapsed, animate=True)

    def _set_collapsed(self, collapsed: bool, animate: bool = False) -> None:
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        self._header.set_expanded(not collapsed)
        self._update_stats()
        if not self._tabbed:
            self._motion.set_expanded(not collapsed, animate=animate)

    def _settled(self, expanded: bool) -> None:
        if expanded:
            self._tick_elapsed()

    def _sync_visibility(self) -> None:
        if not self._rows:
            self._view_state = _ViewState()
            self._stop_ticks()
            self._set_collapsed(False)
        self.setVisible(bool(self._rows))

    def _style_header(self) -> None:
        size = type_size(10)
        height = size + 6
        self._total.setFixedHeight(height)
        self._total.setMinimumWidth(height)
        self._total.setStyleSheet(f"""
            QLabel {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_SECONDARY};
                border-radius: {height // 2}px; font-size: {size}px; padding: 0 3px; }}
        """)
        extra = self._header._extra_label
        extra.setTextFormat(Qt.TextFormat.RichText)
        extra.setStyleSheet(f"font-size: {type_size(11)}px; color: {Colors.TEXT_SECONDARY};")

    def _update_stats(self) -> None:
        running = sum(r.is_running for r in self._rows.values())
        failed = sum(r.failed for r in self._rows.values())
        done = len(self._rows) - running - failed
        counts = ((running, "执行中"), (done, "已完成"), (failed, "异常"))
        summary = "  ·  ".join(f"{n} {label}" for n, label in counts if n)
        self._total.setText(str(len(self._rows)))
        self._total.setAccessibleDescription(summary)
        # 统计优先保留异常数。按实际字号预留标题、图标、按钮和间距。
        extra = self._header._extra_label
        room = self.width() - (self._header.sizeHint().width() - extra.sizeHint().width())
        short = f"{failed} 异常" if failed else f"{running} 执行中" if running else f"{done} 已完成"
        parts = []
        if running:
            parts.append(f"{running} 运行中")
        if done:
            parts.append(f"{done} 已完成")
        if failed:
            parts.append(f"{failed} 异常")
        compact = [part for part in parts if "已完成" not in part]
        gap = "  ·  "
        choices = (gap.join(parts), gap.join(compact), short)
        visible = next((s for s in choices if s and extra.fontMetrics().horizontalAdvance(s) <= room), "")
        visible = visible.replace(gap, "&nbsp; · &nbsp;")
        if failed:
            visible = visible.replace(
                f"{failed} 异常", f'<span style="color:{Colors.SYNTAX_ERROR}">{failed} 异常</span>'
            )
        self._header.set_extra(visible, description=summary)
        extra.setToolTip("")
        self._header.setToolTip("")
        self._collapse_btn.setToolTip("")

    def resizeEvent(self, a0) -> None:
        super().resizeEvent(a0)
        if a0 is not None and a0.size().width() != a0.oldSize().width():
            self._update_stats()
            if self._rows:
                self._emit_height()

    def _emit_height(self) -> None:
        self._layout_timer.stop()
        self._sync_scroll_height()
        self._motion.refresh_target()
        self._notify_height()

    def _notify_height(self) -> None:
        """上报高度变化：先清 QBoxLayout 的 sizeHint 缓存，宿主读到的才是新值。"""
        try:
            self._body_layout.invalidate()
            self._body_wrap.updateGeometry()
            lay = self.layout()
            if lay is not None:
                lay.invalidate()
            self.updateGeometry()
            self.heightChanged.emit()
        except RuntimeError:
            pass

    # ── 内部：动画节拍 ──

    def _needs_tick(self) -> bool:
        return (self._tabbed or not self._collapsed) and self._has_running()

    def _has_running(self) -> bool:
        return any(r.is_running for r in self._rows.values())

    def _start_ticks(self) -> None:
        if not self._rotation_timer.running:
            self._rotation_timer.start()
        if not self._time_timer.running:
            self._time_timer.start()

    def _stop_ticks(self) -> None:
        self._rotation_timer.stop()
        self._time_timer.stop()

    def _tick_rotation(self) -> None:
        if not self._needs_tick():
            return
        self._rotation_angle = (self._rotation_angle + 12) % 360
        for row in self._rows.values():
            row.set_rotation_angle(self._rotation_angle)

    def _tick_elapsed(self) -> None:
        # 完成行冻结：文本完成后永不变（row.update_elapsed 内部亦有 _is_finished
        # 早退），此处跳过遍历调用，消除每秒对几十个完成行的无效轮询。
        for row in self._rows.values():
            if row.is_running:
                row.update_elapsed()

    # ── 内部：行信号 ──

    def _on_row_enter_session(self, task_id: str) -> None:
        row = self._rows.get(task_id)
        # 行 key 是子线程 id；进入会话按当前轮次的 task_id 定位日志
        turn_id = (getattr(row, "current_task_id", "") or task_id) if row is not None else task_id
        self.enterSessionRequested.emit(turn_id, row.agent_name if row else "")

    def _on_row_stop(self, task_id: str) -> None:
        row = self._rows.get(task_id)
        turn_id = (getattr(row, "current_task_id", "") or task_id) if row is not None else task_id
        self.stopRequested.emit(turn_id)

    @staticmethod
    def _resolve_context_info(model_name: str) -> str:
        """从模型名推断上下文窗口文字（与旧浮动卡同口径）。"""
        if not model_name:
            return ""
        try:
            from drifox_zero.sdk import get_model_capabilities

            caps = get_model_capabilities(model_name)
            ctx_limit = caps.get("context_limit", 0) or caps.get("max_context_tokens", 0) or 0
            if ctx_limit:
                if ctx_limit >= 1000000:
                    return f"{ctx_limit // 1000000}M 上下文"
                if ctx_limit >= 1000:
                    return f"{ctx_limit // 1000}K 上下文"
                return f"{ctx_limit} 上下文"
        except Exception:
            pass
        name_lower = model_name.lower()
        if "128k" in name_lower or "claude-3" in name_lower:
            return "200K 上下文"
        if "gemini" in name_lower:
            return "1M 上下文"
        if "gpt-4" in name_lower or "gpt4" in name_lower:
            return "128K 上下文"
        return ""

    def showEvent(self, a0) -> None:
        """可见性恢复时补报一次高度（挂载/切卡导致的占高变化没有数据路径可 emit）"""
        super().showEvent(a0)
        if self._has_running():
            self._start_ticks()
        self._emit_height()
