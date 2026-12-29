# -*- coding: utf-8 -*-
"""
工具控制卡片 — 按模块分组控制工具开关,样式对齐模型参数卡片

数据源:ToolPermissionController(per-window,多窗口隔离)
- 卡片显示 controller 的 active_tool_toggles(智能体激活时显示 agent 权限)
- 用户编辑写入 user_tool_toggles(智能体模式下不影响 active)
- "恢复"按钮(撤销图标)调用 controller.restore_user()
"""

from typing import NamedTuple

from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from ....qt.controls import ComboBox, SwitchButton

from ....dependencies import tools_tool_metadata, tools_registry
from ....dependencies import tool_classifier
from ....utils.design_tokens import Colors, font_size_css, opaque_surface_color, readable_text_on
from ....utils.appearance import get_font_family_css, get_icon
from .system_card_frame import SystemCardFrame
from ...elided_label import _ElidedLabel
from ...inline_disclosure import DisclosureMotion, InlinePanelHeader

OFF_BEHAVIOR_OPTIONS = [
    ("deny", "直接拒绝"),
    ("ask", "询问用户"),
]

# 预设下拉最多直接展示的项数（超出滚动查看）
MAX_TEMPLATE_VISIBLE_ITEMS = 8

# 右上角下拉占位项：各工具关闭策略不一致时显示，仅作展示、不可选中
MIXED_OPTION = ("__mixed__", "未统一")

# 工具来源标签样式（参考 hook 配置卡片的 sourceLabel 色块风格）
# - builtin（内置）：灰色 #888
# - system（系统插件）：红色 #e74c3c
# - user（用户插件）：绿色 #2ecc71
_SOURCE_TAG_COLORS = {
    "builtin": ("#888", "内置"),
    "system": ("#e74c3c", "系统"),
    "user": ("#2ecc71", "用户"),
}


def _format_source_label(source: str, plugin_root_kind: str = "") -> tuple:
    """生成来源标签 (color, text)。

    source 取自 ToolRegistration.source：
    - "builtin"        → 内置
    - "plugin:<name>"  → 直接显示插件名（截断 8 字符）；
                        颜色由 plugin_root_kind 区分（system 红 / user 绿）
    """
    if source == "builtin" or not source:
        return _SOURCE_TAG_COLORS["builtin"]
    plugin_name = source[len("plugin:") :] if source.startswith("plugin:") else ""
    kind = plugin_root_kind if plugin_root_kind in ("system", "user") else "system"
    color, _base_text = _SOURCE_TAG_COLORS[kind]
    if plugin_name:
        display = plugin_name[:8] + ("…" if len(plugin_name) > 8 else "")
        return color, display
    return color, _SOURCE_TAG_COLORS[kind][1]


def _fit_policy_combo(combo, label):
    # 预留左右内边距、边框与箭头。Qt 默认按拉丁字母估算，四个汉字仍可能被截断。
    combo.ensurePolished()
    combo.setMinimumWidth(combo.fontMetrics().horizontalAdvance(label) + 48)


class _ToolDetails(NamedTuple):
    """只保留展示值，热更新后不持有旧插件的实现或对象。"""

    name: str
    title: str
    description: str
    dangerous: bool
    source: str
    root_kind: str


class _ToolGroup(QFrame):
    def __init__(self, title, dangerous, parent):
        super().__init__(parent)
        self.setObjectName("toolGroup")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self.header = InlinePanelHeader(title, "", self)
        self.switch = SwitchButton(self.header)
        self.switch.setAccessibleName(f"启用整组工具 {title}")
        controls = self.header.layout()
        assert isinstance(controls, QHBoxLayout)
        controls.insertWidget(controls.indexOf(self.header.disclosure), self.switch)
        layout.addWidget(self.header)
        self.body = QWidget(self)
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(10, 4, 42, 8)
        self.rows.setSpacing(3)
        layout.addWidget(self.body)
        self.names = []
        self._summary = ""
        self.dangerous = dangerous
        self.expanded = dangerous
        self.motion = DisclosureMotion(self.body, self.updateGeometry)
        self.motion.progressChanged.connect(self.header.disclosure.set_progress)
        self.header.clicked.connect(self.toggle)
        self.set_expanded(dangerous, animate=False)

    def toggle(self):
        self.set_expanded(not self.expanded)

    def set_expanded(self, expanded, *, animate=True):
        self.expanded = expanded
        self.header.set_expanded(expanded)
        self.motion.set_expanded(expanded, animate=animate)

    def sync(self, toggles):
        count = sum(toggles.get(name, True) for name in self.names)
        enabled = count == len(self.names)
        if self.switch.isChecked() != enabled:
            self.switch.blockSignals(True)
            self.switch.setChecked(enabled)
            self.switch.blockSignals(False)
        summary = f"{count}/{len(self.names)} 已启用"
        if self.dangerous:
            summary += " · 含危险操作"
        if summary != self._summary:
            self._summary = summary
            self.header.set_extra(summary)

    def hideEvent(self, a0):
        event = a0
        if self.motion.toggling:
            self.motion.set_expanded(self.expanded, animate=False)
        super().hideEvent(event)


class ToolControlCardContent(QWidget):
    """工具控制卡片内容 — 分组折叠 + 独立开关"""

    togglesChanged = pyqtSignal(dict)
    _registryChanged = pyqtSignal(int)  # registry 变更桥接（可能来自后台 watcher 线程）

    # version 稳定性重排上限：registry 持续变更（异常场景）时最多重排 50 轮后强制重建
    _REBUILD_RETRY_MAX = 50

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self._controller = controller  # ToolPermissionController
        self._toggle_widgets: dict = {}
        self._policy_combos: dict = {}  # tool_name -> ComboBox(关闭策略,仅关闭时显示)
        self._groups: dict[str, _ToolGroup] = {}
        self._details: dict[str, _ToolDetails] = {}
        self._rendered: dict[str, _ToolDetails] = {}
        self._built = False  # 首次 show_content 才构建,避免启动即耗 CPU
        self._rebuild_pending = False  # 合并同批 registry 变更,避免逐个排队全量重建
        self._queued_built = False  # 排队时刻的 _built 快照(重建与否据此判定)
        self._queued_version = -1  # 排队时刻的 registry version（稳定性合并依据）
        self._rebuild_reschedule = 0  # version 未稳定重排次数（防饿死上限）
        self._needs_rebuild = False  # 隐藏期间收到 registry 变更→延迟到下次显示时重建
        self._groups_cache = []  # 分组缓存（registry version 变化时失效）
        self._groups_cache_version = -1
        self._registryChanged.connect(self._on_registry_changed_ui)  # 后台线程变更→主线程刷新
        # 成员 QTimer 替代 QTimer.singleShot：show_content 吸收排队时可用 stop()
        # 取消已排队的 _do_rebuild，避免「打开卡片吸收排队重建后，紧随的
        # _do_rebuild 仍执行第二次全量 rebuild」（singleShot 无法取消）
        self._rebuild_timer = QTimer(self)
        self._rebuild_timer.setSingleShot(True)
        self._rebuild_timer.timeout.connect(self._do_rebuild)
        self._setup_ui()
        self._bind_registry()
        # 卡片销毁时解除 registry 监听（双保险：registry 侧弱引用也会自动失效）
        self.destroyed.connect(self._unbind_registry)

        if self._controller:
            self._bind_controller(self._controller)

    def _bind_registry(self):
        """监听 registry 热更新：工具插件变更时重建卡片（线程安全桥接）

        listener 以弱引用注册（registry.on_change 对 bound method 弱持有），
        卡片销毁后自动失效；_unbind_registry 在 destroyed 时显式解除作双保险。
        """
        self._registry_listener = self._on_registry_changed
        tools_registry().on_change(self._registry_listener)

    def _unbind_registry(self):
        """卡片销毁时解除 registry 监听（registry 侧弱引用兜底，此处显式解除）"""
        try:
            tools_registry().off_change(self._registry_listener)
        except Exception:
            pass

    def _on_registry_changed(self, version):
        """registry 版本变化（工具插件热插拔/热更新）→ 转发信号到 UI 线程。

        ⚠️ 此回调可能来自后台 watcher 线程（PluginToolWatcher 轮询线程执行
        scan_now，registry.register/unregister 同步 notify 全部 listener）。
        直接 emit 信号：pyqtSignal QueuedConnection 自动排队到 widget 所在
        线程（主线程）执行刷新，避免在后台线程直接操作 Qt 定时器。

        ★ 防崩溃：卡片底层 C++ 对象可能已被销毁（设置窗口关闭/卡片
        deleteLater 重建），而 PyQt wrapper 仍存活（weakref 未失效），
        此时访问 _registryChanged 会抛 RuntimeError。isdeleted 检查直接跳过。
        """
        if sip.isdeleted(self):
            return
        self._registryChanged.emit(version)

    def _on_registry_changed_ui(self, version):
        """主线程槽：去抖合并同批变更，排队一次刷新（重建卡片 + 通知上层计数）。

        一次重扫会「逐个注销 + 全量重注册」全部工具，产生几十次
        change 事件（每次 register/unregister 都 notify）。若每次排队
        全量 _rebuild（~180ms/次）会串行刷屏数秒。pending 标记合并
        同批变更 → 只刷新一次；刷新期间新变更会再触发一次，不丢。

        ★ 性能修复（2026-08-16）：记录排队时的 registry version，
        _do_rebuild 执行时若 version 又变（重扫仍在进行），继续重排等
        稳定——把「一次重扫多次重建」严格收敛为「一次」。日志实证：打开
        卡片后一次后台重扫可触发第二次全量 rebuild（间隔 ~300ms 两次
        ~200ms 重建 = 明显卡顿）。

        无论卡片是否已构建（_built）都要通知上层——主窗口工具栏按钮
        的计数动态读 registry，热重载后必须刷新；否则只有新建窗口
        （重新初始化按钮）才显示正确数量。
        """
        if self._rebuild_pending:
            # 已排队但期间卡片完成构建 → 升级为需要重建（否则变更被吞）
            self._queued_built = self._queued_built or self._built
            self._queued_version = max(self._queued_version, version)
            return
        self._rebuild_pending = True
        self._queued_built = self._built  # 快照排队时刻构建状态
        self._queued_version = version
        self._rebuild_timer.start(0)

    def _do_rebuild(self):
        """定时器回调：重置 pending 后执行刷新（重建卡片 + 通知上层计数）

        重建与否取决于排队时刻的 _built 快照：未构建时跳过重建（首次
        show_content 会从 registry 拉最新数据），但始终通知上层刷新计数。

        ★ 性能修复（2026-08-16）：
        1) registry version 未稳定（重扫仍在进行）→ 重排等稳定，
           一次重扫只重建一次（上限 _REBUILD_RETRY_MAX，防饿死）；
        2) 卡片当前不可见（隐藏/未展开/所在 Tab 非活跃）时**不立即全量
           重建**，仅标记 _needs_rebuild——等下次 show_content 时一次性
           重建。原逻辑下任何 registry 变更（插件热重载，watchfiles 监控
           plugins/ 目录每次保存都触发）都会对「显示过但当前隐藏」的卡片
           执行全量重建（~200ms/张），多 Tab 窗口 × 高频热重载 = 主线程数秒冻结。
        """
        self._rebuild_pending = False
        if self._queued_version >= 0 and self._queued_version != tools_registry().version():
            if self._rebuild_reschedule >= self._REBUILD_RETRY_MAX:
                # 异常高频变更（持续 50 轮）→ 放弃等待，直接按当前状态重建
                self._rebuild_reschedule = 0
            else:
                self._rebuild_reschedule += 1
                self._rebuild_pending = True
                self._queued_built = self._queued_built or self._built
                self._queued_version = tools_registry().version()
                self._rebuild_timer.start(0)
                return
        self._rebuild_reschedule = 0
        if self._queued_built:
            if self.isVisible():
                self._rebuild()
            else:
                self._needs_rebuild = True
        # 通知上层刷新计数（main_widget 工具栏按钮：动态读 registry 显示新数量）
        if self._controller:
            self.togglesChanged.emit(self._controller.get_toggles())

    def set_controller(self, controller):
        """延迟绑定 controller(main_widget 在 super().__init__ 之后注入时使用)"""
        self._controller = controller
        if controller:
            self._bind_controller(controller)

    def _bind_controller(self, controller):
        """连接 controller 信号,初始化 UI

        注意:不立即 _rebuild(),因为此时 widget 还没显示。
        等首次 show_content() 时再构建(惰性渲染)。
        期间 controller 信号已连接,_toggle_widgets 为空时 _apply_toggles 是 no-op,
        不会丢更新 — 首次 _rebuild 会从 controller 拉最新数据。
        """
        controller.togglesChanged.connect(self._on_active_toggles_changed)
        controller.behaviorChanged.connect(self._on_active_behavior_changed)
        controller.policiesChanged.connect(self._on_active_policies_changed)
        controller.activeAgentChanged.connect(lambda _: self._on_active_agent_changed())

    def _on_active_toggles_changed(self, toggles):
        """controller 通知 active toggles 变化(智能体激活/恢复/用户编辑)"""
        from loguru import logger

        agent_name = self._controller.get_active_agent_name() if self._controller else None
        enabled = sum(1 for v in toggles.values() if v)
        logger.debug(f"[ToolCard] togglesChanged: agent={agent_name}, enabled={enabled}/{len(toggles)}")
        self._apply_toggles(toggles)
        # 向上层转发,触发主窗口工具栏按钮数字刷新
        self.togglesChanged.emit(toggles)

    def _on_active_behavior_changed(self, _behavior):
        """controller 通知 active behavior 变化,转发 togglesChanged 让工具栏刷新"""
        if self._controller:
            self.togglesChanged.emit(self._controller.get_toggles())

    def _on_active_policies_changed(self, _policies):
        """controller 通知 per-tool 关闭策略变化,同步行内下拉与可见性"""
        self._apply_toggles()

    def _setup_ui(self):
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 4, 0, 4)
        self._layout.setSpacing(8)
        self._layout.addStretch()

    def _on_active_agent_changed(self):
        """智能体激活状态变化时,刷新开关为 agent 的 active 值"""
        self._apply_toggles()

    def refresh(self):
        """从 controller 强制刷新 UI(供 main_widget 在关键节点主动调用)

        未构建时不做事 — 等首次 show_content 时会从 controller 拉最新数据。
        """
        if self._controller is None or not self._built:
            return
        self._apply_toggles()

    def refresh_style(self):
        if not self._built:
            return
        if not self.isVisible():
            self._needs_rebuild = True
            return
        self._apply_styles()

    def _apply_styles(self):
        Colors.refresh()
        font = get_font_family_css()
        badge_bg = opaque_surface_color(Colors.TEXT_ACCENT, 24, Colors.CONTENT_BG).name()
        badge_ink = readable_text_on(badge_bg, Colors.TEXT_ACCENT, min_ratio=4.5)
        danger = opaque_surface_color(Colors.REALTIME_ERROR, 190, Colors.TEXT_PRIMARY).name()
        style = f"""
            QFrame#toolGroup {{ border: 1px solid {Colors.BORDER}; border-radius: 8px; background: transparent; }}
            QLabel#toolName, QLabel#dangerousTool, QLabel#toolDescription {{
                color: {Colors.TEXT_PRIMARY}; background: transparent; border: none; {font_size_css(12)} {font}
            }}
            QLabel#dangerousTool {{ color: {danger}; font-weight: 600; }}
            QLabel#toolDescription {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(10)} }}
            QLabel#toolSource {{
                color: {badge_ink}; background: {badge_bg}; {font_size_css(10)} {font}
                font-weight: 500; padding: 1px 6px; border-radius: 5px;
            }}
            QLabel#toolSource[userPlugin="true"] {{
                color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG};
            }}
        """
        if self.styleSheet() == style:
            return
        self.setStyleSheet(style)
        for group in self._groups.values():
            group.header.refresh_style()
        for combo in self._policy_combos.values():
            _fit_policy_combo(combo, "直接拒绝")

    @staticmethod
    def _place(layout, index, widget):
        item = layout.itemAt(index)
        if item is None or item.widget() is not widget:
            layout.removeWidget(widget)
            layout.insertWidget(index, widget)

    def _rebuild(self):
        """按工具名同步展示数据。保留现有折叠状态、焦点和未变化行的下拉框。"""
        self._built = True
        self._needs_rebuild = False
        self._apply_styles()
        # 先触发首次加载，再从同一份注册表分组快照读取展示信息。
        all_tools = tool_classifier.get_all_tools()
        toggles = tool_classifier.get_default_toggles(all_tools)
        if self._controller:
            toggles.update(self._controller.get_toggles())
        groups = self._get_groups()
        active = dict(groups)
        if self._rendered != self._details:
            self._close_all_combo_menus()
            QToolTip.hideText()
        for name, old in self._rendered.items():
            if self._details.get(name) == old:
                continue
            row = self._toggle_widgets.pop(name).parentWidget()
            self._policy_combos.pop(name, None)
            row.parentWidget().layout().removeWidget(row)
            row.hide()
            row.deleteLater()

        for index, (title, names) in enumerate(groups):
            dangerous = any(self._details[name].dangerous for name in names)
            group = self._groups.get(title)
            if group is None:
                group = _ToolGroup(title, dangerous, self)
                self._groups[title] = group
                group.switch.checkedChanged.connect(lambda on, g=group: self._on_group_toggled(g.names, on))
            elif dangerous and not group.dangerous:
                # 插件新增危险操作时不能因旧的安全分组默认为折叠而藏起提示。
                group.set_expanded(True, animate=False)
            group.dangerous = dangerous
            group.names = names
            self._place(self._layout, index, group)
            for position, name in enumerate(names):
                switch = self._toggle_widgets.get(name)
                if switch is None:
                    row = self._build_tool_row(self._details[name], toggles, group.body)
                else:
                    row = switch.parentWidget()
                self._place(group.rows, position, row)
                if row.isHidden():
                    row.show()
            if self._controller is None:
                group.sync(toggles)
            group.motion.refresh_target()
        # 先迁移跨组的行，再销毁已撤销的组。
        for title in self._groups.keys() - active.keys():
            group = self._groups.pop(title)
            self._layout.removeWidget(group)
            group.hide()
            group.deleteLater()
        self._rendered = self._details
        self._apply_toggles(toggles)

    def _get_groups(self) -> list:
        """从 registry 动态聚合分组：[(group_name, [tool_name, ...]), ...]

        组排序：危险工具占比高/含危险工具的组在前，全安全组在后。
        ★ 性能：按 registry version 缓存，避免 _apply_toggles（每次状态变化
        调用）反复执行 group_map + 排序；registry 变更（热重载）时 version
        递增自动失效。
        """
        version = tools_registry().version()
        if version != self._groups_cache_version:
            groups = tools_registry().group_map()
            ordered = sorted(
                groups.items(),
                key=lambda kv: (
                    # 含危险工具 → 排前
                    0 if any(r.danger == tools_tool_metadata.DANGER_DANGEROUS for r in kv[1]) else 1,
                    # 组内危险工具数降序
                    -sum(1 for r in kv[1] if r.danger == tools_tool_metadata.DANGER_DANGEROUS),
                    kv[0],
                ),
            )
            self._groups_cache = [(g, [r.name for r in tools]) for g, tools in ordered]
            self._details = {
                r.name: _ToolDetails(
                    r.name,
                    r.display_cn_name or r.name,
                    r.description,
                    r.danger == tools_tool_metadata.DANGER_DANGEROUS,
                    r.source,
                    (r.metadata or {}).get("_plugin_root_kind", ""),
                )
                for _, tools in ordered
                for r in tools
            }
            self._groups_cache_version = version
        return self._groups_cache

    def _apply_toggles(self, toggles=None):
        """轻量级更新所有开关状态,不全量重建 widget"""
        if not self._controller:
            return
        if toggles is None:
            toggles = self._controller.get_toggles()

        # 更新单个工具开关
        for tool_name, sw in self._toggle_widgets.items():
            enabled = toggles.get(tool_name, True)
            if sw.isChecked() != enabled:
                sw.blockSignals(True)
                sw.setChecked(enabled)
                sw.blockSignals(False)

        # 更新单个工具关闭策略下拉(值 + 可见性:仅开关关闭时显示)
        # 与行渲染/右上角"未统一"判定共用 get_active_tool_behavior_map,口径一致
        # ★ 懒创建配套：开启行无 combo（_policy_combos 缺失）；开关切为关闭时
        # 动态补建并插入行布局，切回开启时仅隐藏不销毁（保留下一次快速显示）。
        policies_map = self._controller.get_active_tool_behavior_map() if not all(toggles.values()) else {}
        for tool_name, sw in self._toggle_widgets.items():
            enabled = toggles.get(tool_name, True)
            combo = self._policy_combos.get(tool_name)
            if not enabled:
                policy = policies_map.get(tool_name, self._controller.get_behavior())
                if combo is None:
                    combo = self._create_policy_combo(tool_name, sw.parentWidget().layout(), sw, policy)
                elif combo.isHidden():
                    combo.setVisible(True)
                idx = combo.findData(policy)
                if idx >= 0 and idx != combo.currentIndex():
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            elif combo is not None and not combo.isHidden():
                combo.setVisible(False)

        for group in self._groups.values():
            group.sync(toggles)

    def _build_tool_row(self, details: _ToolDetails, toggles: dict, parent) -> QWidget:
        row = QWidget(parent)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 3, 0, 3)
        row_layout.setSpacing(8)
        tool_name, display_name, desc, is_danger, source, plugin_root_kind = details
        name_label = QLabel(row)
        name_label.setTextFormat(Qt.TextFormat.PlainText)
        name_label.setObjectName("dangerousTool" if is_danger else "toolName")
        name_label.setText(f"⚠ {display_name}" if is_danger else display_name)
        if is_danger:
            name_label.setToolTip(f"{display_name}（危险操作：{desc or '可能修改系统状态'}）")
        else:
            name_label.setToolTip(f"{display_name}（安全操作）")

        # 来源标签（与 hook 配置卡片 sourceLabel 一致：彩色小色块 + 文字）
        # 布局顺序：来源 tag → 工具名 → 描述
        _, source_text = _format_source_label(source, plugin_root_kind)
        if plugin_root_kind == "system" and source.startswith("plugin:system-"):
            # 系统插件的前七个字符相同，优先保留能区分来源的部分。
            short_name = source.removeprefix("plugin:system-")
            source_text = short_name[:10] + ("…" if len(short_name) > 10 else "")
        source_label = QLabel(source_text, row)
        source_label.setTextFormat(Qt.TextFormat.PlainText)
        source_label.setObjectName("toolSource")
        source_label.setProperty("userPlugin", plugin_root_kind == "user")
        source_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        source_label.setMinimumSize(76, 18)
        # tooltip 提示完整 plugin 名 + 描述
        if source.startswith("plugin:"):
            full_plugin = source[len("plugin:") :]
            source_label.setToolTip(f"来源：{plugin_root_kind or 'system'} 插件 {full_plugin}")
        else:
            source_label.setToolTip("来源：内置工具")
        row_layout.addWidget(source_label)
        row_layout.addSpacing(4)

        row_layout.addWidget(name_label)

        desc_label = _ElidedLabel(desc, row)
        desc_label.setObjectName("toolDescription")
        # stretch=1：吃掉 source/name 之后到 switch 之间的全部剩余水平空间，
        # 把开关推到行尾靠右对齐。_ElidedLabel 自身已设 SizePolicy.Ignored/Preferred，
        # 宽度完全由布局分配决定，正好配合 stretch=1 的"占满剩余"语义。
        row_layout.addWidget(desc_label, 1)

        sw = SwitchButton(row)
        sw.setAccessibleName(f"启用{display_name}" + ("（危险操作）" if is_danger else ""))
        sw.setChecked(toggles.get(tool_name, True))
        row_layout.addWidget(sw)
        self._toggle_widgets[tool_name] = sw

        sw.checkedChanged.connect(lambda checked, name=tool_name: self._on_tool_toggled(name, checked))

        return row

    def _create_policy_combo(self, tool_name: str, row_layout: QHBoxLayout, sw: SwitchButton, policy: str) -> ComboBox:
        """同一批只读取一份关闭策略，按需创建下拉框。"""
        policy_combo = ComboBox(sw.parentWidget())
        for value, label in OFF_BEHAVIOR_OPTIONS:
            policy_combo.addItem(label, userData=value)
        idx = policy_combo.findData(policy)
        if idx >= 0:
            policy_combo.setCurrentIndex(idx)
        _fit_policy_combo(policy_combo, "直接拒绝")
        policy_combo.setToolTip("该工具关闭后：询问用户 / 直接拒绝")
        if sw is not None:
            row_layout.insertWidget(row_layout.indexOf(sw), policy_combo)
        else:
            row_layout.addWidget(policy_combo)
        policy_combo.currentIndexChanged.connect(lambda _idx, name=tool_name: self._on_tool_policy_changed(name))
        self._policy_combos[tool_name] = policy_combo
        return policy_combo

    def _close_all_combo_menus(self):
        """重建或隐藏卡片前关闭仍在显示的下拉列表。"""
        for combo in self._policy_combos.values():
            try:
                combo.hidePopup()
            except RuntimeError:
                continue  # 旧行已经销毁

    def _on_tool_toggled(self, tool_name: str, enabled: bool):
        """用户编辑单个开关
        - 非 agent 模式:user 和 active 同步更新(并持久化)
        - agent 模式:只更新 active(临时改 agent 生效权限,user 偏好不变)
        """
        from loguru import logger

        if self._controller is None:
            logger.warning(f"[ToolCard] _on_tool_toggled({tool_name},{enabled}) skipped: controller=None")
            return
        logger.info(
            f"[ToolCard] _on_tool_toggled: {tool_name}={enabled}, agent_active={self._controller.is_agent_active()}"
        )
        # 直接更新 controller：togglesChanged → _on_active_toggles_changed 信号链
        # 会同步执行 _apply_toggles + togglesChanged.emit（上层计数刷新），
        # 此处不重复调用（原双份 _apply_toggles + emit = 信号风暴，P2-5）
        self._controller.set_user_toggle(tool_name, enabled)

    def _on_tool_policy_changed(self, tool_name: str):
        """用户编辑单工具关闭策略(ask/deny)
        - 非 agent 模式:user 和 active 同步更新(并持久化)
        - agent 模式:只更新 active(临时改 agent 生效权限,user 偏好不变)
        """
        from loguru import logger

        combo = self._policy_combos.get(tool_name)
        if combo is None or self._controller is None:
            return
        policy = combo.itemData(combo.currentIndex())
        if policy not in ("ask", "deny"):
            return
        logger.info(
            f"[ToolCard] _on_tool_policy_changed: {tool_name}={policy}, "
            f"agent_active={self._controller.is_agent_active()}"
        )
        # 更新 controller：policiesChanged → _on_active_policies_changed 信号链
        # 会同步执行 _apply_toggles（行内下拉/可见性刷新），此处不重复调用
        self._controller.set_user_tool_policy(tool_name, policy)

    def _on_group_toggled(self, tool_names: list, enabled: bool):
        """用户编辑整组开关
        - 非 agent 模式:user 和 active 同步
        - agent 模式:只改 active
        """
        if self._controller is None:
            return
        new_toggles = {name: enabled for name in tool_names}
        # 更新 controller：togglesChanged → _on_active_toggles_changed 信号链
        # 会同步执行 _apply_toggles + 上层计数刷新，此处不重复调用
        self._controller.set_user_toggles(new_toggles)

    def show_content(self):
        """卡片显示时刷新(从 controller 拉取最新状态)

        惰性构建:首次显示才全量 _rebuild(),后续走 _apply_toggles 轻量更新。
        避免每次打开卡片都重建 33 个 SwitchButton 导致 ~200ms 卡顿。
        隐藏期间收到 registry 变更(_needs_rebuild)时,显示时补一次重建。

        ★ 性能修复（2026-08-16）：若此刻已有排队的 registry 变更
        （_rebuild_pending），取消排队、吸收进本次重建——避免「打开卡片
        重建一次 → 紧随其后的变更再重建一次」的二次卡顿。
        """
        if self._rebuild_pending:
            # 有排队中的 registry 变更：stop 掉已排队的 _do_rebuild（成员 QTimer
            # 可取消，singleShot 不行）并吸收进本次重建——否则排队的 _do_rebuild
            # 会在事件循环里再执行一次全量 rebuild（打开卡片 = 两次 ~200ms 重建）
            self._rebuild_timer.stop()
            self._rebuild_pending = False
            self._queued_built = True
            if self._built:
                # P1-1 边界兜底：卡片已构建过时，吸收的变更必须在本
                # 次显示重建——否则 show_content 走 _apply_toggles 轻量
                # 路径，隐藏期间的新增/删除工具不会出现在卡片上
                self._needs_rebuild = True
        if not self._built or self._needs_rebuild:
            self._needs_rebuild = False
            self._rebuild()
        else:
            self._apply_toggles()

    def hide_content(self):
        """卡片隐藏时关闭行内下拉菜单 + 隐藏原生 tooltip（幽灵窗口补漏）

        用户开着 combo 菜单直接关卡片时，Qt.WindowType.Popup 是独立顶层窗口、不随父
        widget 隐藏 → 下次 show 时残留。隐藏前先关全部菜单可消除。
        原生 QToolTip 同理：悬停中的 tooltip 宿主控件随卡片隐藏，Windows
        SysShadow 阴影窗口可能残留，先 hideText 走正常隐藏路径。
        """
        self._close_all_combo_menus()
        QToolTip.hideText()


class ToolControlCardFrame(SystemCardFrame):
    """工具控制卡片框架 — SystemCardFrame 包裹"""

    togglesChanged = pyqtSignal(dict)

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self._controller = controller
        self.set_height_mode("proportional")
        # 最小可见下限（对齐 SystemCardFrame._MIN_CARD_VISIBLE_H）：窗口极矮时
        # 布局需要能压缩卡片，过大下限会顶破可用空间导致卡片底部被窗口裁掉
        self.setMinimumHeight(120)

        self.title_label.setText("工具控制")
        # 使用主题感知 SVG 图标代替 emoji
        self.set_icon_svg("工具")

        # ========== 右上角下拉框:智能体权限预设(仅作用于当前标签页) ==========
        self._template_combo = ComboBox(self)
        self._template_combo.setToolTip("套用智能体的工具权限预设(仅作用于当前标签)")
        self._template_combo.setMaxVisibleItems(MAX_TEMPLATE_VISIBLE_ITEMS)
        self._populate_template_combo()
        self._template_combo.currentIndexChanged.connect(self._on_template_selected)

        # ========== 右上角下拉框:关闭时行为(统一策略视图 + 强制统一入口) ==========
        self._behavior_combo = ComboBox(self)
        for value, label in OFF_BEHAVIOR_OPTIONS:
            self._behavior_combo.addItem(label, userData=value)
        # "未统一"仅作展示占位:各工具关闭策略不一致时显示,不可选中
        self._behavior_combo.addItem(MIXED_OPTION[1], userData=MIXED_OPTION[0])
        # 与 per-tool 策略对齐:一致显示该策略,不一致显示"未统一"
        self._sync_behavior_combo()
        self._behavior_combo.currentIndexChanged.connect(self._on_behavior_changed)
        _fit_policy_combo(self._behavior_combo, "直接拒绝")
        _fit_policy_combo(self._template_combo, "用户自定义")

        # 标题栏右侧文字提示标签
        self._behavior_label = QLabel("关闭时：", self)
        self._behavior_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; {font_size_css(12)} {get_font_family_css()}"
        )
        self._preset_label = QLabel("预设：", self)
        self._preset_label.setStyleSheet(f"color: {Colors.TEXT_SECONDARY}; {font_size_css(12)} {get_font_family_css()}")

        # ========== 智能体图标(常驻右侧) + 恢复按钮(仅覆盖时显示) ==========

        # 智能体 SVG 图标（主题感知,替代原 emoji）
        self._active_agent_icon = QLabel(self)
        self._active_agent_icon.setPixmap(get_icon("设置-subagent").pixmap(16, 16))
        self._active_agent_icon.setFixedSize(16, 16)
        self._active_agent_icon.setToolTip("智能体工具权限预设")

        self._restore_btn = QPushButton("恢复", self)
        self._restore_btn.setIcon(get_icon("撤销"))
        self._restore_btn.setFixedHeight(26)
        self._restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restore_btn.setStyleSheet(
            f"QPushButton {{"
            f"  color: #fff; background: rgba(255,149,0,0.85); "
            f"  border: none; border-radius: 6px; padding: 2px 10px; {font_size_css(12)} {get_font_family_css()}"
            f"}}"
            f"QPushButton:hover {{ background: rgba(255,149,0,1.0); }}"
            f"QPushButton:pressed {{ background: rgba(255,149,0,0.7); }}"
        )
        self._restore_btn.setVisible(False)
        self._restore_btn.setToolTip("恢复用户自定义的工具权限设置")
        self._restore_btn.clicked.connect(self._on_restore_clicked)

        # ========== 标题栏布局(关闭时：行为下拉 → 预设：图标 套用预设下拉 → 恢复按钮) ==========
        insert_idx = max(0, self._header_layout.count() - 2)
        self._header_layout.insertWidget(insert_idx, self._behavior_label)
        self._header_layout.insertWidget(insert_idx + 1, self._behavior_combo)
        self._header_layout.insertWidget(insert_idx + 2, self._preset_label)
        self._header_layout.insertWidget(insert_idx + 3, self._active_agent_icon)
        self._header_layout.insertWidget(insert_idx + 4, self._template_combo)
        self._header_layout.insertWidget(insert_idx + 5, self._restore_btn)

        # ========== 内容区 ==========
        self._card = ToolControlCardContent(self, controller)
        self._content_layout.addWidget(self._card)
        # 增大内容区水平边距,防止 SwitchButton 被卡片边框裁剪
        self._content_layout.setContentsMargins(8, 2, 8, 2)

        self._card.togglesChanged.connect(self.togglesChanged.emit)

        # 监听 controller 的智能体激活状态变化
        if self._controller:
            self._controller.activeAgentChanged.connect(self._on_agent_changed)
            self._controller.policiesChanged.connect(lambda _: self._sync_behavior_combo())
            # 初始状态
            self._on_agent_changed(self._controller.get_active_agent_name() or "")

    def set_controller(self, controller):
        """延迟绑定 controller(main_widget 在 super().__init__ 之后注入时使用)"""
        self._controller = controller
        if controller is None:
            return
        # 同步 behavior combo 当前值(与 per-tool 策略对齐)
        self._sync_behavior_combo()
        # 注入到 content
        self._card.set_controller(controller)
        # 延迟注入时智能体可能已就绪,刷新预设下拉
        self._populate_template_combo()
        # 监听 controller 信号
        controller.activeAgentChanged.connect(self._on_agent_changed)
        controller.policiesChanged.connect(lambda _: self._sync_behavior_combo())
        # 初始状态
        self._on_agent_changed(controller.get_active_agent_name() or "")

    def refresh_style(self):
        """主题/字体变更时刷新卡片样式

        super().refresh_style() 内部 _refresh_content_children 已递归刷新
        _content_layout 子控件（含 _card.refresh_style），**不再显式调用
        _card.refresh_style()**——原实现每次主题刷新固定双 _rebuild（plan
        定位的直接根因）。_card.refresh_style 自身带隐藏延迟策略（可见才
        全量重建），此处只补 frame 级样式。
        """
        super().refresh_style()
        _fit_policy_combo(self._behavior_combo, "直接拒绝")
        _fit_policy_combo(self._template_combo, "用户自定义")
        label_style = f"color: {Colors.TEXT_SECONDARY}; {font_size_css(12)} {get_font_family_css()}"
        for label in (self._preset_label, self._behavior_label):
            if label.styleSheet() != label_style:
                label.setStyleSheet(label_style)
        self._active_agent_icon.setPixmap(get_icon("设置-subagent").pixmap(16, 16))
        self.update()

    def _sync_behavior_combo(self):
        """右上角下拉与 per-tool 策略对齐：
        - 所有工具关闭策略一致 → 显示该策略
        - 无任何工具 → 显示全局 behavior
        - 不一致 → 显示"未统一"占位(不可选中)
        """
        if self._controller is None:
            return
        values = set(self._controller.get_active_tool_behavior_map().values())
        if len(values) == 1:
            target = next(iter(values))
        elif not values:
            target = self._controller.get_behavior()
        else:
            target = MIXED_OPTION[0]
        idx = self._behavior_combo.findData(target)
        if idx >= 0 and idx != self._behavior_combo.currentIndex():
            self._behavior_combo.blockSignals(True)
            self._behavior_combo.setCurrentIndex(idx)
            self._behavior_combo.blockSignals(False)

    def _on_behavior_changed(self, idx: int):
        value = self._behavior_combo.itemData(idx)
        if self._controller is None or value is None:
            return
        if value == MIXED_OPTION[0]:
            # "未统一"占位不可选中(理论不可达,防御性回退)
            self._sync_behavior_combo()
            return
        if value in ("deny", "ask"):
            # 强制统一:所有工具关闭策略设为该值(含开启的工具,保持判定一致)

            all_tools = tool_classifier.get_all_tools()
            self._controller.set_user_tool_policies({t: value for t in all_tools})
            # MINOR-1:同步全局 behavior——新注册工具(插件热插拔)缺失 per-tool 时回退一致
            # set_user_behavior 自带双态语义(agent 只改 active 不持久化 user)
            self._controller.set_user_behavior(value)
        self._sync_behavior_combo()

    def _on_restore_clicked(self):
        """用户点击"恢复"按钮"""
        if self._controller:
            self._controller.restore_user()

    def refresh(self):
        """从 controller 强制刷新整个卡片(供 main_widget 在关键节点主动调用)"""
        if self._controller is None:
            return
        # 刷新 content
        if hasattr(self, "_card") and self._card is not None:
            self._card.refresh()
        # 刷新徽章和恢复按钮显示
        self._on_agent_changed(self._controller.get_active_agent_name() or "")
        # 刷新 behavior combo(与 per-tool 策略对齐)
        self._sync_behavior_combo()
        self.update()

    def _on_agent_changed(self, agent_name: str):
        """智能体激活/预设套用变化时,同步下拉当前项 + 显示/隐藏恢复按钮。

        - 有当前智能体(套用预设 或 输入框 agent 命令覆盖):下拉显示该 agent + 显示恢复
        - 无(用户模式):下拉回到占位项 + 隐藏恢复
        智能体图标常驻右侧,不随状态显隐。
        """
        if agent_name:
            idx = self._template_combo.findData(agent_name)
            if idx >= 0:
                self._template_combo.blockSignals(True)
                self._template_combo.setCurrentIndex(idx)
                self._template_combo.blockSignals(False)
            self._restore_btn.setVisible(True)
        else:
            idx0 = self._template_combo.findData("")
            if idx0 >= 0:
                self._template_combo.blockSignals(True)
                self._template_combo.setCurrentIndex(idx0)
                self._template_combo.blockSignals(False)
            self._restore_btn.setVisible(False)

    # ========== 智能体权限预设下拉 ==========
    def _populate_template_combo(self):
        """填充智能体权限预设下拉(占位项 + 所有已注册 agent)"""
        self._template_combo.clear()
        # 占位项:默认显示"用户自定义"(无 agent 覆盖),作为动作入口
        self._template_combo.addItem("用户自定义", userData="")
        try:
            from ....dependencies import agents as _agents_service

            agents = _agents_service().list_agents()
        except Exception:
            agents = []
        for agent in agents:
            name = getattr(agent, "name", "") or ""
            if name:
                self._template_combo.addItem(name, get_icon("设置-subagent"), userData=name)

    def _on_template_selected(self, idx: int):
        """套用选中智能体的工具权限预设(仅作用于当前标签页)"""
        if self._controller is None:
            return
        name = self._template_combo.itemData(idx)
        if not name:
            return
        from loguru import logger

        from ....qt.info_bar import InfoBar, InfoBarPosition

        try:
            from ....dependencies import agents as _agents_service

            agent = _agents_service().get_agent(name)
            if agent is None:
                # 占位/无效:复位下拉 + 隐藏恢复,不触发 apply
                self._on_agent_changed("")
                return
            self._controller.apply_agent(
                agent.name,
                agent_tools=getattr(agent, "tools", None),
                agent_permission=dict(getattr(agent, "permission", {}) or {}),
            )
            # apply_agent 已同步 emit activeAgentChanged → _on_agent_changed 会
            # 把下拉当前项设为该 agent 并显示恢复;此处不再复位下拉。
            InfoBar.success(
                title="",
                content=f"已套用 {agent.name} 预设",
                parent=self.window(),
                duration=2000,
                position=InfoBarPosition.BOTTOM,
            )
        except Exception as e:
            logger.warning(f"[ToolControlCard] 套用智能体预设失败: {e}")
            InfoBar.error(
                title="",
                content=f"套用 {name} 预设失败",
                parent=self.window(),
                duration=2500,
                position=InfoBarPosition.BOTTOM,
            )
            # 套用失败:复位下拉 + 隐藏恢复
            self._on_agent_changed("")

    def set_toggles(self, toggles: dict):
        """兼容旧 API:仅用于初始化占位,实际数据来自 controller"""
        if self._controller:
            self._card.show_content()
        else:
            self._card._rebuild()  # 兜底

    def get_toggles(self) -> dict:
        if self._controller:
            return self._controller.get_toggles()
        return {}

    def show_card(self):
        self._card.show_content()
        self.setVisible(True)

    def hide_card(self):
        self._card.hide_content()
        self.setVisible(False)
