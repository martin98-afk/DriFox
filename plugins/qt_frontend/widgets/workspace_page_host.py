# -*- coding: utf-8 -*-
"""WorkspacePageHost — 工作区页面宿主：懒创建 / 激活 / 插件卸载清理

接入方式：TabManagerWindow._setup_ui 尾部 attach_to(self)；
刷新触发点：tab_manager_window._update_shared_launcher（plugin 热重载后），
内部对比已加载 vs 注册集，销毁被卸载的页面 + 重建 sidebar 入口 + 重注册命令。
"""

from typing import Any, Dict, List, Optional, Tuple

from loguru import logger


_TEAM_SCOPE_UNKNOWN = object()


class WorkspacePageHost:
    def __init__(self):
        self._tab_window: Optional[Any] = None
        self._team_scope_key = None
        self._reset_team_scope()
        self._team_views: dict[str, tuple[str, str, dict]] = {}
        self._parked: dict[tuple[str, str, str], tuple] = {}
        self._loaded: Dict[str, Tuple[Any, Any, dict]] = {}  # page_id -> (info, widget, context)
        self._sidebar_item_ids: List[str] = []
        self._derived_tab_ids: List[Tuple[str, str]] = []  # (plugin_name, tab_id) primary_entry 派生
        self._command_names: dict[str, None] = {}  # 已注册的 FUNCTION 命令名（用于卸载清理）

    # ── 接入 ──

    def attach_to(self, tab_window: Any) -> None:
        self._tab_window = tab_window
        self.refresh_pages()

    # ── 刷新与生命周期 ──

    def refresh_pages(self) -> None:
        """按注册集重建侧边栏入口 + 销毁被卸载页面 + 重注册命令

        幂等：可重复调用；重复注册 sidebar item / command 会自动覆盖或跳过。
        """
        if self._tab_window is None:
            return
        from ..ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        # 1. 清旧 sidebar 入口（同时清 _sidebar_items 与 _regions["sidebar"]["entries"]）
        for item_id in self._sidebar_item_ids:
            self._remove_sidebar_item(reg, item_id)
        self._sidebar_item_ids = []
        # 1b. 清旧派生标题栏 tab（primary_entry 声明，按 tab_id 精确注销，
        #     避免整插件注销误删同插件浮动卡派生的 tab）
        for plugin_name, tab_id in self._derived_tab_ids:
            try:
                reg.unregister_titlebar_tab(plugin_name, tab_id)
            except Exception as e:
                logger.warning(f"[WorkspacePageHost] derived tab unregister failed ({tab_id}): {e}")
        self._derived_tab_ids = []
        # 2. 对比销毁：已加载但 registry 中已不存在 / 已被热重载替换（info 对象
        #    身份不同）的页。插件热重载 = 卸载旧注册 + 重新注册同一 page_id，
        #    仅按 page_id 集合对比发现不了 → 旧 widget 实例永不重建（热重载失效）。
        current_pages = {i.page_id: i for i in reg.get_workspace_pages()}
        self._team_views = {wid: view for wid, view in self._team_views.items() if view[0] in current_pages}
        for page_id in list(self._loaded.keys()):
            info = current_pages.get(page_id)
            if info is None or info is not self._loaded[page_id][0]:
                self._destroy_page(page_id)
        for key, (info, _, _) in list(self._parked.items()):
            if current_pages.get(key[0]) is not info:
                self._discard_widget(self._parked.pop(key)[1])
        # 3. 注销旧命令（避免被卸载页面残留命令可调用）
        self._unregister_page_commands()
        # 4. 注册新 sidebar 入口（hide_sidebar=True 不进入口）
        for info in current_pages.values():
            if info.metadata.get("hide_sidebar"):
                continue
            item_id = f"wp:{info.page_id}"
            try:
                reg.register_sidebar_item(
                    info.plugin_name,
                    item_id,
                    info.title,
                    icon_path=info.icon_path,
                    group="custom",
                    on_click=lambda ctx, pid=info.page_id: self.show_page(pid),
                )
                self._sidebar_item_ids.append(item_id)
            except Exception as e:
                logger.warning(f"[WorkspacePageHost] sidebar register failed ({item_id}): {e}")
        # 5. 注册命令
        self._register_page_commands(reg, current_pages)
        # 6. 注册 primary_entry 派生标题栏 tab（kind=titlebar；sidebar 语义已由步骤 4 自动覆盖，
        #    声明 sidebar 反而会与自动侧栏项重复，故不支持）
        for info in current_pages.values():
            entry = (info.metadata or {}).get("primary_entry")
            if not entry:
                continue
            if isinstance(entry, str):
                entry = {"kind": entry}
            kind = entry.get("kind")
            if kind != "titlebar":
                logger.warning(
                    f"[WorkspacePageHost] primary_entry.kind 仅支持 titlebar（page={info.page_id}，忽略 {kind!r}）"
                )
                continue
            tab_id = f"wp-tab:{info.page_id}"
            try:
                reg.register_titlebar_tab(
                    plugin_name=info.plugin_name,
                    tab_id=tab_id,
                    label=entry.get("label") or info.title,
                    icon_path=entry.get("icon_path", ""),
                    priority=int(entry.get("priority", 0)),
                    metadata={"team_only": bool(info.metadata.get("team_only"))},
                    on_click=lambda pid=info.page_id: self.show_page(pid),
                )
                self._derived_tab_ids.append((info.plugin_name, tab_id))
            except Exception as e:
                logger.warning(f"[WorkspacePageHost] titlebar tab register failed ({tab_id}): {e}")

    def _scope_id(self, window=None) -> str:
        """团队页绑定键（会话化）：当前会话 id，无会话上下文时回退窗口 id。"""
        win = window if window is not None else (self._tab_window.get_current_window() if self._tab_window else None)
        return str(getattr(win, "_current_session_id", "") or getattr(win, "_window_id", "") or "")

    def _reset_team_scope(self):
        self._team_scope_value = _TEAM_SCOPE_UNKNOWN
        self._team_scope_request = None
        self._restore_team_when_ready = False

    def invalidate_team_scope(self, sid):
        if self._team_scope_key is not None and self._team_scope_key[1] == sid:
            self._reset_team_scope()

    def _read_team_scope(self):
        tab = self._tab_window
        win = tab.get_current_window() if tab else None
        sid = self._scope_id(win)
        key = (win, sid)
        if self._team_scope_key != key:
            self._team_scope_key = key
            self._reset_team_scope()
        if win is None or not sid:
            return None
        projected = win.__dict__.get("_activation_team_scope")
        if projected is not None and projected[0] == sid:
            self._team_scope_value = projected[1]
            self._team_scope_request = None
        elif self._team_scope_value is _TEAM_SCOPE_UNKNOWN and self._team_scope_request is None:
            query = getattr(getattr(win, "backend", None), "query_workspace_team_scope", None)
            if callable(query):
                request = self._team_scope_request = object()

                def settled(scope, error):
                    if self._team_scope_request is not request:
                        return
                    self._team_scope_request = None
                    if (error is not None or self._tab_window is not tab or win.__dict__.get("_is_destroyed")
                            or tab.get_current_window() is not win or self._scope_id(win) != sid):
                        return
                    self._team_scope_value = scope
                    restore, self._restore_team_when_ready = self._restore_team_when_ready, False
                    tab._sync_plugin_titlebar_tabs()
                    if restore:
                        self.restore_team_view(sid)

                query(sid, settled)
        return self._team_scope_value

    def team_scope(self) -> Optional[str]:
        """未知先不显示入口；None 是普通会话，空串是旧版无 run 团队。"""
        scope = self._read_team_scope()
        return None if scope is _TEAM_SCOPE_UNKNOWN else scope

    def remember_team_view(self):
        """切换会话前保存可见页面的轻量状态，控件与邮箱数据不进入记忆。"""
        if not self._team_views or self._tab_window is None:
            return
        current = self._tab_window._content_area.currentWidget()
        for pid, (info, widget, context) in self._loaded.items():
            wid = context.get("window_id")
            if wid in self._team_views and info.metadata.get("team_only") and current is widget:
                capture = getattr(widget, "view_state", None)
                self._team_views[wid] = (pid, context["team_run_id"], capture() if capture else {})

    def forget_team_view(self, window_id):
        self._team_views.pop(window_id, None)

    def release_team_window(self, window_id):
        """窗口关闭时连同隐藏的工作区页面一起释放，普通切页仍复用。"""
        self.forget_team_view(window_id)
        for key in list(self._parked):
            if key[1] == window_id:
                self._discard_widget(self._parked.pop(key)[1])
        for pid, (info, widget, context) in list(self._loaded.items()):
            if info.metadata.get("team_only") and context.get("window_id") == window_id:
                if self._tab_window is not None and self._tab_window._content_area.currentWidget() is widget:
                    self._tab_window._show_conversation_view()
                self._destroy_page(pid)

    def sync_return_action(self):
        """页面只拿到当前抽屉提供的返回动作，热卸载后清除旧引用。"""
        controller = getattr(self._tab_window, "_active_drawer", None)
        resolve = getattr(controller, "return_action", None)
        for info, widget, context in self._loaded.values():
            update = getattr(widget, "set_return_action", None)
            if info.metadata.get("team_only") and callable(update):
                update(resolve(context["team_run_id"]) if callable(resolve) else None)

    def restore_team_view(self, window_id):
        saved = self._team_views.get(window_id)
        if saved is None or window_id != self._scope_id():
            return
        pid, run_id, _ = saved
        scope = self._read_team_scope()
        if scope is _TEAM_SCOPE_UNKNOWN:
            self._restore_team_when_ready = True
            return
        self._restore_team_when_ready = False
        if run_id != scope:
            self.forget_team_view(window_id)
            return
        self.show_page(pid)

    def sync_team_pages(self, run_id: Optional[str]) -> None:
        """离开当前团队立即清理其页面，避免切到其他会话时复用上一团队的数据。"""
        if self._tab_window is None:
            return
        wid = self._scope_id() or None
        for pid, (info, widget, context) in list(self._loaded.items()):
            if info.metadata.get("team_only") and (context.get("team_run_id") != run_id or context.get("window_id") != wid):
                if self._tab_window._content_area.currentWidget() is widget:
                    active = self._tab_window.get_current_window()
                    if active:
                        self._tab_window._content_area.setCurrentWidget(active)
                if context.get("window_id") == wid:
                    self._destroy_page(pid)
                else:
                    reset_action = getattr(widget, "set_return_action", None)
                    if callable(reset_action):
                        reset_action(None)
                    key = (pid, context["window_id"], context["team_run_id"])
                    self._parked[key] = self._loaded.pop(pid)
                    if len(self._parked) > 2:
                        self._discard_widget(self._parked.pop(next(iter(self._parked)))[1])
        # 未知不是离队；异步回执到达前保留当前会话此前停放的页面。
        if run_id is None and self._team_scope_key and self._team_scope_key[1] == wid and self._team_scope_value is _TEAM_SCOPE_UNKNOWN:
            return
        for key in list(self._parked):
            if key[1] == wid and key[2] != run_id:
                self._discard_widget(self._parked.pop(key)[1])

    def show_page(self, page_id: str) -> None:
        """激活页面（首访懒创建）"""
        if self._tab_window is None:
            return
        from ..ui_plugin_registry import UIPluginRegistry

        info = UIPluginRegistry.get_instance().get_workspace_page(page_id)
        if info is None:
            logger.warning(f"[WorkspacePageHost] unknown page {page_id}")
            return
        team_view = None
        if info.metadata.get("team_only"):
            run_id = self.team_scope()
            self.sync_team_pages(run_id)
            if run_id is None:
                return
            wid = self._scope_id()
            saved = self._team_views.get(wid)
            state = saved[2] if saved and saved[:2] == (page_id, run_id) else {}
            self._tab_window._show_conversation_view()
            self._team_views[wid] = (page_id, run_id, state)
            team_view = (wid, run_id, state)
            parked = self._parked.pop((page_id, wid, run_id), None)
            if parked:
                self._loaded[page_id] = parked
        elif self._team_views:
            active = self._tab_window.get_current_window()
            self.forget_team_view(self._scope_id(active))
        if page_id not in self._loaded:
            context = self._tab_window._build_ui_context()
            if team_view is not None:
                from ..dependencies import teams

                wid, run_id, state = team_view
                label = teams().get_team_label_by_run(run_id) if run_id else ""
                if not label or label == run_id:
                    label = getattr(self._tab_window.get_current_window(), "_team_name", "")
                context.update(
                    team_run_id=run_id, team_label=label if label != run_id else "", window_id=wid, view_state=state,
                    return_to_chat=self._tab_window._show_conversation_view,
                )
            widget = info.widget_class(parent=self._tab_window._content_area, context=context)
            self._tab_window._content_area.addWidget(widget)
            self._loaded[page_id] = (info, widget, context)
            UIPluginRegistry.get_instance().bind_plugin_handle(widget, "workspace", page_id, title=info.title)
        else:
            widget = self._loaded[page_id][1]
            if UIPluginRegistry.get_instance().take_docked_widget(widget):
                self._tab_window._content_area.addWidget(widget)
        if team_view is not None:
            self.sync_return_action()
        self._tab_window._content_area.setCurrentWidget(self._loaded[page_id][1])
        if team_view is not None:
            self._tab_window.titleBar.set_active_tab(f"wp-tab:{page_id}")
        # 切页补刷外观：工作区页不在 WorkbenchPanel 的派发范围内（独立宿主），
        # 主题切换期间它不可见 → 只置脏，这里补到当前纪元。
        try:
            from ..utils.theme_style import ensure_theme_fresh

            ensure_theme_fresh(self._loaded[page_id][1])
        except RuntimeError:
            pass

    def destroy_page(self, page_id: str) -> bool:
        """销毁已加载的页面实例（下次打开重建）；未加载时返回 False。"""
        self._team_views = {k: v for k, v in self._team_views.items() if v[0] != page_id}
        destroyed = False
        for key in [k for k in self._parked if k[0] == page_id]:
            self._discard_widget(self._parked.pop(key)[1])
            destroyed = True
        pair = self._loaded.get(page_id)
        if pair is not None:
            widget = pair[1]
            if self._tab_window is not None:
                try:
                    if self._tab_window._content_area.currentWidget() is widget:
                        self._tab_window._show_conversation_view()
                except Exception:
                    pass
            self._destroy_page(page_id)
            destroyed = True
        return destroyed

    def refresh_theme(self) -> None:
        """保留页面创建时的会话上下文，仅更新外观字段和已加载的控件。"""
        if not (self._loaded or self._parked) or self._tab_window is None:
            return
        from ..utils.theme_style import refresh_page_theme

        current = self._tab_window._build_ui_context()
        keys = ("theme_id", "theme_name", "is_dark", "font_family", "font_size", "colors")
        appearance = {key: current[key] for key in keys if key in current}
        for _info, widget, context in [*self._loaded.values(), *self._parked.values()]:
            context.update(appearance)
            refresh_page_theme(widget)

    def teardown_plugin(self, plugin_name: str) -> None:
        """插件卸载：销毁其页面 + 移除 content_area 占位 + 清入口"""
        if self._tab_window is None:
            return
        for page_id, (info, _w, _ctx) in list(self._loaded.items()):
            if info.plugin_name != plugin_name:
                continue
            self._destroy_page(page_id)
        for key, (info, _, _) in list(self._parked.items()):
            if info.plugin_name == plugin_name:
                self._discard_widget(self._parked.pop(key)[1])
        self.refresh_pages()

    # ── 查询（测试/诊断）──

    def get_loaded_page_ids(self) -> List[str]:
        return list(self._loaded.keys())

    def get_known_page_ids(self) -> List[str]:
        if self._tab_window is None:
            return []
        from ..ui_plugin_registry import UIPluginRegistry

        return [i.page_id for i in UIPluginRegistry.get_instance().get_workspace_pages()]

    # ── 内部 ──

    def _remove_sidebar_item(self, reg: Any, item_id: str) -> None:
        try:
            reg._sidebar_items.pop(item_id, None)
        except Exception:
            pass
        try:
            region = reg._regions.get("sidebar")
            if region is not None:
                region["entries"].pop(item_id, None)
        except Exception:
            pass

    def _destroy_page(self, page_id: str) -> None:
        pair = self._loaded.pop(page_id, None)
        if pair is None:
            return
        self._discard_widget(pair[1])

    def _discard_widget(self, widget):
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().take_docked_widget(widget)
            if self._tab_window is not None:
                self._tab_window._content_area.removeWidget(widget)
            widget.deleteLater()
        except Exception:
            pass

    def _register_page_commands(self, reg: Any, current_pages: dict) -> None:
        """把工作区页命令登记进 UIPluginRegistry 命令账本

        ★ 不再直接写 CommandManager：``builtin_commands.register_all_commands()``
        会清空 CommandManager 全部命令，仅重放 registry 账本。若此处直写
        CommandManager，工作区页命令（约 0ms 注册）会被 100ms 的内置命令注册
        清空后永久消失（症状：插件页命令在命令面板中查不到）。
        登记进账本后由 ``re_register_all_commands()`` 统一重放恢复。
        """
        for info in current_pages.values():
            cmd_name = (
                info.page_id
                if ":" in info.page_id or info.plugin_name in ("system",)
                else f"{info.plugin_name}:{info.page_id}"
            )
            try:
                reg.register_ui_command(
                    cmd_name,
                    f"打开页面 {info.title}",
                    lambda args, pid=info.page_id: self.show_page(pid),
                    owner=info.plugin_name,
                )
                self._command_names[cmd_name] = None
            except Exception as e:
                logger.warning(f"[WorkspacePageHost] command register failed ({cmd_name}): {e}")

    def _unregister_page_commands(self) -> None:
        from ..ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        for name in self._command_names:
            try:
                reg.unregister_ui_command(name)
            except Exception:
                pass
        self._command_names = {}
