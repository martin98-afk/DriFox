# -*- coding: utf-8 -*-
"""
GlobalCardController — Tab 级全局卡片控制器（单例）

负责系统配置卡片 / 服务商编辑 / Hook 编辑 / MCP 编辑四张全局卡片的
创建、注册、显隐与保存逻辑。这些卡片不再绑定单个对话窗口，统一托管在
TabManagerWindow 的全局卡片容器（GLOBAL_WINDOW_ID 作用域）中：

- 多窗口（Tab）下只存在一份，所有对话窗口共享；
- 打开时不再隐藏任何对话窗口的输入区（不再接入 per-window 的
  _on_system_card_opened/closed 输入隐藏回调）；
- 卡片内部互斥（system_card=True）仍保留，确保设置/编辑卡一次只显示一张。

per-window 的派生状态（如当前窗口选中的服务商、模型列表）由 _active_window()
指向当前激活对话窗口处理，保存后广播刷新所有窗口。
"""

import copy
from ... import window_registry
from typing import List, Optional

from loguru import logger
from PyQt5.QtCore import QTimer, Qt

from ...dependencies import base_settings
from .card_manager import GLOBAL_WINDOW_ID, CardManager, ContainerType


_controller: Optional["GlobalCardController"] = None


def get_global_card_controller() -> Optional["GlobalCardController"]:
    """获取全局卡片控制器单例（依赖 TabManagerWindow 已创建）"""
    global _controller
    if _controller is None:
        from ..tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        if tm is None:
            return None
        _controller = GlobalCardController(tm, tm._global_card_container)
    return _controller


class GlobalCardController:
    """Tab 级全局卡片控制器"""

    def __init__(self, tab_manager, global_card_container):
        self._tab_manager = tab_manager
        self._global_card_container = global_card_container
        self._card_manager = CardManager.get_instance()
        self.cfg = base_settings()

        # ── 懒构建的全局卡片实例 ──
        self._settings_popup = None
        self._settings_origin: tuple[str, str] | None = None
        # 构建中标志：LLMSettingsCard 构造链（Hook/MCP 子卡刷新）含
        # QCoreApplication.processEvents()，事件重入可能再次进入 ensure_settings_popup。
        # 若不加保护，会在 _settings_popup 赋值前递归构建多张设置卡（P024：重叠显示）。
        self._settings_popup_building = False
        self._settings_request_timer = None
        self._settings_request = None
        self._provider_edit_card = None
        self._return_to_settings_after_picker = True
        self._provider_picker_card = None
        self._provider_picker_popup = None
        # ── 服务商卡导航状态（卡内面包屑，单卡双视图）──
        # "picker" = 卡片墙；"edit" = 编辑表单。同一张卡（card_id="provider_picker"）
        # 内切换，全流程只占 1 个标题栏 tab。
        self._provider_view: str = "picker"
        # 进入编辑视图的来源，决定面包屑祖先项的回退目标：
        # "picker"   → 卡内切回卡片墙
        # "settings" → 关卡片 + open_settings("provider")
        self._provider_origin: str = "picker"
        # 面包屑当前项文本（「添加: xxx」/「编辑: xxx」）
        self._provider_form_title: str = "添加供应商"
        # ── 服务商卡导航状态（卡内面包屑，单卡双视图）──
        # "picker" = 卡片墙；"edit" = 编辑表单。同一张卡（card_id="provider_picker"）
        # 内切换，全流程只占 1 个标题栏 tab。
        self._provider_view: str = "picker"
        # 进入编辑视图的来源，决定面包屑祖先项的回退目标：
        # "picker"   → 卡内切回卡片墙
        # "settings" → 关卡片 + open_settings("provider")
        self._provider_origin: str = "picker"
        self._hook_edit_card = None
        self._mcp_edit_card = None
        self._provider_edit_popup = None
        # 供应商页内编辑态（设置页一页式流程；与全局 provider_picker 卡互不影响）
        self._inline_provider_mode = ""
        self._inline_provider_is_new = False
        self._inline_provider_origin = ""
        self._hook_edit_popup = None
        self._mcp_edit_popup = None
        self._diff_viewer_card = None
        self._chart_viewer_card = None

    # ───────────────────────────────────────────────────────────
    # 窗口辅助
    # ───────────────────────────────────────────────────────────

    def refresh_theme_styles(self):
        """主题/字号变更时刷新本层持有的全局卡片

        这些卡片 parent 挂在 TabManagerWindow 层，不在 main_widget widget
        树内，main_widget._apply_runtime_ui_settings 的 findChildren 扫不到，
        需由 TabManagerWindow._on_theme_changed 显式调用。

        [PERF] 隐藏卡跳过 + 置脏：主题刷新成本 ∝ 控件子树规模
        （设置弹窗 1087 子控件单次 ~260ms，其内部 40 个 ScrollArea 再各刷
        一遍）。隐藏卡用户看不见，刷新纯属白付；置 _theme_needs_refresh
        后由其自身 showEvent 补刷自愈（LLMSettingsCard 已有该链路）。
        无补刷链路的卡（实现 _theme_needs_refresh 才是协议）保守照常刷。

        [PERF] 跨链去重：设置弹窗同时挂在 main_widget 5a 的显式刷新列表里，
        批处理路径下同一周期内会被刷两遍（实测 ~520ms 白付）。5a 刷完会在
        卡上打 `_last_theme_refresh_cycle`，本层比对同周期号直接跳过。
        """
        from ...utils.theme_refresh import ThemeRefreshCoordinator

        _cycle = ThemeRefreshCoordinator.get_refresh_cycle()
        for card in (
            self._settings_popup,
            self._provider_edit_card,
            self._provider_picker_card,
            self._hook_edit_card,
            self._mcp_edit_card,
            self._diff_viewer_card,
            self._chart_viewer_card,
        ):
            if card is None:
                continue
            # [A2] hasattr 一并移入 try：已销毁 C++ 对象的属性访问会抛 RuntimeError
            # （wrapped C/C++ object deleted），原写在 try 外会让整个刷新循环中断，
            # 序列后续健康卡全部漏刷。RuntimeError 单独捕获跳过本卡，序列继续。
            try:
                if not hasattr(card, "refresh_style"):
                    continue
                # 本周期已由别处刷过（含 5a 打标）→ 跳过
                if getattr(card, "_last_theme_refresh_cycle", None) == _cycle:
                    continue
                # 仅对「有补刷链路」+ 隐藏的卡做门控，避免主题更新永久丢失
                if hasattr(card, "_theme_needs_refresh"):
                    if not card.isVisible():
                        card._theme_needs_refresh = True
                        continue
                card.refresh_style()
                card._last_theme_refresh_cycle = _cycle
            except RuntimeError:
                continue  # C++ 对象已销毁（本卡跳过，序列继续）
            except Exception as e:
                logger.warning(f"[GlobalCard] 卡片主题刷新失败: {e}")

    def _active_window(self):
        """当前激活的对话窗口（per-window 状态的读写目标）"""
        from ..tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        if tm is not None:
            w = tm.get_current_window()
            if w is not None and not getattr(w, "_is_destroyed", False):
                return w

        for w in window_registry.alive_window_instances():
            if not getattr(w, "_is_destroyed", False):
                return w
        return None

    def _all_windows(self) -> List:
        """所有未销毁的对话窗口"""

        result = []
        for w in window_registry.alive_window_instances():
            if not getattr(w, "_is_destroyed", False):
                result.append(w)
        return result

    def bind_ability_owner(self, page):
        """每个窗口的能力页各自持有桥，编辑结果应回到发起页。"""
        import weakref

        self._ability_page = weakref.ref(page)

    def _ability_owner(self):
        from PyQt5 import sip

        ref = getattr(self, "_ability_page", None)
        page = ref() if ref else None
        return page if page is not None and not sip.isdeleted(page) else self._settings_popup

    def _close_edit_card(self, card_id: str) -> None:
        """关闭编辑卡：移除对话窗口顶部 replace tab + 隐藏卡片 + 显示设置面板

        卡片内部关闭（关闭按钮/保存后）语义 = 真正关闭编辑卡，必须同步移除 tab。
        仅 hide_card 时，TabManagerWindow 的 120ms 去抖会因 settings 卡片可见
        而把「关闭」误判为「互斥切换」，导致 tab 残留（hook/provider/mcp 编辑卡）。
        """
        tm = self._tab_manager
        if tm is not None:
            try:
                tm.close_replace_card(card_id)
            except Exception:
                logger.warning(f"[GlobalCard] 移除 {card_id} replace tab 失败")
        self._card_manager.hide_card(card_id, GLOBAL_WINDOW_ID)
        if card_id in ("provider_picker", "provider_edit"):
            self._release_provider_edit_form()
        if card_id in ("mcp_edit", "hook_edit") and getattr(self, "_ability_page", None):
            owner = self._ability_owner()
            if owner is not None and owner is not self._settings_popup:
                owner.reveal()
                return
        if card_id != "provider_picker" or self._return_to_settings_after_picker:
            self._card_manager.show_card("settings", GLOBAL_WINDOW_ID)

    def _release_provider_edit_form(self):
        """编辑结束即释放一次性表单；下次进入原本就会重新构建。"""
        form = self._provider_edit_popup
        if form is None:
            return
        self._provider_edit_popup = None
        for shell in (self._provider_picker_card, self._provider_edit_card):
            if shell is not None:
                shell.content_layout.removeWidget(form)
                shell.clear_save_button()
        form.hide()
        form.dispose()

    # ───────────────────────────────────────────────────────────
    # 懒构建：系统设置大卡
    # ───────────────────────────────────────────────────────────

    def prepare_settings(self):
        """只准备首次可见的页面。悬停后未点击也要回收网页。"""
        self.ensure_settings_popup()
        card = self._settings_popup
        if card is not None and card.isHidden() and card._current_tab == "personal":
            card.personalInfoPage.prepare_view()

    def ensure_settings_popup(self):
        """性能优化：懒构建设置弹窗（重型，隐藏构件），仅构建一次

        重入保护：LLMSettingsCard 构造链（子卡 _refresh 含 QCoreApplication.processEvents）
        可能事件重入再次进入本方法；若 `_settings_popup` 尚未赋值（先构造后赋值），
        会递归构建多张设置卡 → 容器内多卡重叠（P024）。构建中标志直接短路重入调用。
        """
        if self._settings_popup is not None:
            return
        # ★ 拖动守卫：窗口拖拽期间禁止同步构建。LLMSettingsCard 构造链
        # （MCPListSettingCard._refresh 含 QCoreApplication.processEvents）
        # 会创建原生子窗口/干扰焦点捕获，Windows 据此取消标题栏拖动的
        # SC_MOVE 模态循环 → 窗口被系统弹回拖动起点（用户看到的
        # "拖完又跳回原位置"，[DRAG-POS] 日志 2026-09-01 现场定位）。
        # 延迟重试而非丢弃，保证懒构建语义不变；读模块属性避免值拷贝。
        from ...utils import window_drag_state as _wds

        if _wds.any_window_dragging:
            QTimer.singleShot(800, self.ensure_settings_popup)
            return
        if self._settings_popup_building:
            # 事件重入：正在构建中，直接返回（外层构建完成后 _settings_popup 已赋值）
            return
        self._settings_popup_building = True
        try:
            from .settings.llm_settings_card import LLMSettingsCard

            # 直接在整窗宿主中构建，避免首次显示先后挂到主窗、覆盖层和整窗宿主。
            host = getattr(self._tab_manager, "_settings_fullwindow_host", None)
            self._settings_popup = LLMSettingsCard(host if host is not None else self._tab_manager)
            self._settings_popup.setVisible(False)
            self._connect_settings_page()
            self._settings_popup.closed.connect(lambda: self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID))
            self._settings_popup.closed.connect(self._return_to_settings_origin)
            # 注册到 CardManager 与全局容器（system_card=True 仅做全局互斥，不隐藏输入区）
            mgr = self._card_manager
            mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "settings", self._settings_popup, system_card=True)
            if host is None:
                self._global_card_container.add_card("settings", self._settings_popup)
            else:
                self._global_card_container.add_card("settings", self._settings_popup, host_layout=host.layout())
            # Phase D：构建插件设置分区（无注册卡片时整体隐藏，存量布局零变化）
            try:
                self._settings_popup.rebuild_plugin_cards()
            except Exception as e:
                logger.warning(f"[GlobalCard] 插件设置分区初始化失败: {e}")
        finally:
            self._settings_popup_building = False

    # ───────────────────────────────────────────────────────────
    # 显示入口
    # ───────────────────────────────────────────────────────────

    def _connect_settings_page(self):
        self._settings_popup.configChanged.connect(self.on_settings_config_changed)
        self._settings_popup.closed.connect(self._close_inline_provider_view)

        # 连接服务商添加/编辑信号：设置页内切换，不弹全局卡（对齐 codefox 一页式）
        self._settings_popup.llmProviderCard.showAddProviderCard.connect(self._show_provider_add_inline)
        self._settings_popup.llmProviderCard.showEditProviderCard.connect(self._show_provider_edit_inline)
        self._settings_popup.llmProviderCard.presetPicked.connect(self._inline_provider_wall_pick)
        self._settings_popup.providerInlineLeaveRequested.connect(self._close_inline_provider_view)
        self._settings_popup.providerInlineBackRequested.connect(self._provider_inline_back)

    @classmethod
    def embedded_settings(cls, parent, manager, tab):
        """独立控制器仅连接页内动作，不占用全局卡片 ID 和原窗口的编辑状态。"""
        from .settings.llm_settings_card import LLMSettingsCard

        controller = cls(manager, None)
        page = controller._settings_popup = LLMSettingsCard(parent)
        page._embedded_controller = controller
        controller._connect_settings_page()
        page.rebuild_plugin_cards()
        page.set_fullwindow_mode(True)
        page._open_nav_page(tab)
        return page

    def _defer_settings_request(self, action) -> bool:
        """拖动或重入时保留最后一次显式打开意图，预热完成不能代替显示。"""
        from ...utils import window_drag_state

        if self._settings_popup is not None or not (
            window_drag_state.any_window_dragging or self._settings_popup_building
        ):
            if self._settings_request_timer is not None:
                self._settings_request_timer.stop()
                self._settings_request = None
            return False
        if self._settings_request_timer is None:
            timer = self._settings_request_timer = QTimer(self._tab_manager)
            timer.setSingleShot(True)
            timer.timeout.connect(self._resume_settings_request)
        self._settings_request = action
        self._settings_request_timer.start(50)
        return True

    def _resume_settings_request(self):
        action, self._settings_request = self._settings_request, None
        if action is not None:
            action()

    def _remember_settings_origin(self):
        # 设置与插件页互斥。切换设置子页时保留最初的来源，显式返回才恢复。
        tm = self._tab_manager
        tab_id = getattr(getattr(tm, "_tab_panel", None), "active_titlebar_list_id", None)
        self._settings_origin = (tm._current_scope_key(), tab_id) if tab_id else None

    def _return_to_settings_origin(self):
        origin, self._settings_origin = self._settings_origin, None
        if not origin:
            return
        scope, tab_id = origin
        tm, card = self._tab_manager, self._settings_popup

        def resume():
            from PyQt5 import sip

            if sip.isdeleted(tm) or card is not self._settings_popup or not card.isHidden():
                return
            if tm._current_scope_key() == scope and not tm._tab_panel.active_titlebar_list_id:
                tm.activate_registered_titlebar_tab(tab_id)

        # 等关闭动画和整窗设置的显示状态都已交接。
        QTimer.singleShot(0, resume)

    def toggle_settings(self):
        """切换设置卡片的显示"""
        if self._defer_settings_request(self.toggle_settings):
            return
        host = getattr(self._tab_manager, "_settings_fullwindow_host", None)
        if host is not None and host.isVisible() and self._card_manager.is_card_visible("settings", GLOBAL_WINDOW_ID):
            host.animate(opening=host.closing)
            return
        if self._settings_popup is None or self._settings_popup.isHidden():
            self._remember_settings_origin()
        # 首建已同步插件导航，关闭也不需要刷新列表。
        if self._settings_popup is None:
            self.ensure_settings_popup()
        elif self._settings_popup.isHidden():
            try:
                self._settings_popup.rebuild_plugin_cards()
            except Exception as e:
                logger.warning(f"[GlobalCard] 插件设置分区重建失败: {e}")
        self._card_manager.toggle_card("settings", GLOBAL_WINDOW_ID)

    def open_settings(self, initial_tab: "str | None" = None):
        """打开设置卡片并确保宿主窗口前置

        Args:
            initial_tab: 打开后切换到的导航页 tab_id（如 "appearance"/"plugins"），
                None 保持上次停留页；未知 tab_id 由 _set_active_page 内部守卫静默忽略
        """
        if self._defer_settings_request(lambda: self.open_settings(initial_tab)):
            return
        self.ensure_settings_popup()
        if self._settings_popup.isHidden():
            self._remember_settings_origin()
        # 先切页再显示：已打开时切 tab 不闪；show_card 只开不关（原 toggle_card 语义
        # 会在「设置卡已打开」时把跳转点击吞成关闭，用户被迫点两次）
        if initial_tab:
            self._settings_popup._set_active_page(initial_tab)
        host = getattr(self._tab_manager, "_settings_fullwindow_host", None)
        if host is not None and host.closing:
            host.animate(True)
        self._card_manager.show_card("settings", GLOBAL_WINDOW_ID)
        if self._card_manager.is_card_visible("settings", GLOBAL_WINDOW_ID):
            tm = self._tab_manager
            if tm.isMinimized():
                tm.showNormal()
            tm.activateWindow()
            tm.raise_()
            self._settings_popup.raise_()
            self._settings_popup.activateWindow()

    def open_plugin_settings(self, plugin: str, *, tab: str = "", section: str = "", check_access=None) -> bool:
        """只接受插件内的页面名，独立页与插件详情互斥。拖动期间沿用设置卡的延迟队列。"""
        if not plugin or ":" in plugin or ":" in tab or (tab and section):
            return False
        if section not in ("", "auto", "config", "perms", "about"):
            return False
        def resume():
            try:
                if check_access is not None:
                    check_access()
            except PermissionError:
                return
            self.open_plugin_settings(plugin, tab=tab, section=section, check_access=check_access)

        if self._defer_settings_request(resume):
            return True
        self.ensure_settings_popup()
        popup = self._settings_popup
        if popup is None or not popup.select_plugin_settings(plugin, tab=tab, section=section):
            return False
        self.open_settings()
        return self._card_manager.is_card_visible("settings", GLOBAL_WINDOW_ID)

    def close_plugin_settings(self, plugin: str) -> bool:
        """只允许关闭当前属于调用方的设置页，走设置卡原有的关闭链。"""
        popup = self._settings_popup
        if not plugin or popup is None or not popup.showing_plugin_settings(plugin):
            return False
        if not self._card_manager.is_card_visible("settings", GLOBAL_WINDOW_ID):
            return False
        popup.closed.emit()
        return True

    def open_personal_settings(self):
        if self._defer_settings_request(self.open_personal_settings):
            return
        self.open_settings("personal")
        page = self._settings_popup.personalInfoPage
        page.setFocus()
        page.reveal_setting("cloud_sync")

    def open_secret_settings(self):
        if self._defer_settings_request(self.open_secret_settings):
            return
        self.open_settings("personal")
        self._settings_popup.personalInfoPage.reveal_setting("secret_mode")

    def on_settings_config_changed(self):
        """外观设置变更 → 刷新所有窗口的模型列表 + 批量主题刷新"""

        for win in self._all_windows():
            try:
                win._on_settings_config_changed()
            except Exception as e:
                logger.warning(f"[GlobalCard] 窗口配置刷新失败: {e}")

    # ───────────────────────────────────────────────────────────
    # 服务商编辑卡片
    # ───────────────────────────────────────────────────────────

    def _ensure_provider_edit_card(self):
        """确保服务商编辑卡片已创建并注册到全局作用域"""
        if self._provider_edit_card is not None:
            return
        from .settings.base_settings_card import BaseSettingsCard
        from .settings.provider_edit_web_card import ProviderEditWebCard

        self._provider_edit_card = BaseSettingsCard("供应商配置", icon_svg="大模型", parent=self._tab_manager)
        self._provider_edit_card.setMinimumHeight(300)
        self._provider_edit_card.set_height_mode("content")
        self._provider_edit_popup = ProviderEditWebCard(parent=self._provider_edit_card)
        # P0 回退：760 限宽系美化批自拟参数，用户否决——表单恢复铺满容器
        self._provider_edit_popup.saved.connect(
            lambda name, info: self._on_provider_edit_saved(name, info, is_new=True)
        )
        self._provider_edit_popup.closed.connect(self._on_provider_edit_closed)
        self._provider_edit_card.content_layout.addWidget(self._provider_edit_popup)
        self._provider_edit_card.set_save_button_handler(self._provider_edit_popup._on_save)
        self._provider_edit_card.setVisible(False)
        self._provider_edit_card.closed.connect(self._on_provider_edit_card_closed)
        mgr = self._card_manager
        mgr.register_card(
            GLOBAL_WINDOW_ID, ContainerType.TOP, "provider_edit", self._provider_edit_card, system_card=True
        )
        self._global_card_container.add_card("provider_edit", self._provider_edit_card)

    def _ensure_provider_picker_card(self):
        """确保服务商卡已创建并注册（懒构建；卡内含卡片墙/编辑表单两级视图）"""
        if self._provider_picker_card is not None:
            return
        from .settings.base_settings_card import BaseSettingsCard
        from .settings.provider_picker_card import ProviderPickerCard

        self._provider_picker_card = BaseSettingsCard("供应商", icon_svg="大模型", parent=self._tab_manager)
        self._provider_picker_card.setMinimumHeight(300)
        self._provider_picker_card.set_height_mode("content")
        self._provider_picker_popup = ProviderPickerCard(parent=self._provider_picker_card)
        # 点预置卡 → 带预置参数进编辑表单；点「自定义」→ 原手工表单
        self._provider_picker_popup.providerPicked.connect(self._show_provider_preset_card)
        self._provider_picker_popup.customPicked.connect(self._show_provider_custom_card)
        self._provider_picker_card.content_layout.addWidget(self._provider_picker_popup)
        self._provider_picker_card.setVisible(False)
        # 关闭按钮（SystemCardFrame 自带 ×）直接 setVisible(False) 会绕过
        # CardManager → 显隐事件不发布 → 标题栏 tab 残留。接 closed 走统一
        # 关闭链（与 provider_edit/hook_edit 对称）。
        self._provider_picker_card.closed.connect(self._on_provider_picker_card_closed)
        mgr = self._card_manager
        mgr.register_card(
            GLOBAL_WINDOW_ID, ContainerType.TOP, "provider_picker", self._provider_picker_card, system_card=True
        )
        self._global_card_container.add_card("provider_picker", self._provider_picker_card)

    def _show_provider_picker_card(self, *, return_to_settings: bool = True):
        """显示服务商卡（卡片墙视图；添加服务商的统一入口）"""
        self._return_to_settings_after_picker = return_to_settings
        self._ensure_provider_picker_card()
        self._provider_view = "picker"
        self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._mount_provider_view()
        self._card_manager.show_card("provider_picker", GLOBAL_WINDOW_ID)

    def _mount_provider_view(self):
        """把当前视图 widget 装进服务商卡内容区（卡片墙 ↔ 编辑表单互斥挂载）

        卡片墙常驻复用；回到卡片墙代表丢弃编辑，及时释放一次性表单。
        """
        card = self._provider_picker_card
        layout = card.content_layout
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
        if self._provider_view == "picker":
            self._release_provider_edit_form()
            wall = self._provider_picker_popup
            # 每次进入卡片墙视图都按当前注册表重建：provider 插件热装/卸载
            # 后注册表已变，懒构建的旧快照必须丢弃（装完插件再打开必是新内容）
            wall.rebuild()
            # 顶对齐：内容区 QVBoxLayout 在唯一子项不可扩展时会把它垂直居中，
            # 短页面（筛选后的列表/精简表单）就出现上下大留白
            layout.addWidget(wall, 0, Qt.AlignTop)
            wall.show()
            card.clear_save_button()
            # 卡片墙是唯一层级：标题即可，无需面包屑
            card.set_breadcrumb([])
        else:
            form = self._provider_edit_popup
            if form is not None:
                layout.addWidget(form, 0, Qt.AlignTop)
                form.show()
                card.set_save_button_handler(form._on_save)
                card.set_breadcrumb(
                    [
                        {"text": "供应商", "handler": self._on_provider_breadcrumb_root},
                        {"text": self._provider_form_title},
                    ]
                )
        card.updateGeometry()

    def refresh_provider_wall(self):
        """插件变更广播回调：卡片墙处于 picker 视图且已挂载显示时重建

        由 main_widget._on_plugin_hot_reload 在 plugin_changed 广播时调用，
        覆盖「卡片墙/其 tab 开着时装了 provider 插件」的场景。编辑视图或
        卡片未构建时不动作（墙隐藏，下次打开 _mount_provider_view 会重建）。
        """
        if self._provider_picker_card is None or self._provider_view != "picker":
            return
        wall = self._provider_picker_popup
        if wall is None or wall.isHidden():
            return
        wall.rebuild()

    def _on_provider_breadcrumb_root(self):
        """面包屑根节点「服务商」点击 → 按来源回退（用户裁决：按来源回退）"""
        if self._provider_origin == "settings":
            # 回设置卡的服务商列表页
            self._close_edit_card("provider_picker")
            self.open_settings("provider")
            return
        # 回卡片墙（同卡内切视图，丢弃表单内容——用户裁决：不弹确认）
        self._provider_view = "picker"
        self._mount_provider_view()

    def _show_provider_preset_card(self, provider_name: str):
        """卡片墙选中某服务商 → 带预置参数进编辑表单（只补 API_KEY）"""
        self._enter_provider_edit_view(
            origin="picker",
            title=f"添加: {provider_name}" if provider_name else "添加供应商",
            provider_name="",
            provider_info={},
            is_new=True,
            preset_provider=provider_name,
        )

    def _show_provider_custom_card(self):
        """「自定义供应商」→ 原手工表单（全参数自填）"""
        self._enter_provider_edit_view(
            origin="picker",
            title="添加供应商",
            provider_name="",
            provider_info={},
            is_new=True,
            preset_provider="",
        )

    def _enter_provider_edit_view(
        self,
        *,
        origin: str,
        title: str,
        provider_name: str,
        provider_info: dict,
        is_new: bool,
        preset_provider: str = "",
    ):
        """进入编辑视图（同一张服务商卡内切页，不新增 tab）

        Args:
            origin: 回退来源，"picker"=卡片墙 / "settings"=设置卡服务商页
            title: 面包屑当前项文本（「添加: xxx」/「编辑: xxx」）
        """
        from .settings.provider_edit_web_card import ProviderEditWebCard

        self._ensure_provider_picker_card()
        # 旧表单销毁（每次进入都重建——现状语义，表单状态不跨次保留）
        self._release_provider_edit_form()
        self._provider_edit_popup = ProviderEditWebCard(
            provider_name=provider_name,
            provider_info=provider_info,
            is_new=is_new,
            parent=self._provider_picker_card,
            preset_provider=preset_provider,
        )
        self._provider_edit_popup.saved.connect(
            lambda name, info: self._on_provider_edit_saved(name, info, is_new=is_new)
        )
        self._provider_edit_popup.closed.connect(self._on_provider_edit_closed)
        from ...utils.design_tokens import apply_font_size_to_widget

        apply_font_size_to_widget(self._provider_edit_popup, 14)
        self._provider_origin = origin
        self._provider_view = "edit"
        self._provider_form_title = title
        self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._mount_provider_view()
        self._card_manager.show_card("provider_picker", GLOBAL_WINDOW_ID)

    def _show_provider_add_card(self):
        """显示添加服务商卡片（P1-7 起先走卡片墙）"""
        self._show_provider_picker_card()

    def _on_provider_picker_card_closed(self):
        """服务商卡（SystemCardFrame）关闭回调 → 移除 tab + 回设置面板

        × 必须走统一关闭链，否则卡片自身 setVisible(False) 绕过
        CardManager，tab 残留。
        """
        self._close_edit_card("provider_picker")

    def _show_provider_edit_card(self, config_id: str, provider_info: dict):
        """显示编辑服务商（同一张服务商卡的编辑视图，origin=settings）"""
        display_name = provider_info.get("name", "") or provider_info.get("provider_name", config_id)
        if "provider_name" not in provider_info:
            provider_info["provider_name"] = display_name
        self._return_to_settings_after_picker = True
        self._enter_provider_edit_view(
            origin="settings",
            title=f"编辑: {display_name}",
            provider_name=provider_info["provider_name"],
            provider_info=provider_info,
            is_new=False,
        )

    def _persist_provider_edit(self, provider_name: str, provider_info: dict, is_new: bool) -> tuple[bool, str]:
        """供应商保存落盘与 config_id 迁移（全局卡与页内编辑共用）。

        返回 (是否保存成功, 新 config_id)。配置冲突时弹窗并返回 False，
        调用方保持当前编辑态不关闭。
        """
        saved_providers = copy.deepcopy(self.cfg.llm_saved_providers.value) or {}
        from ...dependencies import provider_profiles

        # 编辑时改 (API_URL, API_KEY) → config_id 换成新 hash，旧条目被删除。
        # 旧 id 必须在 apply_provider_save 覆盖 provider_info["config_id"] 前捕获：
        # 窗口 _current_provider_name 与全局 llm_selected_model 存的都是旧 id，
        # 不迁移的话紧随其后的 _load_model_configs 会判定「当前选择已失效」，
        # 回退到服务商列表第一项（用户看到模型选择被重置）。
        old_config_id = "" if is_new else str(provider_info.get("config_id", "") or "")

        try:
            new_config_id = provider_profiles.apply_provider_save(saved_providers, provider_info, provider_name, is_new=is_new)
        except provider_profiles.ProviderConfigCollision as exc:
            from ..common_dialogs import InfoDialog

            existing = f"「{exc.existing_name}」" if exc.existing_name else "已有供应商"
            _dialog = InfoDialog(
                title="这个连接已添加",
                content=f"{existing}已使用相同的服务地址和 API Key。\n\n"
                "要添加模型，请返回列表编辑已有供应商。要新建连接，请换用其他服务地址或 API Key。",
                confirm_text="知道了",
                parent=self._tab_manager,
            )
            _dialog.exec_()
            return False, ""

        self.cfg.set(self.cfg.llm_saved_providers, saved_providers, save=True)

        # 各窗口选中服务商随 config_id 迁移。
        # 判据只能是旧 id → 新 id 的映射本身：apply_provider_save 落盘时按
        # merge 语义新建了 dict，不能用 `saved_providers.get(new_config_id)
        # is provider_info` 判身份（该判定在 merge 改造后恒为 False，迁移静默失效）。
        if old_config_id and old_config_id != new_config_id and old_config_id not in saved_providers:
            if self.cfg.llm_selected_model.value == old_config_id:
                self.cfg.set(self.cfg.llm_selected_model, new_config_id, save=True)
            for win in self._all_windows():
                try:
                    if getattr(win, "_current_provider_name", "") == old_config_id:
                        win._current_provider_name = new_config_id
                except Exception:
                    pass
        return True, str(new_config_id or "")

    def _refresh_after_provider_save(self, provider_name: str) -> None:
        """模型选择卡片数据将在下次打开时自动刷新，并提示保存成功。"""
        for win in self._all_windows():
            try:
                win._load_model_configs()
            except Exception:
                pass

        from ...qt.info_bar import InfoBar, InfoBarPosition

        InfoBar.success(
            "已保存",
            f"供应商 '{provider_name}' 已保存",
            parent=self._tab_manager,
            duration=2000,
            position=InfoBarPosition.BOTTOM,
        )

    def _on_provider_edit_saved(self, provider_name: str, provider_info: dict, is_new: bool = False):
        """服务商编辑保存后的回调（全局卡路径）。"""
        ok, _new_id = self._persist_provider_edit(provider_name, provider_info, is_new)
        if not ok:
            return
        # 隐藏服务商卡（同步移除 replace tab），显示设置卡
        self._close_edit_card("provider_picker")
        self._refresh_after_provider_save(provider_name)

    # ── 设置页内供应商配置（单页切换，对齐 codefox）──────────────

    def _provider_inline_card(self):
        card = self.__dict__.get("_settings_popup")
        if card is None or not hasattr(card, "show_provider_wall"):
            return None
        return card

    def open_provider_workspace(self, view: str = "list", config_id: str = "", provider_info: dict = None):
        """从模型选择卡片/引导页跳到设置 › 供应商页对应视图（同一个 Web 页）。"""
        self.open_settings("provider")
        card = self._provider_inline_card()
        if card is None:
            return
        if view == "wall":
            self._show_provider_add_inline()
        elif view == "edit" and config_id and provider_info is not None:
            self._show_provider_edit_inline(config_id, provider_info)
        else:
            self._close_inline_provider_view()

    def _close_inline_provider_view(self, *, refresh: bool = False) -> None:
        """关闭页内添加/编辑视图，回到供应商列表（丢弃未保存修改）。"""
        self._inline_provider_mode = ""
        self._inline_provider_is_new = False
        self._inline_provider_origin = ""
        card = self._provider_inline_card()
        if card is not None:
            card.end_provider_inline(refresh=bool(refresh))

    def _provider_inline_back(self) -> None:
        """表单/供应商墙内返回：添加表单回供应商墙，编辑表单回列表。"""
        card = self._provider_inline_card()
        if card is None:
            return
        if self._inline_provider_mode == "edit" and self._inline_provider_origin == "wall":
            card.close_provider_form()
            self._inline_provider_mode = "picker"
            self._inline_provider_is_new = True
            self._inline_provider_origin = "wall"
            card.show_provider_wall()
            return
        self._close_inline_provider_view()

    def _show_provider_add_inline(self):
        """供应商页内添加：列表直接切供应商墙（搜索框保持不变）。"""
        card = self._provider_inline_card()
        if card is None:
            return
        self._inline_provider_mode = "picker"
        self._inline_provider_is_new = True
        self._inline_provider_origin = "wall"
        card.show_provider_wall()

    def _inline_provider_wall_pick(self, provider_name: str):
        name = str(provider_name or "")
        if name in ("__custom__", "__CUSTOM__") or not name:
            self._inline_provider_choose_custom()
            return
        self._inline_provider_choose_preset(name)

    def _inline_provider_choose_preset(self, provider_name: str):
        self._enter_inline_provider_edit(
            title=f"添加: {provider_name}",
            provider_name="",
            provider_info={},
            is_new=True,
            preset_provider=provider_name,
            origin="wall",
        )

    def _inline_provider_choose_custom(self):
        self._enter_inline_provider_edit(
            title="添加供应商",
            provider_name="",
            provider_info={},
            is_new=True,
            preset_provider="",
            origin="wall",
        )

    def _show_provider_edit_inline(self, config_id: str, provider_info: dict):
        """供应商页内编辑：直接进入页内编辑表单（含模型表）。"""
        card = self._provider_inline_card()
        if card is None:
            return
        info = dict(provider_info or {})
        display_name = info.get("name", "") or info.get("provider_name", config_id)
        if "provider_name" not in info:
            info["provider_name"] = display_name
        if config_id and "config_id" not in info:
            info["config_id"] = str(config_id)
        self._enter_inline_provider_edit(
            title=f"编辑: {display_name}",
            provider_name=info["provider_name"],
            provider_info=info,
            is_new=False,
            origin="list",
        )

    def _enter_inline_provider_edit(
        self,
        *,
        title: str,
        provider_name: str,
        provider_info: dict,
        is_new: bool,
        preset_provider: str = "",
        origin: str = "wall",
    ):
        card = self._provider_inline_card()
        if card is None:
            return
        from .settings.provider_edit_web_card import ProviderEditWebCard

        web_page = card.provider_web_page() if hasattr(card, "provider_web_page") else None
        form = ProviderEditWebCard(
            provider_name=provider_name,
            provider_info=provider_info,
            is_new=is_new,
            parent=card,
            preset_provider=preset_provider,
            embedded_page=web_page,
        )
        form.saved.connect(
            lambda name, info, _is_new=is_new: self._on_inline_provider_edit_saved(name, info, _is_new)
        )
        form.closed.connect(self._provider_inline_back)
        self._inline_provider_mode = "edit"
        self._inline_provider_is_new = bool(is_new)
        self._inline_provider_origin = origin if origin in ("wall", "list") else "list"
        card.open_provider_form(form)

    def _on_inline_provider_edit_saved(self, provider_name: str, provider_info: dict, is_new: bool):
        ok, _new_id = self._persist_provider_edit(provider_name, provider_info, is_new)
        if not ok:
            return
        # 保存后回到供应商列表并刷新
        self._close_inline_provider_view(refresh=True)
        self._refresh_after_provider_save(provider_name)

    def _on_provider_edit_closed(self):
        """服务商表单取消后的回调（表单内「取消」钮 → 关整张卡回设置卡）"""
        self._close_edit_card("provider_picker")

    def _on_provider_edit_card_closed(self):
        """服务商编辑卡片（SystemCardFrame）关闭回调 → 回到设置面板"""
        self._close_edit_card("provider_edit")

    # ───────────────────────────────────────────────────────────
    # Hook 编辑卡片
    # ───────────────────────────────────────────────────────────

    def _open_capability_hook_editor(self, hook_id: str = "", hook_data: dict | None = None) -> bool:
        """Hook 新增/编辑统一走能力管理页的网页内嵌表单（Qt HookEditCard 已在 9c5545ce8 移除）"""
        owner = None
        bound = self._ability_owner()
        if bound is not None and hasattr(bound, "open_hook_editor"):
            owner = bound
        else:
            try:
                from ...ui_plugin_registry import UIPluginRegistry

                reg = UIPluginRegistry.get_instance()
                for inst_map in list(getattr(reg, "_card_widget_instances", {}).values()):
                    w = (inst_map or {}).get("capability-manager")
                    if w is not None and hasattr(w, "open_hook_editor"):
                        from PyQt5 import sip

                        if not sip.isdeleted(w):
                            owner = w
                            break
            except Exception:
                pass
        if owner is None:
            try:
                from ...ui_plugin_registry import UIPluginRegistry

                reg = UIPluginRegistry.get_instance()
                reg.reveal_floating_card("capability-manager")
                for inst_map in list(getattr(reg, "_card_widget_instances", {}).values()):
                    w = (inst_map or {}).get("capability-manager")
                    if w is not None and hasattr(w, "open_hook_editor"):
                        owner = w
                        break
            except Exception as e:
                logger.warning(f"[GlobalCard] 打开能力管理失败: {e}")
        if owner is not None and hasattr(owner, "open_hook_editor"):
            owner.open_hook_editor(hook_id, dict(hook_data or {}) if hook_data else {})
            return True
        logger.warning("[GlobalCard] 未能找到承载 Hook 编辑表单的能力管理视图")
        return False

    def _ensure_hook_edit_card(self):
        """保留签名兼容历史调用；Qt HookEditCard 已移除，不再创建"""
        return

    def _show_hook_add_card(self):
        """显示新增 Hook 编辑器（跳转到能力管理页内嵌表单）"""
        self._open_capability_hook_editor("", {})

    def _show_hook_edit_card(self, hook_id: str, hook_data: dict):
        """显示编辑 Hook 编辑器（跳转到能力管理页内嵌表单）"""
        self._open_capability_hook_editor(hook_id, hook_data or {})

    def _on_hook_edit_saved(self, values: dict):
        """Hook 保存回调（全局生效 + 广播所有窗口后端重载）"""
        self._close_edit_card("hook_edit")

        if self._ability_owner() is None:
            return
        hook_card = getattr(self._ability_owner(), "hookListCard", None)
        if hook_card is None:
            # [懒态守卫 #39b] hooks 页未进入 → 编辑卡无从打开 → 残留回调安全早退
            self._close_edit_card("hook_edit")
            return
        if self._hook_edit_popup is None or not hasattr(self._hook_edit_popup, "get_original_data"):
            return
        original = self._hook_edit_popup.get_original_data()
        hook_id = original.get("id", "") if original else ""
        hm = hook_card._hook_manager

        # ── inject_agent_identity hook：同步下拉框选择到 Settings.llm_primary_agent ──
        if hook_id == "builtin_inject_agent_identity" and "agent" in values:
            try:
                selected_agent = values["agent"]
                self.cfg.llm_primary_agent.value = selected_agent
                for win in self._all_windows():
                    try:
                        if win.backend and win.backend.engine_state:
                            win.backend.invalidate_prompt()
                    except Exception:
                        pass
                logger.info(f"[GlobalCard] llm_primary_agent = {selected_agent}, session cache invalidated")
            except Exception as e:
                logger.warning(f"[GlobalCard] Failed to sync llm_primary_agent: {e}")

        if hook_id and hm:
            hm.edit_hook_by_id(hook_id, values)
            hm.reload_global_hooks(str(hook_card._hooks_config_file))
            hook_card._refresh(reload=True)
        elif hm:
            add_kwargs = dict(
                event=values["event"],
                command=values["command"],
                matcher=values["matcher"],
                hook_type=values["type"],
                enabled=values["enabled"],
            )
            if "commandWindows" in values:
                add_kwargs["commandWindows"] = values["commandWindows"]
            hook_card._add_hook(**add_kwargs)

        # 广播给所有窗口后端重载 Hook（全局配置已落盘）
        hooks_file = str(hook_card._hooks_config_file)
        for win in self._all_windows():
            try:
                if win.backend and win.backend.hook_manager:
                    win.backend.hook_manager.reload_global_hooks(hooks_file)
            except Exception:
                pass

    def _on_hook_edit_closed(self):
        """Hook 编辑关闭回调"""
        self._close_edit_card("hook_edit")

    def _on_hook_edit_card_closed(self):
        """Hook 编辑卡片（SystemCardFrame）关闭回调 → 回到设置面板"""
        self._close_edit_card("hook_edit")

    # ───────────────────────────────────────────────────────────
    # MCP 编辑卡片
    # ───────────────────────────────────────────────────────────

    def _ensure_mcp_edit_card(self):
        """确保 MCP 编辑卡片已创建并注册到全局作用域"""
        if self._mcp_edit_card is not None:
            return
        from .settings.base_settings_card import BaseSettingsCard

        self._mcp_edit_card = BaseSettingsCard("MCP 服务器", icon_svg="MCP", parent=self._tab_manager)
        self._mcp_edit_card.setMinimumHeight(200)
        self._mcp_edit_card.set_height_mode("content")
        self._mcp_edit_popup = None
        self._mcp_edit_card.setVisible(False)
        self._mcp_edit_card.closed.connect(self._on_mcp_edit_card_closed)
        mgr = self._card_manager
        mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "mcp_edit", self._mcp_edit_card, system_card=True)
        self._global_card_container.add_card("mcp_edit", self._mcp_edit_card)

    def _show_mcp_add_card(self):
        """显示添加 MCP 服务器卡片"""
        from .settings.mcp_setting_card import MCPEditCard

        self._ensure_mcp_edit_card()
        self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._mcp_edit_card.set_title("添加 MCP 服务器", icon_svg="MCP")
        self._mcp_edit_popup = MCPEditCard(server_data=None, parent=self._mcp_edit_card)
        self._mcp_edit_popup.saved.connect(self._on_mcp_edit_saved)
        self._mcp_edit_popup.closed.connect(self._on_mcp_edit_closed)
        while self._mcp_edit_card.content_layout.count():
            item = self._mcp_edit_card.content_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._mcp_edit_card.content_layout.addWidget(self._mcp_edit_popup)
        self._mcp_edit_card.set_save_button_handler(lambda: self._mcp_edit_popup._on_save())
        self._setup_mcp_edit_mode_buttons()
        from ...utils.design_tokens import apply_font_size_to_widget

        apply_font_size_to_widget(self._mcp_edit_popup, 14)
        self._card_manager.show_card("mcp_edit", GLOBAL_WINDOW_ID)

    def _show_mcp_edit_card(self, name: str, server_data: dict):
        """显示编辑 MCP 服务器卡片"""
        from .settings.mcp_setting_card import MCPEditCard

        self._ensure_mcp_edit_card()
        self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._mcp_edit_card.set_title(f"编辑: {name}", icon_svg="MCP")
        self._mcp_edit_popup = MCPEditCard(server_data=server_data, parent=self._mcp_edit_card)
        self._mcp_edit_popup.saved.connect(self._on_mcp_edit_saved)
        self._mcp_edit_popup.closed.connect(self._on_mcp_edit_closed)
        while self._mcp_edit_card.content_layout.count():
            item = self._mcp_edit_card.content_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._mcp_edit_card.content_layout.addWidget(self._mcp_edit_popup)
        self._mcp_edit_card.set_save_button_handler(lambda: self._mcp_edit_popup._on_save())
        self._setup_mcp_edit_mode_buttons()
        from ...utils.design_tokens import apply_font_size_to_widget

        apply_font_size_to_widget(self._mcp_edit_popup, 14)
        self._card_manager.show_card("mcp_edit", GLOBAL_WINDOW_ID)

    def _setup_mcp_edit_mode_buttons(self):
        """设置 MCP 编辑卡头的模式切换按钮"""
        self._mcp_edit_popup.modeChanged.connect(self._refresh_mcp_mode_buttons)
        self._refresh_mcp_mode_buttons(self._mcp_edit_popup._json_mode)

    def _refresh_mcp_mode_buttons(self, is_json: bool):
        """刷新 MCP 编辑卡头的模式切换按钮状态"""
        self._mcp_edit_card.set_mode_buttons(
            [
                {
                    "label": "表单",
                    "active": not is_json,
                    "handler": lambda: self._try_toggle_to_form(),
                },
                {
                    "label": "JSON",
                    "active": is_json,
                    "handler": lambda: self._try_toggle_to_json(),
                },
            ]
        )

    def _try_toggle_to_form(self):
        if self._mcp_edit_popup and not self._mcp_edit_popup._json_mode:
            return
        self._mcp_edit_popup._toggle_mode()

    def _try_toggle_to_json(self):
        if self._mcp_edit_popup and self._mcp_edit_popup._json_mode:
            return
        self._mcp_edit_popup._toggle_mode()

    def _on_mcp_edit_saved(self, server_data: dict):
        """MCP 编辑保存回调（全局 PluginManager 落盘 + 刷新全局列表）"""
        self._close_edit_card("mcp_edit")
        if self._ability_owner() is None:
            return
        mcp_card = getattr(self._ability_owner(), "mcpListCard", None)
        if mcp_card is None:
            # MCP 页懒态守卫（#35）：编辑卡只能从 MCP 页打开，懒态下本回调
            # 无从触发；防御时序（进页前收到残留回调）不炸
            return
        from ...dependencies import mcp_sources

        pm = mcp_sources
        new_name = server_data.get("name", "")
        original_name = getattr(self._mcp_edit_popup, "_original_name", None)
        lookup_name = original_name if original_name else new_name

        servers = mcp_card._get_servers()
        is_edit = any(s.get("name") == lookup_name for s in servers)
        if is_edit:
            pm.update_mcp_server(lookup_name, server_data)
        else:
            pm.add_mcp_server(new_name, server_data)

        mcp_card._refresh()
        QTimer.singleShot(500, mcp_card.refresh_connections)

    def _on_mcp_edit_closed(self):
        """MCP 编辑关闭回调"""
        self._close_edit_card("mcp_edit")
        if self._ability_owner() is None:
            return
        mcp_card = getattr(self._ability_owner(), "mcpListCard", None)
        if mcp_card is None:
            # MCP 页懒态守卫（#35）：同 _on_mcp_edit_saved
            return
        mcp_card.refresh_connections()

    def _on_mcp_edit_card_closed(self):
        """MCP 编辑卡片（SystemCardFrame）关闭回调 → 回到设置面板"""
        self._close_edit_card("mcp_edit")

    # ───────────────────────────────────────────────────────────
    # 内嵌差异对比卡片（替代弹窗 DiffViewerWindow，覆盖对话区域）
    # ───────────────────────────────────────────────────────────

    def ensure_diff_viewer(self):
        """懒构建内嵌差异对比卡片（重型，隐藏构件），仅构建一次"""
        if self._diff_viewer_card is not None:
            return
        from .settings.diff_viewer_card import DiffViewerCard

        self._diff_viewer_card = DiffViewerCard(self._tab_manager)
        self._diff_viewer_card.setVisible(False)
        self._diff_viewer_card.closed.connect(lambda: self._card_manager.hide_card("diff_viewer", GLOBAL_WINDOW_ID))

        mgr = self._card_manager
        mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "diff_viewer", self._diff_viewer_card, system_card=True)
        self._global_card_container.add_card("diff_viewer", self._diff_viewer_card)

    def show_diff_viewer(self, html: str, title: str = "文件差异对比"):
        """内嵌显示差异对比面板

        Args:
            html: DiffHtmlGenerator 生成的完整 HTML 报告
            title: 卡片标题
        """
        self.ensure_diff_viewer()
        card = self._diff_viewer_card
        card.load_html(html, title)
        # 隐藏其他全局系统卡片（如设置），避免覆盖层堆叠
        self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._card_manager.show_card("diff_viewer", GLOBAL_WINDOW_ID)

    def ensure_chart_viewer(self):
        """懒构建内嵌图表查看卡片，仅构建一次"""
        if self._chart_viewer_card is not None:
            return
        from .settings.chart_viewer_card import ChartViewerCard

        self._chart_viewer_card = ChartViewerCard(self._tab_manager)
        self._chart_viewer_card.setVisible(False)
        self._chart_viewer_card.closed.connect(lambda: self._card_manager.hide_card("chart_viewer", GLOBAL_WINDOW_ID))

        mgr = self._card_manager
        mgr.register_card(
            GLOBAL_WINDOW_ID, ContainerType.TOP, "chart_viewer", self._chart_viewer_card, system_card=True
        )
        self._global_card_container.add_card("chart_viewer", self._chart_viewer_card)

    def show_chart_viewer(self, chart_type: str, payload_b64: str):
        """内嵌显示图表查看面板（覆盖右侧对话区域）

        Args:
            chart_type: "echarts" | "mermaid"
            payload_b64: 图表数据 b64（option JSON / svg outerHTML）
        """
        self.ensure_chart_viewer()
        self._chart_viewer_card.load_chart(chart_type, payload_b64)
        # 隐藏其他全局系统卡片，避免覆盖层堆叠（同 show_diff_viewer）
        self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._card_manager.hide_card("diff_viewer", GLOBAL_WINDOW_ID)
        self._card_manager.show_card("chart_viewer", GLOBAL_WINDOW_ID)

    def hide_diff_viewer(self):
        """隐藏内嵌差异对比面板"""
        if self._diff_viewer_card is None:
            return
        self._card_manager.hide_card("diff_viewer", GLOBAL_WINDOW_ID)

    def toggle_diff_viewer(self):
        """切换内嵌差异对比面板显隐"""
        self.ensure_diff_viewer()
        if self._card_manager.is_card_visible("diff_viewer", GLOBAL_WINDOW_ID):
            self.hide_diff_viewer()
        else:
            # 无内容时重新构建（如当前 HTML 已失效）
            self._card_manager.show_card("diff_viewer", GLOBAL_WINDOW_ID)

    def invalidate_diff_viewer(self):
        """销毁内嵌差异卡片，下次打开时重建（配置/会话切换后调用）"""
        card = self._diff_viewer_card
        if card is None:
            return
        if card.isVisible():
            self._card_manager.hide_card("diff_viewer", GLOBAL_WINDOW_ID)
        self._card_manager.unregister_card("diff_viewer", GLOBAL_WINDOW_ID)
        self._global_card_container.remove_card("diff_viewer")
        try:
            card.setParent(None)
            card.deleteLater()
        except RuntimeError:
            pass
        self._diff_viewer_card = None

    # ───────────────────────────────────────────────────────────
    # 列表变更广播（Hook/MCP/Gateway 开关 → 刷新全局列表 + 各窗口后端）
    # ───────────────────────────────────────────────────────────

    def _on_hook_toggled(self):
        """Hook 开关/增删 → 刷新全局列表 + 各窗口后端重载"""
        if self._ability_owner() is None:
            return
        hook_card = getattr(self._ability_owner(), "hookListCard", None)
        if hook_card is None:
            # [懒态守卫 #39b] hooks 页未进入 → 无列表可刷新，安全早退
            return
        hm = hook_card._hook_manager
        hooks_file = str(hook_card._hooks_config_file)
        if hm:
            hm.reload_global_hooks(hooks_file)
            hook_card._refresh(reload=True)
        for win in self._all_windows():
            try:
                if win.backend and win.backend.hook_manager:
                    win.backend.hook_manager.reload_global_hooks(hooks_file)
            except Exception:
                pass

    def _on_hook_toggled_light(self, hook_id: str, enabled: bool):
        """Hook 单项开关同步 → 仅更新全局列表 Switch 状态"""
        if self._ability_owner() is None:
            return
        hook_card = getattr(self._ability_owner(), "hookListCard", None)
        if hook_card is None:
            # [懒态守卫 #39b] hooks 页未进入 → 无 Switch 可同步，安全早退
            return
        hook_card.update_toggle_state(hook_id, enabled)

    def _on_mcp_servers_toggled(self):
        """MCP 服务器开关变更 → 刷新全局列表

        已不再做全量 _refresh()：settings popup 是全局唯一共享卡片，且各操作点
        （MCPListSettingCard 的开关/增删改）已自行完成 UI 更新。全量重建只由
        .mcp.json 热重载广播触发（main_widget HotReload mcp 分支）。
        """
        return

    # ───────────────────────────────────────────────────────────
    def hide_all_global_cards(self):
        """隐藏所有全局卡片（供 per-window 系统卡片互斥时调用）"""
        for cid in ("settings", "provider_edit", "hook_edit", "mcp_edit", "diff_viewer", "sub_agent_session"):
            self._card_manager.hide_card(cid, GLOBAL_WINDOW_ID)

    def invalidate_settings_popup(self):
        """销毁设置弹窗，下次打开时重建（配置从 云端恢复后调用）

        所有子卡片（provider/MCP/gateway/font 等）会在重建时从 Settings
        读取最新值，无需逐卡片手动刷新。
        """
        popup = self._settings_popup
        if popup is None:
            return
        if popup.isVisible():
            self._card_manager.hide_card("settings", GLOBAL_WINDOW_ID)
        self._card_manager.unregister_card("settings", GLOBAL_WINDOW_ID)
        self._global_card_container.remove_card("settings")
        try:
            popup.setParent(None)
            popup.deleteLater()
        except RuntimeError:
            pass
        self._settings_popup = None
