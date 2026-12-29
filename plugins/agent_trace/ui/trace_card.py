# -*- coding: utf-8 -*-
"""agent_trace.TraceCardWidget — 主容器卡片（full 容器，v4）。

布局对齐 Chrome DevTools **Network** 面板（顶部工具条 / 概览条各自独立一行，
下方「列表 + 详情」并排）：

    ┌──────────────────────────────────────────────────────────────┐
    │ ● 记录中 23 条  [全部][系统][用户][钩子][助手][工具]   🔍 搜索 │ 工具条 44px
    │                                      [Duration] ⌫ │
    ├──────────────────────────────────────────────────────────────┤
    │  0s      2.5s      5.0s      7.5s     10.2s                   │ 时间线（全宽）
    │  Input ▓▓▓▓░░░░▓▓▓▓▓▓▓▓░░░░░░░░                              │
    │  Model    ░░░▓▓▓▓▓▓▓░░░░▓▓▓▓▓░░                               │
    │  Tools          ░░▓▓░░░▓▓░░░▓▓░                               │
    ├───────────────────────────────────┬──────────────────────────┤
    │ Name │ Type │ Size │ Time │ Water │  详情（按类型给 tab）     │
    │ ▓▓▓▓ │ TOOL │ 1.2kB│ 830ms│ ▬▬▬   │  Request/Response/…      │
    ├───────────────────────────────────┴──────────────────────────┤
    │ 23 条 · 已筛选 8  │ LLM 4.2s │ 工具 8.1s │ 总计 12.3s        │ 汇总栏
    └──────────────────────────────────────────────────────────────┘

v4 相对 v3 的变化：
- **工具条独占一行**（过滤 chips + 搜索 + 视图切换）。
- **时间线独占一行且横跨全宽**（v3 挤在左栏顶部，宽度只有一半）。
- **列表与详情同一行**（水平 splitter）。
- 列表升级为 Network 风格多列表格（Name/Type/Size/Time/Waterfall + 排序）。
- 详情按条目类型动态给出 tab（System Prompt / Tools Schema / Request /
  Response / Timing …），不再是所有条目都套 Summary/Preview/Raw/Source。
- 所有颜色走 :class:`ThemePalette`：修「深色主题下 Input/Model/Tools 与刻度
  是黑字」（主题色是 rgba 字符串，旧代码直接 ``QColor(...)`` 解析失败返回黑）。

v3 保留：**多标签页隔离** —— 每个对话标签页有独立 backend；
:class:`TraceCollectorHub` 为每个窗口持有一个常驻 collector 后台持续收集
（切走也在记 timing），卡片 showEvent / ``EV_TAB_SWITCHED`` 时切换到对应
collector。
"""

from __future__ import annotations

import time
import weakref
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from PyQt5.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QKeySequence, QPainter
from PyQt5.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QShortcut,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from drifox_zero.sdk import SearchLineEdit

from .detail_panel import DetailPanel
from .request_inspector import RequestInspector
from .timeline_panel import MODE_DURATION, MODE_EQUAL, MODE_TOKEN, TimelinePanel
from .trace_collector import TraceCollector, TraceCollectorHub
from .trace_models import (
    EntryKind,
    ThemePalette,
    TraceRecord,
    format_duration,
    merge_overlapping,
    time_bounds,
    with_alpha,
)
from .turn_list_widget import TurnListWidget

from drifox_zero.sdk import tool_registry_api

TOP_BAR_H = 54
BOTTOM_BAR_H = 30

# 卡片窄于此值时隐藏底部汇总栏：统计文本自然宽 ~300px，再窄只会挤压列表/详情
_FOOTER_HIDE_BELOW = 420

_PLUGIN_NAME = "agent_trace"

# 类型过滤 chips 已下放到 TurnListWidget（时间线下方、列表上方），顶栏不再承载


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。"""
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


def _fox_status(session_id):
    """可选服务不缓存句柄，插件换代或卸载后下个心跳立即重取。"""
    if session_id:
        try:
            from collections.abc import Mapping

            from drifox_zero.sdk import pool_for

            pool = pool_for(surface="ui") if callable(pool_for) else None
            key = "service.fox-runtime:summary"
            if isinstance(pool, Mapping) and key in pool and (row := pool[key](session_id)):
                return (
                    f"最近一次 Fox 运行 · {row['steps']} 步 · 已使用许可 {row['consumed']} 次 · "
                    f"拒绝 {row['denied']} 次 · 已核验 {row['verified']} 项 · 复用读取 {row['reused']} 次"
                )
        except Exception:
            pass
    return ""


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面（实现见 sdk.tool_registry_api）。"""
    return tool_registry_api(kind, module_globals=globals())

# 插件级常驻 hub（模块级单例）：collector 生命周期与卡片 widget 解耦。
#
# 卡片 widget 会在 hide→show 循环、方位迁移、插件热重载时被销毁重建（实测
# cm_wid 指纹变化）。hub 原先挂在 widget 上（TraceCollectorHub(self)），
# widget 一销毁 collector 陪葬：in-flight 工具的 timing/tail 清零、对话流订阅
# 断开，重建窗口期执行的工具在正式落盘前列表无此条目（长工具期间「条目出现
# 慢」）；每次重建还附带一次长会话全量投影（watchdog 542ms 阻塞来源之一）。
# 共享 hub 让 collector 跨 widget 生命周期常驻：重建卡片只换绑信号，数据与
# 计时连续。已关闭窗口的 collector 由 cleanup_closed 在切换时回收。
# 模块顶层直接绑 import 模块级函数引用（运行时不再做 `from . import`），
# 避免热重载后运行期相对导入撞见不同代插件包而抛 ImportError / 查到不同 hub。
import importlib as _importlib

_get_shared_hub_factory = _importlib.import_module(__package__ + ".trace_collector").get_process_shared_hub


def _shared_hub() -> TraceCollectorHub:
    return _get_shared_hub_factory()


class _StatusDot(QWidget):
    """状态指示点：绿=空闲/完成，金=有 in-flight，红=最近有失败。"""

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setFixedSize(8, 8)
        self._pal = ThemePalette()
        self._state = "idle"

    def set_palette(self, pal: ThemePalette) -> None:
        self._pal = pal
        self.update()

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            c = QColor(
                self._pal.danger
                if self._state == "error"
                else (self._pal.warning if self._state == "busy" else self._pal.success)
            )
            p.setPen(Qt.NoPen)
            p.setBrush(with_alpha(c, 90))
            p.drawEllipse(self.rect().adjusted(-2, -2, 2, 2))
            p.setBrush(c)
            p.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        finally:
            p.end()


class TraceCardWidget(QWidget):
    """轨迹主组件（浮动卡片，container='full'）。"""

    # ⚠️ 必须是 Signal：UIPluginRegistry._show_floating_card 会对 closed.connect(...)
    closed = pyqtSignal(str)

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._ctx: Dict[str, Any] = {}
        self._ctx_provider: Optional[Any] = None
        self._hub = _shared_hub()
        self._collector: Optional[TraceCollector] = None
        self._active_wid: str = ""
        # 当前展示的 session_id（同窗口幂等判据 —— 见 _switch_collector）
        self._active_sid: str = ""
        self._context_tokens: int = 0
        self._context_limit: int = 0
        self._pal = ThemePalette()
        self._fs = 13
        self._aux_dirty = False  # 有 O(N) 辅助刷新待补（见 _flush_aux_refresh）
        # (widget, 原最小宽)：卡片可见期间临时放开的宿主对话区下限（_relax_chat_min_width）
        self._chat_min_saved: Optional[Tuple[QWidget, int]] = None
        self._card_bus_bindings = []
        self._build_ui()
        self._build_timer()

    # ──────────────────── 搭建 ────────────────────

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        self.setObjectName("traceWorkbench")
        self.setAttribute(Qt.WA_StyledBackground)
        outer.setContentsMargins(16, 8, 16, 6)
        outer.setSpacing(10)

        # ① 工具条（独占一行）
        outer.addWidget(self._build_top_bar())

        # ② 时间线（独占一行，全宽）
        self._timeline_frame = QFrame(self)
        self._timeline_frame.setObjectName("traceSurface")
        tl = QVBoxLayout(self._timeline_frame)
        tl.setContentsMargins(16, 9, 16, 3)
        tl.setSpacing(5)
        ruler = QHBoxLayout()
        ruler.setContentsMargins(0, 0, 0, 0)
        heading = QLabel("调用时间线", self._timeline_frame)
        heading.setObjectName("traceSectionTitle")
        ruler.addWidget(heading)
        ruler.addStretch()
        for btn in (self._duration_btn, self._token_btn):
            ruler.addWidget(btn)
        tl.addLayout(ruler)
        self._timeline = TimelinePanel(self._timeline_frame)
        tl.addWidget(self._timeline)
        outer.addWidget(self._timeline_frame)

        # ③ 列表 + 详情（同一行）
        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setHandleWidth(6)
        splitter.setChildrenCollapsible(True)
        self._turn_list = TurnListWidget(splitter)
        # 无宽度下限：显式置 0 压过内部布局的 minimumSizeHint，允许拖到任意窄
        self._turn_list.setMinimumWidth(0)
        self._detail = DetailPanel(splitter)
        self._detail.setMinimumWidth(0)
        splitter.addWidget(self._turn_list)
        splitter.addWidget(self._detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        # 默认给列表更多宽度（详情一展开就吃掉 37% 宽会让 Name 列被压得很窄），
        # 要看详情再往左拖
        splitter.setSizes([650, 450])
        outer.addWidget(splitter, 1)
        self._input_view = None
        self._body_layout = outer
        self._splitter = splitter
        self._detail_sizes: Optional[List[int]] = None  # 详情收起前的宽度（展开时恢复）
        self._detail.hide()  # 初始无选中 → 详情收起，点选条目再展开

        # ④ 汇总栏
        outer.addWidget(self._build_bottom_bar())

        # 信号
        self._turn_list.recordSelected.connect(self._on_record_selected)
        self._timeline.recordClicked.connect(self._on_record_clicked)
        self._timeline.rangeSelected.connect(self._turn_list.set_time_range)
        self._timeline.rangeCleared.connect(self._turn_list.clear_time_range)
        self._turn_list.timeRangeCleared.connect(self._timeline.clear_range)
        self._turn_list.errorCountChanged.connect(self._on_error_count_changed)
        self._turn_list.cleared.connect(self._on_detail_dismissed)
        self._turn_list.turnFilterChanged.connect(self._on_turn_filter_changed)
        self._turn_list.branchRequested.connect(self._on_branch_requested)
        self._detail.toolsRequested.connect(self._refresh_tools)
        self._detail.dismissRequested.connect(self._on_detail_dismissed)
        self._detail.turnFilterRequested.connect(self._turn_list.set_turn_filter)
        self._search_box.textChanged.connect(self._turn_list.set_search)
        self._search_box.searchSignal.connect(self._on_search_enter)
        self._turn_list.searchCleared.connect(self._search_box.clear)
        self._search_box.installEventFilter(self)
        # Ctrl+F 聚焦搜索（装在整个卡片上：焦点在列表/详情时都能一键跳过来）
        act = QShortcut(QKeySequence.Find, self)
        act.setContext(Qt.WidgetWithChildrenShortcut)
        act.activated.connect(self._focus_search)

    def _build_top_bar(self) -> QWidget:
        bar = QFrame(self)
        bar.setFixedHeight(TOP_BAR_H)
        bar.setObjectName("agentTraceTopBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(12)
        self._heading = QLabel("消息检查器", bar)
        self._heading.setObjectName("traceHeading")
        layout.addWidget(self._heading)
        switch = QFrame(bar)
        switch.setObjectName("traceViewSwitch")
        nav = QHBoxLayout(switch)
        nav.setContentsMargins(3, 3, 3, 3)
        nav.setSpacing(2)
        self._views = QButtonGroup(switch)
        self._views.setExclusive(True)
        self._list_btn = QPushButton("消息轨迹", switch)
        self._input_btn = QPushButton("最近模型输入", switch)
        for btn in (self._list_btn, self._input_btn):
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.PointingHandCursor)
            self._views.addButton(btn)
            nav.addWidget(btn)
        self._list_btn.setChecked(True)
        self._input_btn.setToolTip("检查本会话最近一次采集到的模型请求")
        self._input_btn.toggled.connect(self._toggle_input)
        switch.setFixedHeight(36)
        layout.addWidget(switch, 0, Qt.AlignVCenter)
        layout.addStretch(1)

        # 宽度模式三态（互斥）：等宽（默认）/ Duration（时间比例）/ Token（token 占比）
        # ⚠️ 三者互斥：两个都开会让宽度语义无定义，互斥靠 _on_mode_toggled 取消另一个。
        self._duration_btn = QPushButton("按耗时", bar)
        self._duration_btn.setCheckable(True)
        self._duration_btn.setChecked(False)
        self._duration_btn.setFixedHeight(26)
        self._duration_btn.setCursor(Qt.PointingHandCursor)
        self._duration_btn.setToolTip("开：条带宽度按真实时间比例（与 Token 互斥）；关：等宽铺满")
        self._duration_btn.toggled.connect(self._on_mode_toggled)

        self._token_btn = QPushButton("按 Token", bar)
        self._token_btn.setCheckable(True)
        self._token_btn.setChecked(False)
        self._token_btn.setFixedHeight(26)
        self._token_btn.setCursor(Qt.PointingHandCursor)
        self._token_btn.setToolTip("开：条带宽度按 token 占比（与 Duration 互斥）；关：等宽铺满")
        self._token_btn.toggled.connect(self._on_mode_toggled)

        self._search_box = SearchLineEdit(bar)
        self._search_box.setPlaceholderText("搜索内容 / 工具名…")
        # 宽度封顶 220，不设下限（QLayout 链上 min 0 压不住 hint，交给外层裁剪）
        self._search_box.setMaximumWidth(220)
        self._search_box.setFixedHeight(32)
        self._search_box.setClearButtonEnabled(True)
        layout.addWidget(self._search_box)
        return bar

    def _toggle_input(self, checked: bool) -> None:
        if checked and self._input_view is None:
            self._input_view = RequestInspector(self)
            self._input_view.set_palette(self._pal)
            self._body_layout.insertWidget(self._body_layout.indexOf(self._splitter) + 1, self._input_view, 1)
        for widget in (self._timeline_frame, self._splitter, self._search_box):
            widget.setVisible(not checked)
        if self._input_view is not None:
            self._input_view.setVisible(checked)
            self._refresh_input()

    def _refresh_input(self) -> None:
        if self._input_view is None:
            return
        sample = self._collector.latest_input if self._collector else None
        source_key = (self._active_wid, self._collector._active_session_id) if self._collector else None
        self._input_view.set_sample(sample if self._input_btn.isChecked() else None, source_key)

    def _build_bottom_bar(self) -> QWidget:
        bar = QFrame(self)
        bar.setFixedHeight(BOTTOM_BAR_H)
        bar.setObjectName("agentTraceBottomBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(0)
        self._dot = _StatusDot(bar)
        self._status_label = QLabel("已就绪", bar)
        layout.addWidget(self._dot)
        layout.addSpacing(5)
        layout.addWidget(self._status_label)
        layout.addSpacing(18)
        self._stats_turns = QLabel("0 条", bar)
        self._stats_time = QLabel("LLM - · 工具 -", bar)
        self._stats_ctx = QLabel("上下文 -", bar)
        self._stats_total = QLabel("", bar)
        widgets = (self._stats_turns, self._stats_time, self._stats_ctx)
        for i, lbl in enumerate(widgets):
            layout.addWidget(lbl)
            if i < len(widgets) - 1:
                sep = QLabel("   |   ", bar)
                sep.setObjectName("agentTraceStatSep")
                sep.setMinimumWidth(0)
                layout.addWidget(sep)
        layout.addStretch(1)
        # 失败计数（列表侧有失败时才显示；点它只看失败）
        self._stats_errors = QLabel("", bar)
        self._stats_errors.hide()
        self._stats_errors.mousePressEvent = self._on_stats_errors_clicked  # type: ignore[method-assign]
        layout.addWidget(self._stats_errors)
        layout.addSpacing(12)
        layout.addWidget(self._stats_total)
        self._bottom_bar = bar
        return bar

    def _build_timer(self) -> None:
        """1s 心跳：in-flight 时长走动（只重绘，不重建）。"""
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_tick)
        # 统计/时间线数据刷新防抖（100ms 合并窗口）：流式期间 recordsUpdated /
        # tailChanged / context_updated 高频到达，而 timeline.set_records /
        # _sync_bounds / _refresh_stats 都是 O(全部记录) 遍历 —— 长会话下逐次
        # 执行就是持续卡顿。列表行本身走增量（append/update），只合并这三样。
        self._aux_timer = QTimer(self)
        self._aux_timer.setSingleShot(True)
        self._aux_timer.setInterval(100)
        self._aux_timer.timeout.connect(self._flush_aux_refresh)

    # ──────────────────── 上下文注入 ────────────────────

    def set_context_provider(self, provider: Any) -> None:
        """拉模型接口（主程序优先调用）：保存 provider 并按需拉取最新上下文。"""
        self._ctx_provider = provider
        self._subscribe_events()
        self._refresh_context()

    def set_context(self, ctx: Dict[str, Any]) -> None:
        """推模型兼容接口（旧主程序 / 冒烟测试）。"""
        self._ctx = dict(ctx or {})
        self._apply_latest_theme()
        main_widget = self._ctx.get("main_widget")
        if main_widget is not None:
            self._switch_collector(main_widget)
        else:
            self._pull_records(keep_selection=False)

    def _subscribe_events(self) -> None:
        """订阅 UIEventBus 的 tab_switched / session_bound（幂等；weakref 防悬挂回调）。"""
        if getattr(self, "_events_subscribed", False):
            return
        weak_self = weakref.ref(self)

        def _on_tab_switched(payload: Dict[str, Any], _ref=weak_self) -> None:
            card = _ref()
            if card is not None:
                card._on_tab_switched(payload)

        subscribed_roles = []
        try:
            ev = _caps("ui.events")
            if ev is not None:
                api = ev()
                api["subscribe"]("tab_switched", _on_tab_switched)
                api["subscribe"]("session_bound", _on_tab_switched)
                subscribed_roles.append("capability")
        except Exception as e:
            logger.debug(f"[agent_trace] 经 ui.events 订阅事件失败，尝试总线: {e}")

        # 即便 capability 订阅成功，collector 内也只做定向窗口过滤；
        # 对测试 FakeMainWidget 或极简宿主，兜底订阅 UIEventBus 并保存句柄以便 close/销毁清理。
        if not subscribed_roles:
            try:
                from drifox_zero.sdk import UIEventBus

                bus = UIEventBus.get_instance()
                bus.subscribe("tab_switched", _on_tab_switched)
                bus.subscribe("session_bound", _on_tab_switched)
                self._card_bus_bindings = [
                    ("tab_switched", _on_tab_switched),
                    ("session_bound", _on_tab_switched),
                ]
            except Exception as e:
                logger.debug(f"[agent_trace] UIEventBus 订阅回退失败: {e}")
        self._events_subscribed = True
        self._card_bus_key = self._ctx.get("window_id") or ""

    def _on_tab_switched(self, payload: Dict[str, Any]) -> None:
        if not self.isVisible():
            return
        wid = str(payload.get("window_id") or "")
        sid = str(payload.get("session_id") or "")
        # 单窗口多会话架构：_active_wid 不变但 session_id 变了，必须重新投影，不能被 wid 短路！
        sid_provider = self._session_id_of(self._ctx.get("main_widget")) if self._ctx.get("main_widget") is not None else ""
        effective_sid = sid or sid_provider
        if wid and wid == self._active_wid and (not effective_sid or effective_sid == self._active_sid):
            return
        self._refresh_context()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._tick_timer.start()
        if self._ctx_provider is not None:
            self._refresh_context()
        # 隐藏期间积压的统计/时间线刷新（_flush_aux_refresh 不可见时会跳过）
        if self._aux_dirty:
            self._flush_aux_refresh()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._tick_timer.stop()
        self._aux_timer.stop()
        super().hideEvent(event)
        # 卡片不可见（用户关闭 / 切回聊天页 / 宿主窗口隐藏）→ 归还对话区宽度下限
        self._restore_chat_min_width()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 响应式汇总栏：卡片足够窄时让位给列表/详情，拉宽自动恢复
        bar = getattr(self, "_bottom_bar", None)
        if bar is not None:
            bar.setVisible(self.width() >= _FOOTER_HIDE_BELOW)
            self._splitter.setOrientation(Qt.Vertical if self.width() < 760 else Qt.Horizontal)
            self._heading.setVisible(self.width() >= 520)
            self._stats_total.setVisible(self.width() >= 760)

    # ──────────────── 宿主对话区宽度联动 ────────────────

    def _relax_chat_min_width(self, main_widget: Any) -> None:
        """卡片可见期间放开宿主对话区 320px 最小宽，隐藏/切走时恢复。

        agent_trace 覆盖整个对话区，聊天流的 setMinimumWidth(320) 只会
        白白卡住 splitter（用户拉宽侧边栏受限）。记录原值并置 0，实际
        下限由卡片自身决定（内部控件均已放开）。恢复走 _restore_chat_min_width。
        """
        if not self.isVisible():
            self._restore_chat_min_width()
            return
        scroll = getattr(main_widget, "chat_scroll_area", None)
        if scroll is None:
            return
        saved = self._chat_min_saved
        if saved is not None and saved[0] is scroll:
            return  # 同一宿主已放开
        self._restore_chat_min_width()  # 切窗口场景：先归还原宿主
        try:
            self._chat_min_saved = (scroll, scroll.minimumWidth())
            scroll.setMinimumWidth(0)
        except RuntimeError:
            self._chat_min_saved = None  # C++ 对象已销毁

    def _restore_chat_min_width(self) -> None:
        """归还临时放开的对话区最小宽；宿主已销毁则静默跳过。"""
        saved = self._chat_min_saved
        if saved is None:
            return
        self._chat_min_saved = None
        try:
            saved[0].setMinimumWidth(saved[1])
        except RuntimeError:
            pass

    def _refresh_context(self) -> None:
        if self._ctx_provider is None:
            return
        try:
            ctx = self._ctx_provider()
        except Exception as e:
            logger.warning(f"[agent_trace] ctx_provider() 失败: {e}")
            return
        if not ctx:
            return
        self._ctx = dict(ctx)
        self._apply_latest_theme()
        main_widget = self._ctx.get("main_widget")
        if main_widget is not None:
            self._switch_collector(main_widget)

    def refresh_style(self) -> None:
        # 隐藏期切换主题后，先从宿主读取新值。首次显示已有相同配色时不重复应用。
        if self._ctx_provider is not None:
            self._refresh_context()
        else:
            self._apply_latest_theme()

    def _apply_latest_theme(self) -> None:
        ctx = self._ctx
        # 🚀 主题/字体指纹未变时跳过全量样式重刷：QSS 重设会触发全面板重绘，
        # 切标签/重复 showEvent 的高频路径纯冗余；主题切换时指纹变化才真刷。
        fp = (
            tuple(sorted((k, str(v)) for k, v in (ctx.get("colors") or {}).items())),
            bool(ctx.get("is_dark", True)),
            int(ctx.get("font_size") or 13),
            str(ctx.get("font_family") or ""),
        )
        if fp == getattr(self, "_theme_fp", None):
            return
        colors = dict(self._ctx.get("colors") or {})
        is_dark = bool(self._ctx.get("is_dark", True))
        # ctx.font_size 是「已应用缩放的像素值」→ 必须 setPixelSize（勿当磅值用）
        self._fs = max(10, int(self._ctx.get("font_size") or 13))
        self._pal = ThemePalette.from_theme(colors, is_dark, font_px=self._fs)

        self._timeline.set_palette(self._pal)
        self._turn_list.set_palette(self._pal)
        self._detail.set_palette(self._pal)
        self._dot.set_palette(self._pal)
        if self._input_view is not None:
            self._input_view.set_palette(self._pal)
        self._style_bars()

        f = QFont(self._pal.font_family)
        f.setPixelSize(self._fs)
        self.setFont(f)
        self._timeline._apply_font(f)
        self._turn_list._apply_font(f)
        self._detail._apply_font(f)
        self._theme_fp = fp

    def _style_bars(self) -> None:
        pal = self._pal
        fs = self._fs
        small = max(10, fs - 2)
        canvas = "#0e141c" if pal.is_dark else "#f1f4f8"
        surface = pal.card_bg.name()
        self.setStyleSheet(
            f"#traceWorkbench {{background: {canvas};}} QWidget {{font-family: '{pal.font_family}';}}"
            f"QFrame#traceSurface, QWidget#traceList, QWidget#traceDetails {{background: {surface}; "
            f"border: 1px solid {pal.q('line', 25)}; border-radius: 10px;}}"
            f"QLabel#traceHeading {{color: {pal.q('text')}; font-size: {fs + 5}px; font-weight: 650;}}"
            f"QLabel#traceSectionTitle {{color: {pal.q('text')}; font-size: {fs + 1}px; font-weight: 600;}}"
            f"QFrame#traceViewSwitch {{background: {surface}; border: 1px solid {pal.q('line', 28)}; border-radius: 9px;}}"
            f"QFrame#traceViewSwitch QPushButton, QFrame#traceSurface QPushButton {{color: {pal.q('text_muted')}; "
            f"border: none; border-radius: 6px; padding: 0 10px; font-size: {fs - 1}px;}}"
            f"QFrame#traceViewSwitch QPushButton:checked, QFrame#traceSurface QPushButton:checked {{"
            f"background: {pal.q('accent', 35)}; color: {pal.q('text')}; font-weight: 600;}}"
            f"QFrame#traceViewSwitch QPushButton:hover, QFrame#traceSurface QPushButton:hover {{background: {pal.q('line', 18)};}}"
        )
        self._search_box.setStyleSheet(
            f"SearchLineEdit {{ background: {surface}; border: 1px solid {pal.q('line', 30)};"
            f"  border-radius: 8px; color: {pal.q('text')};"
            f"  font-family: '{pal.font_family}'; font-size: {max(10, fs - 1)}px; }}"
        )
        bottom = self.findChild(QFrame, "agentTraceBottomBar")
        if bottom is not None:
            bottom.setStyleSheet(
                f"QFrame#agentTraceBottomBar {{ background: transparent;"
                f" border-top: 1px solid {pal.q('border')}; }}"
                f"QFrame#agentTraceBottomBar QLabel {{ color: {pal.q('text_muted')};"
                f"  font-family: '{pal.font_family}'; font-size: {small}px; background: transparent; }}"
            )
        # splitter 手柄透明：详情面板自带底色 + 左分隔线（DetailPanel.paintEvent），
        # 加宽手柄只为拖拽热区，视觉边界交给面板自身
        self._splitter.setStyleSheet("QSplitter::handle:horizontal { background: transparent; }")

    # ──────────────────── collector 切换 ────────────────────

    def _switch_collector(self, main_widget: Any) -> None:
        """切换到目标窗口的常驻 collector（同窗口 + 同会话幂等）。

        ⚠️ 「同窗口直接 return」是有前提的：collector 的数据新鲜度依赖 backend
        信号（``_hook_messages_updated`` / ``tool_*`` / ``stream_*``）。但
        **加载历史会话不走任何 backend 信号** —— 主程序走的是
        ``main_widget.session_manager.set_current_session(session)``，既不发
        ``session_changed``（只有 ``backend.set_current_session`` 才发），也不发
        ``_hook_messages_updated``。结果是：加载完历史会话后没有任何东西驱动
        重新投影，卡片一直停在旧会话上（表现为「轨迹不显示 / 显示的还是上一个
        会话」）。故同窗口分支也必须比对 session_id，变了就重投影。
        """
        wid = getattr(main_widget, "_window_id", "") or ""
        sid = self._session_id_of(main_widget)
        self._relax_chat_min_width(main_widget)
        if wid and wid == self._active_wid and self._collector is not None:
            # 同窗口：collector 常驻且由 backend 信号驱动同步（切走也在记
            # timing），常规链路数据不过期，无需全量重投影（长会话投影是切
            # 标签卡顿主源之一）。仅当 session_id 变化（加载历史会话等静默
            # 切换）才补一次投影 —— 比对是 O(1)，不是性能热点。
            if sid and sid == self._active_sid and getattr(self, "_ui_synced_sid", None) == sid:
                return
            # ⚠️ ``_active_sid`` 只在投影**成功**后才更新。旧实现先赋值再
            # refresh，投影抛异常时 sid 已被污染 → ``_on_tick`` 的判据
            # ``sid != self._active_sid`` 永远为假 → 该会话永不重试
            # （用户报「加载历史会话有时还不刷新」，取决于该会话消息是否
            # 触发投影异常）。异常同时必须就地吞掉：showEvent / 切标签都
            # 会走到这里，抛穿会让宿主的事件处理中断。
            try:
                self._collector.refresh()
            except Exception as e:  # noqa: BLE001 — 投影失败退化为等心跳重试
                logger.warning(f"[agent_trace] 会话切换后重投影失败（等心跳重试）: {e}")
                return
            self._active_sid = sid
            self._ui_synced_sid = sid
            # ⚠️ 必须**主动全量推送**，不能只依赖 collector 的信号：footer 的
            # ``_aggregate_records``（每张消息卡片构建 / 落定补刷时都跑）会在
            # 卡片之前先 refresh 同一个 collector，把它带到目标会话；等这里
            # 再 refresh 时内容已一致 → ``_sync`` 判为「无变化」→ **一个信号
            # 都不发**。而 _active_sid 此刻已更新为新值 → 心跳判据变假 →
            # UI 永久停在上一个会话（用户报「轨迹面板整个不对」，实测卡片
            # 停在刚新建的空会话上：2 条 0 轮、SYSTEM 显示无提示词）。
            self._pull_records(keep_selection=False)
            return

        self._unbind_collector_signals()
        self._unbind_backend_stats_signals()
        self._collector = self._hub.collector_for(main_widget, self._ctx.get("capabilities"))
        self._active_wid = wid if self._collector is not None else ""

        if self._collector is not None:
            # 同上：绑定与全量推送之前先确认投影成功，失败则保持 _active_sid
            # 为旧值（或空串）→ 下次心跳/切标签继续重试。
            try:
                self._collector.refresh()
            except Exception as e:  # noqa: BLE001 — 同上，退化重试
                logger.warning(f"[agent_trace] 切换 collector 后重投影失败（等心跳重试）: {e}")
                self._active_sid = ""
                self._pull_records(keep_selection=False)
                return
            self._active_sid = sid
            self._ui_synced_sid = sid
            self._bind_collector_signals(self._collector)
            self._bind_backend_stats_signals(main_widget)
            self._pull_records(keep_selection=False)
            self._hub.cleanup_closed(self._active_window_ids())
        else:
            # backend 未就绪：清空展示，等下次 show/tab 切换重试
            self._active_sid = ""
            self._pull_records(keep_selection=False)

    @staticmethod
    def _session_id_of(main_widget: Any) -> str:
        """当前窗口 backend 的 session_id；解析不到返回空串（= 不做幂等短路）。"""
        backend = getattr(main_widget, "backend", None)
        if backend is None:
            return ""
        try:
            session = backend.get_current_session()
        except Exception:
            return ""
        return str(getattr(session, "session_id", "") or "")

    def _active_window_ids(self) -> Optional[set]:
        """当前存活的对话窗口 id 集合（能力池不可用时返回 None = 不清理）。"""
        caps = self._ctx.get("capabilities")
        if caps is None or "window.list" not in caps:
            return None
        try:
            return caps["window.list"]()
        except Exception:
            return None

    def _bind_collector_signals(self, c: TraceCollector) -> None:
        c.recordsReset.connect(self._on_records_reset)
        c.recordsAppended.connect(self._on_records_appended)
        c.recordsUpdated.connect(self._on_records_updated)
        c.tailChanged.connect(self._on_tail_changed)
        c.inputCaptured.connect(self._refresh_input)
        c.previewChanged.connect(self._on_preview_changed)

    def _unbind_collector_signals(self) -> None:
        if self._collector is None:
            return
        for sig, slot in (
            ("recordsReset", self._on_records_reset),
            ("recordsAppended", self._on_records_appended),
            ("recordsUpdated", self._on_records_updated),
            ("tailChanged", self._on_tail_changed),
            ("inputCaptured", self._refresh_input),
            ("previewChanged", self._on_preview_changed),
        ):
            try:
                getattr(self._collector, sig).disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    def _bind_backend_stats_signals(self, main_widget: Any) -> None:
        """订阅 backend 的上下文/会话信号（切窗口时与 collector 同步换绑）。"""
        backend = getattr(main_widget, "backend", None)
        if backend is None:
            return
        try:
            if hasattr(backend, "context_updated"):
                backend.context_updated.connect(self._on_context_updated)
        except Exception:
            pass
        try:
            if hasattr(backend, "session_changed"):
                backend.session_changed.connect(self._on_session_changed)
        except Exception:
            pass

    def _unbind_backend_stats_signals(self) -> None:
        c = self._collector
        if c is None:
            return
        be = getattr(c, "_bound_backend", None)
        if be is None:
            return
        for name, slot in (
            ("context_updated", self._on_context_updated),
            ("session_changed", self._on_session_changed),
        ):
            sig = getattr(be, name, None)
            if sig is None:
                continue
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    # ──────────────────── collector 信号 → UI ────────────────────

    def _visible(self) -> List[TraceRecord]:
        if self._collector is None:
            return []
        return self._collector.visible_records

    def _stable(self) -> List[TraceRecord]:
        """纯落盘投影（不含 tail）—— turn_list 的索引空间基准。

        ⚠️ collector 的增量信号（appended/updated）都发这个空间的索引；
        turn_list._records 若混入 tail（visible_records），tail 每增减一次
        索引就整体漂移，点列表行传给详情的 idx 从此对不上（「左侧选中 A
        右侧显示 B」的根因）。

        ⚠️ 用 ``records`` 而不是自建属性：插件热重载时 hub 常驻的 collector
        可能还是旧类实例（没有新增的 property），访问新属性直接 AttributeError。
        ``records`` 从旧版起就存在且语义相同（纯落盘投影）。
        """
        if self._collector is None:
            return []
        return self._collector.records

    def _pull_records(self, keep_selection: bool = True) -> None:
        self._sync_active_sid_from_collector()
        """全量推送（首次显示 / reset / 切换标签页）。

        ``keep_selection=True``（默认）时按**记录身份**保住当前详情：
        ``recordsReset`` 大多来自上下文压缩 / hook 注入改写头部，用户正在读
        的条目没变，没有理由把详情面板关掉（旧实现不分青红皂白 ``_hide_detail``
        导致「看着详情跑着跑着面板自动消失」）。会话真的切了就传 False。
        """
        # 身份必须在任何重建之前取：clear_time_range / set_records 都会重建
        # items，旧索引那时的含义已经变了。
        self._refresh_input()
        ident = self._turn_list.selected_identity() if keep_selection else None
        # keep_selection 的 reset（例如 hook 导致重投影，不是切会话）如果用户在往上翻读历史，
        # 保留滚动位置不强行拽底；切会话 keep_selection=False 才滚到最新。
        sb = getattr(self._turn_list, "_list", None)
        saved_bar = sb.verticalScrollBar().value() if sb is not None else 0
        saved_max = sb.verticalScrollBar().maximum() if sb is not None else 0
        was_stick = getattr(self._turn_list, "_stick_to_bottom", True)
        # 旧索引在新投影里可能指向另一条记录 → 先摘掉选中，重建后按身份恢复
        # （否则 _restore_selection 会把「A 的索引」当成「A」重选到 B 上）。
        self._turn_list.clear_selection()

        # 全量重置（切会话 / 切标签页 / 清除）时丢掉时间选区：旧区间在新会话里没意义。
        # 两处都直接设空值、不 emit，避免互相回环。
        # ⚠️ 必须在 set_records **之前**清：否则列表先按旧选区过滤建一遍、
        # clear_time_range 再全量重建一遍（长会话下白干 200ms+）。
        self._timeline.clear_range()
        self._turn_list.clear_time_range()

        vis = self._visible()
        stable = self._stable()
        self._timeline.set_records(vis)
        self._turn_list.set_records(stable)
        self._turn_list.set_tail(vis[len(stable):])
        self._sync_bounds(vis)
        # 详情用 vis（含 tail）：列表 idx 是 stable = vis 的前缀，直接对齐。
        # ⚠️ clear() 会把 _current_idx 抹掉并回到 idle 态，只能在确认要收起时调；
        # 保留场景直接 set_records + 重选，否则用户会看到面板闪一下"未选中条目"。
        self._detail.set_records(vis)
        idx = self._turn_list.index_of_identity(ident)
        # 记录不在新投影里（真被压缩掉 / 截断掉）或被当前筛选挡住 → 才收起
        if idx is None or not self._turn_list.select_record(idx):
            self._detail.clear()
            self._hide_detail()  # 全量重置后回到无选中态 → 详情收起
        self._refresh_stats(vis)
        if (
            keep_selection
            and sb is not None
            and was_stick is False
            and saved_max > 10
        ):
            bar = sb.verticalScrollBar()
            bar.setValue(min(bar.maximum(), saved_bar))
            self._turn_list._stick_to_bottom = bar.value() >= bar.maximum() - 4

    def _on_records_reset(self) -> None:
        self._pull_records()

    def _on_records_appended(self, start: int, count: int) -> None:
        # ⚠️ start/count 是 stable（纯落盘）空间 → 切片也必须用 stable：
        # vis[start:start+count] 会把 tail 头几条错当增量行插进主列表。
        self._turn_list.append_records(self._collector.record_slice(start, count))
        self._turn_list.maybe_follow_latest()
        self._sync_active_sid_from_collector()
        self._schedule_aux_refresh()

    def _on_records_updated(self, start: int, count: int) -> None:
        self._turn_list.update_records(start, self._collector.record_slice(start, count))
        if self._detail.current_idx is not None and self._turn_list.selected_record_idx is None:
            self._on_detail_dismissed()
        elif self._detail.current_idx is not None and start <= self._detail.current_idx < start + count:
            self._detail.set_records(self._visible())
        self._schedule_aux_refresh()

    def _on_tail_changed(self) -> None:
        tail = self._collector.tail if self._collector else []
        self._turn_list.set_tail(tail)
        self._turn_list.maybe_follow_latest()
        self._sync_active_sid_from_collector()
        self._schedule_aux_refresh()

    def _sync_active_sid_from_collector(self) -> None:
        """collector 因后台写入/版本轮询切换到新会话并发来增量/重置信号时，UI 同步跟踪新 sid。"""
        c = self._collector
        if c is None:
            return
        csid = str(getattr(c, "_active_session_id", "") or "")
        if csid:
            self._active_sid = csid
            self._ui_synced_sid = csid

    def _on_preview_changed(self) -> None:
        if self.isVisible():
            self._turn_list.repaint_pending()

    def _on_context_updated(self, tokens: int, limit: int) -> None:
        self._context_tokens, self._context_limit = tokens, limit
        self._schedule_aux_refresh()

    def _schedule_aux_refresh(self) -> None:
        """统计/时间线/详情数据合并刷新：100ms 窗口内多次信号只做一次 O(N) 遍历。

        流式期间 recordsUpdated / tailChanged / context_updated 高频到达，原版
        每次都全量推送 timeline + stats（O(全部记录)），长会话下是持续卡顿源。
        """
        self._aux_dirty = True
        if self.isVisible() and not self._aux_timer.isActive():
            self._aux_timer.start()

    def _flush_aux_refresh(self) -> None:
        """防抖窗口到期：把 timeline/stats/详情数据源一次性刷到最新。"""
        if not self.isVisible():
            # ⚠️ 不可见时**不消费** dirty 标志：提前置 False 会让 showEvent 里
            # 的 ``if self._aux_dirty: self._flush_aux_refresh()`` 永不成立，
            # 隐藏期间积压的刷新（切走时收到 tailChanged / context_updated）
            # 就再也不会补上 —— 表现为切回标签后泳道图/统计停在上次的状态。
            return
        self._aux_dirty = False
        vis = self._visible()
        self._timeline.set_records(vis)
        self._sync_bounds(vis)
        self._detail.set_records(vis)
        self._refresh_stats(vis)

    def _on_session_changed(self, _sid: str = "") -> None:
        """backend 信号驱动的会话切换 → 重新投影。

        只覆盖「新建会话 / ``backend.set_current_session``」路径；**历史会话
        加载**不发此信号（走 ``session_manager.set_current_session``），由
        :meth:`_switch_collector` 的 session_id 比对 + :meth:`_on_tick` 心跳
        探测兜底。
        """
        c = self._collector
        if c is None:
            return
        try:
            c.refresh()
        except Exception as e:
            logger.warning(f"[agent_trace] 会话切换后重投影失败: {e}")

    def _on_tick(self) -> None:
        """心跳：in-flight 时长走动（只重绘，不重建）+ 会话变更兜底探测。"""
        if not self.isVisible():
            return
        # ⚠️ 历史会话加载是「静默切换」：不发 session_changed、不发
        # _hook_messages_updated。卡片已打开时既没有 showEvent 也没有 tab
        # 切换事件 → 只剩心跳能发现 session_id 变了。仅做 id 字符串比较，
        # 不变就零开销；变了才走 _switch_collector 重投影。
        mw = self._ctx.get("main_widget")
        if mw is not None and self._collector is not None:
            sid = self._session_id_of(mw)
            if sid and sid != self._active_sid:
                self._switch_collector(mw)
        c = self._collector
        if c is not None and c.has_pending:
            self._timeline.update()
            self._turn_list.repaint_pending()
        if c is not None:
            self._dot.set_state("busy" if c.has_pending else "idle")
            info = _fox_status(self._active_sid)
            self._status_label.setText(("进行中" if c.has_pending else "已就绪") + (" · Fox 记录" if info else ""))
            self._status_label.setToolTip(info)

    # ──────────────────── 工具 schema / 系统提示词 ────────────────────

    def _refresh_tools(self) -> None:
        self._detail.set_tools_schema(self._fetch_tools_schema())

    def _fetch_tools_schema(self) -> List[Dict[str, Any]]:
        """走 ``model.schema`` 能力（带 deny 过滤），失败回退全局 ``ToolRegistry.schemas()``。"""
        try:
            schema_fn = _caps("model.schema")
            if callable(schema_fn):
                mw = self._ctx.get("main_widget")
                agent = getattr(mw, "_current_agent", "") if mw is not None else ""
                schemas = schema_fn(agent or "build")
                return list(schemas or [])
        except Exception as e:
            logger.debug(f"[agent_trace] model.schema 能力取工具 schema 失败: {e}")
        try:
            api = _tool_api("read")
            return list(api["schemas"]()) if api else []
        except Exception as e:
            logger.debug(f"[agent_trace] ToolRegistry.schemas 失败: {e}")
            return []

    # ──────────────────── 联动 ────────────────────

    def _sync_bounds(self, records: List[TraceRecord]) -> None:
        """时间边界同步给列表（Waterfall 列）与详情（Timing 条）。"""
        t0, t1 = time_bounds(records)
        self._turn_list.set_bounds(t0, t1)
        self._detail.set_bounds(t0, t1)

    def _on_record_selected(self, idx: int) -> None:
        self._show_detail()
        vis = self._visible()
        self._detail.select_from(vis, idx)
        self._timeline.set_selected(idx)

    def _on_record_clicked(self, idx: int) -> None:
        self._turn_list.select_record(idx)

    def _show_detail(self) -> None:
        """点选条目 → 展开详情面板（恢复收起前的 splitter 宽度）。"""
        if self._detail.isVisible():
            return
        self._detail.show()
        sizes = self._detail_sizes or [650, 450]
        total = sum(self._splitter.sizes()) or sum(sizes)
        scale = total / sum(sizes)
        self._splitter.setSizes([round(sizes[0] * scale), round(sizes[1] * scale)])

    def _hide_detail(self) -> None:
        """收起详情面板：点 × 或全量重置（切会话/切标签页 → 无选中态）时调用。"""
        if self._detail.isVisible():
            self._detail_sizes = self._splitter.sizes()
        self._detail.hide()
        self._timeline.set_selected(None)
        self._turn_list.clear_selection()

    def _on_detail_dismissed(self) -> None:
        # × = 整块隐藏详情面板；点选新条目时再恢复（_on_record_selected）
        self._hide_detail()

    def _on_turn_filter_changed(self, turn_no: int) -> None:
        """只看 Turn N → 泳道图放大到该轮的实际时间跨度（0 = 复位全量）。

        ⚠️ 用**整轮条带的时间跨度**而不是该轮的某一条：一轮里含 user + 多次
        工具 + 多次回复，只看单条会把同轮其它条带挤出视口，看起来像丢了数据。
        """
        if turn_no <= 0:
            self._timeline.focus_window(None, None)
            return
        bounds = self._turn_list.turn_bounds(turn_no)
        if bounds is None:
            self._timeline.focus_window(None, None)
            return
        self._timeline.focus_window(bounds[0], bounds[1])

    def _on_branch_requested(self, row: int) -> None:
        """「从这里分支」→ 主程序 ``branch_session_from_message(msg_index)``。

        ⚠️ 粒度是**选中的那一条消息**（含它），不是整轮：用户在轨迹里指哪条就
        切到哪条。工具对由主程序 ``truncate_messages_at`` 负责修补（丢弃孤立
        tool 结果、剥掉结果落在截断点之后的 tool_calls），这里不自行裁剪。

        ``rec.meta["msg_index"]`` 是 collector 投影时写入的绝对消息序号，
        与 ``source`` 文案（``messages[i]``）同源。SYSTEM 行是合成记录、
        没有 msg_index，回退到按轮分支（``_on_branch_from_card_requested``）。
        """
        rec = self._turn_list.record_at_row(row)
        if rec is None:
            return
        mw = self._ctx.get("main_widget")
        if mw is None:
            return
        msg_index = rec.meta.get("msg_index")
        handler = getattr(mw, "branch_session_from_message", None)
        if isinstance(msg_index, int) and callable(handler):
            try:
                handler(msg_index)
                return
            except Exception as e:  # noqa: BLE001 — 分支失败不该影响轨迹面板
                logger.warning(f"[agent_trace] 从这里分支失败: {e}")
                return
        # 兜底：老版本主程序 / 合成行（SYSTEM）→ 回到按轮分支
        round_handler = getattr(mw, "_on_branch_from_card_requested", None)
        if rec.turn_no > 0 and callable(round_handler):
            try:
                round_handler(rec.turn_no - 1)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[agent_trace] 从这里分支（按轮回退）失败: {e}")
        else:
            logger.warning("[agent_trace] 主程序未提供分支入口，分支不可用")

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.__dict__.get("_search_box") and event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress):
            if event.key() == Qt.Key_Escape and obj.text():
                event.accept()
                if event.type() == QEvent.KeyPress:
                    obj.clear()
                return True
        return super().eventFilter(obj, event)

    def _focus_search(self) -> None:
        """Ctrl+F：聚焦搜索框并全选（再打即替换旧关键词）。"""
        self._list_btn.setChecked(True)
        self._search_box.setFocus(Qt.ShortcutFocusReason)
        self._search_box.selectAll()

    def _on_search_enter(self) -> None:
        """回车：跳到第一条命中（搜完直接落到结果，不用再摸鼠标点列表）。"""
        row = self._turn_list.first_visible_row()
        if row is None:
            return
        self._turn_list.select_row(row)

    def _on_stats_errors_clicked(self, _event) -> None:
        """点底部「N 失败」→ 列表切到只看失败（再点一次由 chip 取消）。"""
        self._turn_list.toggle_error_only()

    def _on_error_count_changed(self, n: int) -> None:
        """列表侧失败数 → 底部统计栏（可点即筛）。"""
        if n > 0:
            self._stats_errors.setText(f"{n} 失败")
            self._stats_errors.setToolTip("点击只看失败条目")
            self._stats_errors.setCursor(Qt.PointingHandCursor)
            self._stats_errors.show()
        else:
            self._stats_errors.hide()
            self._stats_errors.setText("")

    def _on_mode_toggled(self, _checked: bool = False) -> None:
        """顶栏三态按钮 → 时间线宽度模式。

        互斥：两个按钮可分别点开，点开一个自动把另一个置回。用 blockSignals
        断开被置回按钮的信号，避免它反过来触发一次模式重算（回环）。
        """
        dur = self._duration_btn.isChecked()
        tok = self._token_btn.isChecked()
        if dur and tok:
            # 刚被点开的那个保持（sender 即最新点击的按钮），另一个置回
            src = self.sender()
            other = self._token_btn if src is self._duration_btn else self._duration_btn
            other.blockSignals(True)
            other.setChecked(False)
            other.blockSignals(False)
            dur, tok = src is self._duration_btn, src is self._token_btn
        mode = MODE_DURATION if dur else (MODE_TOKEN if tok else MODE_EQUAL)
        self._timeline.set_mode(mode)

    # ──────────────────── 底部汇总 ────────────────────

    def _refresh_stats(self, records: list) -> None:
        if not isinstance(records, list):
            records = []
        turns = sum(1 for r in records if r.kind == EntryKind.USER and r.turn_no > 0)
        # ⚠️ 时长必须用**区间并集**（墙钟），不能 Σ duration_ms：
        # 宿主把一次 API 响应的 N 个并行 tool_calls 拆成 N 条 assistant 消息
        # 落盘（同 elapsed_ms、同刻写入），求和会把同一次调用计时 N 遍。
        llm_ms, _ = merge_overlapping([r for r in records if r.kind == EntryKind.ASSISTANT])
        tool_ms, _ = merge_overlapping([r for r in records if r.kind == EntryKind.TOOL])
        total = self._turn_list.total_count
        shown = self._turn_list.shown_count
        if shown == total:
            self._stats_turns.setText(f"{total} 条 · {turns} 轮")
        else:
            self._stats_turns.setText(f"{shown} / {total} 条 · {turns} 轮")
        if records:
            llm_text = f"LLM {format_duration(llm_ms)}"
            self._stats_time.setText(f"{llm_text} · 工具 {format_duration(tool_ms)}")
        else:
            self._stats_time.setText("LLM - · 工具 -")
        if self._context_tokens > 0:
            ctx_text = f"上下文 {self._context_tokens / 1000:.1f}K tok"
            if self._context_limit > 0:
                ctx_text += f" · {self._context_tokens * 100 // self._context_limit}%"
            self._stats_ctx.setText(ctx_text)
        else:
            self._stats_ctx.setText("上下文 -")
        # Network 面板风格：右侧「完成」总耗时（首尾时间跨度，不是各项之和）
        t0, t1 = time_bounds(records)
        self._stats_total.setText(f"时间跨度 {format_duration(int((t1 - t0) * 1000))}" if t0 > 0 and records else "")

    # ──────────────────── 生命周期 ────────────────────

    def deleteLater(self) -> None:  # noqa: N802
        try:
            self._tick_timer.stop()
            self._aux_timer.stop()
            self._unbind_collector_signals()
            self._unbind_backend_stats_signals()
            # hub 是模块级常驻（见 _shared_hub）：widget 销毁只解绑信号，
            # 不 dispose——collector 的 timing/订阅要跨 widget 重建存活。
            # 已关闭窗口的回收由 _switch_collector 尾部的 cleanup_closed 负责。
        except Exception:
            pass
        super().deleteLater()
