"""能力管理：单个 Servo 文档，复用设置桥和原生编辑器。"""

import json
from collections import defaultdict
from pathlib import Path

from drifox_zero.sdk import CapabilityActions, SettingsWebPage, get_app_data_dir, plugin_display_name, use
from drifox_zero.sdk import HookListBridge as _HookListBridge
from drifox_zero.sdk import McpListBridge as _McpListBridge
from drifox_zero.sdk import settings_document as _document
from loguru import logger
from PyQt5.QtCore import QTimer, pyqtSignal
from PyQt5.QtWidgets import QSizePolicy

from .catalog import ToolCatalog
from .importers import (
    import_mcp_candidates,
    import_skill_candidates,
    scan_mcp_sources,
    scan_skill_sources,
)

(
    base_settings,
    capability_management,
    component_items,
    global_card_controller,
    hook_events,
    host_service,
    mcp_sources,
    plugin_catalog,
    schemas,
    tool_loading,
    tools_registry,
    ui_registry,
) = use(
    "service.foundation:settings",
    "service.tool_service:capability_management",
    "service.extension_host:component_items",
    "service.qt_frontend:global_card_controller",
    "service.hook_service:hook_events",
    "service.extension_host:host_service",
    "service.extension_host:mcp_sources",
    "service.extension_host:ui_catalog",
    "service.tool_service:schemas",
    "service.tool_service:tool_loading",
    "service.tool_service:catalog",
    "service.qt_frontend:registry",
)

ROOT = Path(__file__).parent
TABS = ("tools", "skills", "mcp", "hooks", "lsp", "agents")


class CapabilityPage(SettingsWebPage, CapabilityActions):
    closed = pyqtSignal()
    showAddHookCard = pyqtSignal()
    showEditHookCard = pyqtSignal(str, dict)
    hooksChanged = pyqtSignal()
    hookToggled = pyqtSignal(str, bool)
    showAddCard = pyqtSignal()
    showEditCard = pyqtSignal(str, dict)

    def __init__(self, parent=None):
        self.cfg = base_settings()
        self._management_dialog = None
        self._current_tab = "overview"
        self._skills_cache = self._skills_save_timer_obj = None
        self._suppress_plugin_changed = False
        self.catalog = ToolCatalog(Path(get_app_data_dir()) / "cache" / "capability-manager")
        self.mcpListCard = self.hookListCard = None
        # 导入：扫描结果缓存（token → 完整候选）+ 最近一次导入结果
        self._import_cache = {}
        self._import_seq = 0
        self._last_import_result = None
        super().__init__(
            {},
            parent=parent,
            values_provider=lambda: {},
            writers={"*": self.write_value},
            actions={"*": self.dispatch},
            detail_providers={
                "page": self.payload,
                "skills": self._skill_detail,
                "import": self._import_payload,
                "hook_form": self._hook_form,
            },
            file_providers={"skills": self._skill_file},
        )
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        for tab in TABS:
            setattr(self, tab + "WebSection", self)
        self._reload = QTimer(self)
        self._reload.setSingleShot(True)
        self._reload.setInterval(250)
        self._reload.timeout.connect(self.refresh)
        self.cfg.ai_capability_state.valueChanged.connect(self.changed)
        self.cfg.ai_capability_management.valueChanged.connect(self.changed)

        host_service().plugin_changed.connect(self.changed)
        for signal, name in (
            (self.showAddCard, "_show_mcp_add_card"),
            (self.showEditCard, "_show_mcp_edit_card"),
            (self.showAddHookCard, "_show_hook_add_card"),
            (self.showEditHookCard, "_show_hook_edit_card"),
            (self.hooksChanged, "_on_hook_toggled"),
            (self.hookToggled, "_on_hook_toggled_light"),
        ):
            signal.connect(lambda *args, action=name: self.controller_action(action, *args))

    def controller_action(self, action, *args):
        controller = global_card_controller.get_global_card_controller()
        if controller:
            controller.bind_ability_owner(self)
            getattr(controller, action)(*args)

    def reveal(self):
        ui_registry().reveal_floating_card("capability-manager")

    def document(self):
        modules = {"sections": [{"rows": [{"type": t} for t in ("plugins", "mcp", "hooks")]}]}
        return _document(
            modules,
            extra_style=(ROOT / "view.css").read_text(encoding="utf8"),
            extra_script=(ROOT / "view.js").read_text(encoding="utf8"),
        )

    def snapshot(self):
        return {"sections": [{"rows": [{"type": "capabilities", "tab": self._current_tab}]}], "values": {}}

    def _create_view(self):
        super()._create_view()
        # 切回保留期内的能力页时，用已有画面等候 Servo 恢复后的首帧。
        self._view._preserve_hidden_frame = True
        self._wheel_forwarder.enabled = False
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)

    def _apply_height(self):
        # 整张卡由 Web 内滚，不随文档长度改变宿主高度。
        pass

    def showEvent(self, event):
        super().showEvent(event)
        if self.mcpListCard:
            self.mcpListCard._sync_status_timer()
        if not self._loading:
            self.refresh_style()
            self.refresh()

    def _on_initial_frame(self) -> None:
        super()._on_initial_frame()
        # Servo 先发空文档帧。利用加载间隙读技能，避免首个总览请求集中扫完六个分类。
        if self._loading and self.isVisible() and self._current_tab in ("overview", "skills"):
            self._ensure_skills()

    def hideEvent(self, event):
        if self._management_dialog is not None:
            self._management_dialog.reject()
        self._reload.stop()
        self._skills_cache = None
        if self.mcpListCard:
            self.mcpListCard._status_timer.stop()
        super().hideEvent(event)

    def changed(self, *_):
        if not self._suppress_plugin_changed:
            self._skills_cache = None
            if self.isVisible():
                self._reload.start()

    def refresh(self):
        self._skills_cache = None
        if self.isVisible():
            self.call_js("refreshCapabilities")

    def set_schema(self, schema):
        # 旧桥在编辑或重连后回推单页；只刷新数据，不重载整个文档。
        self._reload.start()

    def set_children(self, key, children):
        self._reload.start()

    def _confirm_management(self):
        from drifox_zero.sdk import ConfirmDialog

        if self._management_dialog is not None:
            return
        dialog = ConfirmDialog(
            fit_parent=True,
            title="允许 AI 接管这些设置吗？",
            content=(
                "开启后，新会话可使用 AI 接管；旧会话可手动刷新能力。AI 可以直接保存允许范围内的更改。\n\n"
                "•  管理常用技能及常驻/按需工具，不改变工具启用权限。\n"
                "•  创建提示钩子，自动触发时可能产生额外模型费用。\n"
                "•  修改开放的软件和插件设置，批量切换插件模型、新增子代理等级。\n\n"
                "查看当前界面和公开设置无需接管。接管工具不提供密钥读写。\n"
                "脚本和 HTTP 钩子须由你确认保存。MCP 和工具审批仍按原权限执行。\n\n"
                "你可以随时在这里关闭接管。已保存的更改会保留。"
            ),
            confirm_text="允许并开启",
            cancel_text="取消",
            parent=self,
        )
        self._management_dialog = dialog
        dialog.confirmed.connect(self._enable_management)
        dialog.finished.connect(self._management_closed)
        dialog.finished.connect(dialog.deleteLater)
        # QDialog.open() 会请求窗口模态，macOS 可能将其作为原生 Sheet 展示。
        # 保持 MaskDialogBase 的普通子控件属性，只在当前浮卡内显示。
        dialog.show()
        dialog.setFocus()

    def _enable_management(self):
        if not self.cfg.ai_capability_management.value:
            capability_management.set_management_enabled(self.cfg, True)
        self._reload.start()

    def _management_closed(self):
        self._management_dialog = None
        self._reload.start()

    def write_value(self, key, raw):
        if key == "ai_capability_management":
            if raw == "true" and not self.cfg.ai_capability_management.value:
                self._confirm_management()
            elif raw == "false" and self.cfg.ai_capability_management.value:
                capability_management.set_management_enabled(self.cfg, False)
                self._reload.start()
        elif key == "tool_loading":
            if raw in ("true", "false"):
                self.cfg.set(self.cfg.tool_loading, "auto" if raw == "true" else "full", save=True)
                self._reload.start()
        elif key.startswith("pin_tool:"):


            name = key.split(":", 1)[1]
            pins = tool_loading.pinned_names(self.cfg)
            if raw == "true" and tools_registry().has(name):
                pins.add(name)
            elif raw == "false":
                pins.discard(name)
            else:
                return
            self.cfg.set(self.cfg.pinned_tools, sorted(pins), save=True)
            capability_management.manual_override(self.cfg, "tool", name)
            self._reload.start()
        elif key.startswith(("comp:", "item:")):
            parts = key.split(":", 3)
            if len(parts) != (4 if parts[0] == "item" else 3) or parts[2] not in ("tools", "agents"):
                return
            pm = plugin_catalog
            if not pm.is_enabled(parts[1]) or (parts[0] == "item" and not pm.is_component_enabled(*parts[1:3])):
                self._reload.start()
                return
            self._write_component_value(parts[2], (parts[2],), key, raw)
            if parts[0] == "item" and parts[2] == "tools":
                capability_management.manual_override(self.cfg, "tool", parts[3])
            self._reload.start()
        elif key.startswith("skill:"):
            self._write_skill_value(key, raw)
            capability_management.manual_override(self.cfg, "skill", key.split(":", 1)[1])
        elif key.startswith("hook:"):
            self._write_hook_value(key, raw)
            capability_management.manual_override(self.cfg, "hook", key.split(":", 1)[1])
        elif key.startswith("mcp_"):
            self._write_mcp_value(key, raw)
        elif key == "lsp_auto_diag":
            self._write_lsp_auto_diag(raw)

    def dispatch(self, action):
        if action == "capability:close":
            self.closed.emit()
        elif action == "capability:refresh-session":
            if self.cfg.ai_capability_management.value is True:
                self.controller_action("refresh_management_session")
        elif action == "hook:add":
            self.open_hook_editor("", {})
        elif action.startswith("hook:edit:"):
            self.open_hook_editor(action.split(":", 2)[2], {})
        elif action.startswith("import:apply:"):
            self._import_apply(action)
        elif action.startswith("mcp:"):
            self._mcp_action_dispatch(action)
        elif action.startswith("hook:"):
            self._hook_action_dispatch(action)
        elif action.startswith("skill:"):
            self._skill_action(action)
        elif action.startswith("lsp_"):
            self._lsp_action_dispatch(action)

    # ── 从其他 agent 导入 ─────────────────────────────────

    def _import_payload(self, name: str):
        """detail_providers['import']：扫描（mcp / skills）或取上次导入结果（last）。

        扫描结果只返回脱敏展示字段；完整候选留在 self._import_cache，
        由用户勾选后通过 ``import:apply:<token>:<mode>:<ids>`` 执行导入。
        """
        if name == "last":
            return self._last_import_result or {"error": "无导入结果"}
        if name not in ("mcp", "skills"):
            return {"error": "不支持的导入类型"}
        if name == "mcp":
            existing = set()
            try:
                if mcp_sources.is_initialized():
                    existing = {str(s["name"]) for s in (mcp_sources.get_mcp_servers() or []) if s.get("name")}
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[CapabilityPage] 读取现有 MCP 服务器失败: {e}")
            scanned = scan_mcp_sources(existing_names=existing)
        else:
            try:
                existing = {str(s.get("name", "")) for s in (self._ensure_skills(force=True) or []) if s.get("name")}
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[CapabilityPage] 读取现有技能失败: {e}")
                existing = set()
            scanned = scan_skill_sources(existing_names=existing)
        self._import_seq += 1
        token = f"{name}-{self._import_seq}"
        self._import_cache[token] = {"tab": name, "candidates": scanned.pop("_full")}
        # 只保留最近 8 轮扫描，防长期挂页堆积
        while len(self._import_cache) > 8:
            self._import_cache.pop(next(iter(self._import_cache)))
        return {"token": token, "sources": scanned["sources"], "candidates": scanned["candidates"]}

    def _import_apply(self, action: str):
        """import:apply:<token>:<mode>:<id1,id2> —— 写入用户勾选的候选并记录结果。"""
        parts = action.split(":")
        if len(parts) < 5:
            return
        token, mode, id_csv = parts[2], parts[3], ":".join(parts[4:])
        entry = self._import_cache.get(token)
        if entry is None:
            self._last_import_result = {
                "imported": 0,
                "skipped": 0,
                "failed": 1,
                "items": [{"name": "", "status": "failed", "error": "扫描已过期，请重新扫描"}],
            }
            return
        ids = [x for x in id_csv.split(",") if x]
        if not ids:
            self._last_import_result = {"imported": 0, "skipped": 0, "failed": 0, "items": []}
            return
        try:
            if entry["tab"] == "mcp":
                result = import_mcp_candidates(entry["candidates"], ids, mcp_sources)
            else:
                result = import_skill_candidates(
                    entry["candidates"], ids, mode=mode if mode in ("copy", "link") else "copy"
                )
                self._skills_cache = None
        except Exception as e:  # noqa: BLE001 - 导入失败不崩页面，把原因写回结果
            logger.warning(f"[CapabilityPage] 导入失败: {e}")
            result = {
                "imported": 0,
                "skipped": 0,
                "failed": len(ids),
                "items": [{"name": "", "status": "failed", "error": str(e)}],
            }
        self._last_import_result = result
        self._import_cache.pop(token, None)
        self.changed()

    # ── Hook 内嵌网页编辑器 ──

    def open_hook_editor(self, hook_id: str = "", hook_data: dict | None = None) -> None:
        """拉起能力管理并进入 Hooks 页的内嵌编辑表单（供全局控制器/菜单统一调用）"""
        self.payload("hooks")
        self._pending_edit_id = str(hook_id or "")
        self._pending_draft = None
        self.reveal()
        QTimer.singleShot(50, self._send_pending_hook_editor)

    def open_hook_draft(self, hook_id, draft):
        if getattr(self, "_pending_edit_id", None) is not None:
            raise ValueError("钩子编辑器正在打开，请稍后再提交草稿。")
        self.open_hook_editor(hook_id)
        self._pending_draft = draft

    def _send_pending_hook_editor(self):
        hook_id = getattr(self, "_pending_edit_id", None)
        if hook_id is None:
            return
        if self._view is None or self._loading:
            return
        self._pending_edit_id = None
        draft = getattr(self, "_pending_draft", None)
        self._pending_draft = None
        self.call_js("openCapabilityAndEditHooks", hook_id, draft)

    def open_mcp_server(self, name: str) -> None:
        self._pending_mcp_server = name
        self._send_pending_mcp_server()

    def start_mcp_recovery(self, name, recovery):
        if not self.mcpListCard:
            self._data("mcp")
        self.mcpListCard.start_recovery(name, recovery)

    def _send_pending_mcp_server(self):
        name = getattr(self, "_pending_mcp_server", None)
        if name and self._view is not None and not self._loading:
            self._pending_mcp_server = None
            self.call_js("openCapabilityMcp", name)

    def _on_load_finished(self, ok: bool) -> None:
        super()._on_load_finished(ok)
        if ok and getattr(self, "_pending_mcp_server", None):
            QTimer.singleShot(150, self._send_pending_mcp_server)
        if ok and getattr(self, "_pending_edit_id", None) is not None:
            QTimer.singleShot(150, self._send_pending_hook_editor)

    @staticmethod
    def _hook_matcher_tools() -> list[str]:
        """匹配条件多选候选：与 hook 上下文 tool_name 一致的 Claude 风格工具名（跳过 MCP 工具）"""
        try:
            from drifox_zero.sdk import ToolNameMapper

            names = set()
            for reg in tools_registry().list():
                name = getattr(reg, "name", "") or ""
                if not name or name.startswith("mcp__"):
                    continue
                names.add(ToolNameMapper.to_claude_style(name))
            return sorted(names)
        except Exception as e:  # noqa: BLE001 - 读不到工具注册表时前端回退默认列表
            logger.debug(f"[CapabilityPage] 读取匹配条件工具名失败: {e}")
            return []

    def _hook_form(self, req_json: str) -> dict:
        """同步 RPC：bridge.detail('hook_form', JSON)。mode: load / save"""
        from drifox_zero.sdk import (
            HOOK_EVENT_DISPLAY_NAMES,
            HOOK_EVENT_ORDER,
        )

        try:
            req = json.loads(req_json) if isinstance(req_json, str) else (req_json or {})
            if not isinstance(req, dict):
                raise ValueError
        except Exception:
            return {"error": "请求格式错误"}

        mode = req.get("mode", "load")
        if mode == "save":
            ok, err, new_id = self._apply_hook_form_save(req)
            if not ok:
                return {"ok": False, "error": err}
            if new_id.startswith("ai-"):
                capability_management.manual_override(self.cfg, "hook", new_id)
            controller = global_card_controller.get_global_card_controller()
            if controller is not None:
                controller.bind_ability_owner(self)
                controller._on_hook_toggled()
            return {"ok": True, "id": new_id}

        hook_id = str(req.get("id") or "")
        out = {
            "ok": True,
            "is_new": not bool(hook_id),
            "events": [{"value": e, "label": f"{HOOK_EVENT_DISPLAY_NAMES.get(e, e)}（{e}）"} for e in HOOK_EVENT_ORDER],
            "types": [
                {"value": "command", "label": "命令（command）"},
                {"value": "prompt", "label": "提示词（prompt）"},
                {"value": "python", "label": "Python 函数（python）"},
                {"value": "http", "label": "HTTP 请求（http）"},
            ],
            "tools": self._hook_matcher_tools(),
        }
        initial = {
            "event": "PreToolUse",
            "type": "command",
            "body": "",
            "matcher": "",
            "statusMessage": "",
            "commandWindows": "",
            "enabled": True,
            "add_output_to_context": False,
            "id": "",
        }
        if hook_id:
            self.payload("hooks")
            entry = (self._hook_data_by_id or {}).get(hook_id)
            if not entry:
                return {"error": "该 Hook 已不存在（可能已被删除或热重载移除）"}
            from drifox_zero.sdk import hook_effective_command

            initial = {
                "event": entry.get("_event") or entry.get("event") or "PreToolUse",
                "type": entry.get("type") or "command",
                "body": hook_effective_command(entry) or entry.get("detail") or "",
                "matcher": entry.get("matcher") or "",
                "statusMessage": entry.get("statusMessage") or "",
                "commandWindows": entry.get("commandWindows") or "",
                "enabled": bool(entry.get("enabled", True)),
                "add_output_to_context": bool(entry.get("add_output_to_context", True)),
                "id": hook_id,
            }
        out.update(initial)
        return out

    def _apply_hook_form_save(self, data: dict):
        from uuid import uuid4

        event = str(data.get("event") or "").strip()
        hook_type = str(data.get("type") or "command").strip()
        body = str(data.get("body") or "").strip()
        matcher = str(data.get("matcher") or "").strip()
        cmd_win = str(data.get("commandWindows") or "").strip()
        msg = str(data.get("statusMessage") or "").strip().rstrip(":：")[:60]
        enabled = bool(data.get("enabled", True))
        add_out = hook_type == "prompt" or bool(data.get("add_output_to_context", False))

        if not event:
            return False, "必须选择触发事件", ""
        if not body:
            return False, "执行内容不能为空", ""
        if event in ("SessionStart", "Stop") and matcher != "#team_member":
            if any(part.strip() == "#team_member" for part in matcher.split("|")):
                return False, "团队成员条件须单独使用，请移除其他匹配条件。", ""
        if hook_type not in ("command", "prompt", "python", "http"):
            return False, f"不支持的 Hook 类型: {hook_type}", ""

        values = {
            "event": event,
            "type": hook_type,
            "command": body,
            "matcher": matcher,
            "enabled": enabled,
            "add_output_to_context": add_out,
        }
        if msg:
            values["statusMessage"] = msg
        if cmd_win or hook_type == "command":
            values["commandWindows"] = cmd_win
        if hook_type == "python":
            values["function"] = body
        elif hook_type == "http":
            values["url"] = body
        elif hook_type == "prompt":
            values["prompt"] = body

        hook_id = str(data.get("id") or "").strip()
        bridge = self._ensure_hook_bridge()
        hm = self._hook_manager_of()
        target = Path(bridge._hooks_config_file)

        if hook_id:
            if hm is None:
                return False, "Hook 管理器未就绪", ""
            prev_enabled = enabled
            found = hm._find_hook_by_id(hook_id)
            if found is not None:
                prev_enabled = bool(getattr(found[3], "enabled", True))
            if not hm.edit_hook_by_id(hook_id, values):
                return False, "保存失败：未能写入 Hook 所属配置文件，请检查文件权限", ""
            if prev_enabled != enabled:
                hm.toggle_hook_by_id(hook_id, enabled)
        else:
            hook_id = uuid4().hex
            entry = {
                "id": hook_id,
                "type": hook_type,
                "command": body,
                "matcher": matcher,
                "enabled": enabled,
                "add_output_to_context": add_out,
            }
            if hook_type == "python":
                entry["function"] = body
            elif hook_type == "http":
                entry["url"] = body
            elif hook_type == "prompt":
                entry["prompt"] = body
            if cmd_win:
                entry["commandWindows"] = cmd_win
            if msg:
                entry["statusMessage"] = msg
            self._append_hook_to_json(target, event, matcher, entry)

        try:
            if hm is not None and target.exists():
                hm.reload_global_hooks(str(target))
        except Exception as e:
            logger.warning(f"[CapabilityPage] 保存后重载钩子失败: {e}")
        return True, "", hook_id

    @staticmethod
    def _append_hook_to_json(config_file: Path, event: str, matcher: str, hook_entry: dict) -> None:
        config_file.parent.mkdir(parents=True, exist_ok=True)
        cfg = {}
        if config_file.exists():
            try:
                parsed = json.loads(config_file.read_text(encoding="utf-8") or "{}")
                if isinstance(parsed, dict):
                    cfg = parsed
            except Exception:
                logger.warning("[CapabilityPage] 读取用户 Hooks 文件失败，写入前重建结构")
        raw_map = cfg.get("hooks") if isinstance(cfg.get("hooks"), dict) else None
        if raw_map is None:
            # 兼容顶层直接是事件的写法，统一升级为标准 {"hooks": {...}}
            raw_map = {k: v for k, v in cfg.items() if isinstance(v, list)}
        wrapped = {"hooks": raw_map}
        rules = raw_map.setdefault(event, [])
        for rule in rules:
            if (rule.get("matcher") or "") == matcher:
                rule.setdefault("hooks", []).append(hook_entry)
                break
        else:
            rules.append({"matcher": matcher or "", "hooks": [hook_entry]})
        config_file.write_text(json.dumps(wrapped, ensure_ascii=False, indent=2), encoding="utf-8")

    def _ensure_hook_bridge(self, manager=None):
        if not self.hookListCard:
            self.hookListCard = _HookListBridge(self, manager or hook_events.HookManager())
            self.hookListCard.showAddHookCard.connect(self.showAddHookCard)
            self.hookListCard.showEditHookCard.connect(self.showEditHookCard)
            self.hookListCard.hooksChanged.connect(self.hooksChanged)
            self.hookListCard.hookToggled.connect(self.hookToggled)
        return self.hookListCard

    def _components(self, tab, overview=False):
        pm = plugin_catalog
        live = defaultdict(list)
        if tab == "tools":

            from drifox_zero.sdk import can_defer, compact_tool_schemas, project_tools


            schemas.ensure_plugin_tools_loaded()
            entries = tools_registry().list()
            for reg in entries:
                live[reg.source].append(reg)
            # 用默认主对话口径预览，具体助手和角色可能进一步缩减可见范围。
            base = compact_tool_schemas([reg.schema for reg in entries if not reg.team_only])
            team_only = {reg.name for reg in entries if reg.team_only}
            projected = project_tools(base, self.cfg)
            names = {s["function"]["name"] for s in base}
            direct = {s["function"]["name"] for s in projected}
            pins = tool_loading.pinned_names(self.cfg)
            loading = {
                "mode": self.cfg.tool_loading.value,
                "ready": can_defer(names),
                "managed": bool(self.cfg.ai_capability_management.value),
                "managerAvailable": self._component_switches().is_item_enabled(
                    "capability-manager", "tools", "manage_capabilities"
                ),
            }
        groups = []
        for plugin in sorted(pm.list_plugins(), key=lambda p: (not p.is_system, p.name)):
            if not plugin.components.get(tab):
                continue
            name = plugin.name
            available = pm.is_enabled(name) and not getattr(plugin, "load_blocked", False)
            enabled = pm.is_component_enabled(name, tab)
            disabled = set(pm.disabled_items(name, tab))
            if tab == "tools":
                registered = live["plugin:" + name]
                items = self.catalog.items(plugin, registered, available and enabled, disabled)
                # 接管入口由总览控制。运行时和依赖插件即使声明 tools，也可能没有工具。
                items = [item for item in items if item["id"] != "manage_capabilities"]
                if not items:
                    continue
                for tool in items:
                    key = tool["id"]
                    if key in names:
                        tool["loading"] = "direct" if key in direct else "deferred"
                        tool["pinned"] = key in pins
                    elif key in team_only:
                        tool["loading"] = "team"
            else:
                items = []


                for item in component_items.list_component_items(name, tab, plugin_path=Path(plugin.path)):
                    path = Path(plugin.path) / "agents" / (item.id + ".md")
                    text = ""
                    if not overview and path.is_file() and not path.is_symlink():
                        try:
                            text = path.read_text(encoding="utf8")[:65536]
                        except OSError, UnicodeError:
                            pass
                    items.append({"id": item.id, "label": item.display_label, "detail": item.description, "help": text})
            for item in items:
                item.update(key=f"item:{name}:{tab}:{item['id']}", checked=item["id"] not in disabled)
            groups.append(
                {
                    "label": plugin_display_name(getattr(plugin, "manifest", {})) or name,
                    "id": name,
                    "detail": plugin.description,
                    "key": f"comp:{name}:{tab}",
                    "available": available,
                    "checked": enabled,
                    "items": items,
                }
            )
        result = {"groups": groups}
        if tab == "tools":
            result["loading"] = loading
        return result

    def _data(self, tab, overview=False):
        if tab in ("tools", "agents"):
            return self._components(tab, overview)
        if tab == "skills":
            rows = self._skills_schema(overview=overview)["sections"][0]["rows"]
            return {
                "groups": rows[-1].get("groups", []),
                "summary": rows[0]["text"] if rows[0]["type"] == "badge" else "0/0 · ~0 tokens",
            }
        if tab == "mcp":
            if overview:
                servers = mcp_sources.get_mcp_servers() if mcp_sources.is_initialized() else []
                return {
                    "groups": [
                        {
                            "items": [
                                {"label": s.get("name"), "checked": _McpListBridge._connection_mode(s) != "off"}
                                for s in servers
                            ]
                        }
                    ],
                    "global": bool(self.cfg.mcp_enabled.value),
                }
            if not self.mcpListCard:
                self.mcpListCard = _McpListBridge(self)
                self.mcpListCard.showAddCard.connect(self.showAddCard)
                self.mcpListCard.showEditCard.connect(self.showEditCard)
            return {"rows": self._mcp_schema()["sections"][0]["rows"], "values": self._mcp_values()}
        if tab == "hooks":
            if not self.hookListCard:
                controller = global_card_controller.get_global_card_controller()
                backend = getattr(getattr(controller, "_tab_manager", None), "backend", None)
                self._ensure_hook_bridge(getattr(backend, "hook_manager", None))
            from drifox_zero.sdk import hook_effective_command

            row = self._hooks_schema()["sections"][0]["rows"][0]
            for group in row["groups"]:
                for item in group["items"]:
                    hook_id = item["key"].split(":", 1)[1]
                    hook = self._hook_data_by_id.get(hook_id, {})
                    command = hook_effective_command(hook) or item["detail"] or ""
                    title = hook.get("statusMessage") or hook.get("name") or hook.get("description") or ""
                    title = str(title).strip().rstrip(":：")
                    if not title:
                        title = next((line.strip() for line in command.splitlines() if line.strip()), hook_id)
                    kind = str(hook.get("type") or "command")
                    item["label"] = title.splitlines()[0] or hook_id
                    item["detail"] = command
                    item["kind"] = kind
                    item["matcher"] = str(hook.get("matcher") or "")
                    if kind == "prompt" and not overview:
                        # 列表快照直接带上渲染好的 HTML，点开详情即刻有排版、不再二次跳变
                        item["detailHtml"] = self._hook_body_html(command)
                    item["search"] += f" {title} {hook_id}"

            if overview:
                return {"groups": row["groups"]}
            return {"rows": [row], "values": self._hooks_values()}
        if tab == "lsp":
            rows = self._lsp_schema()["sections"][0]["rows"]
            if overview:
                return {
                    "groups": [{"items": [dict(it, checked=it["tone"] == "ok") for it in rows[-1].get("items", [])]}]
                }
            return {"rows": rows, "values": self._lsp_values()}
        raise ValueError(tab)

    @staticmethod
    def _hook_body_html(text: str) -> str:
        """把提示词渲染成轻排版 HTML：保留 <tag> 字面标签，独占行的包裹标签前后留空行"""
        import re
        from html import escape

        source = (text or "").strip()
        if not source:
            return ""
        # XML 包裹标签行前后补空行，避免紧跟 <li> 最后一行导致闭合标签被 render 进去
        lines = source.splitlines()
        out_lines = []
        for idx, line in enumerate(lines):
            if re.fullmatch(r"\s*</?[A-Za-z_][A-Za-z0-9_:.-]*>\s*", line):
                if out_lines and out_lines[-1].strip():
                    out_lines.append("")
                out_lines.append(line.strip())
                if idx + 1 < len(lines) and lines[idx + 1].strip():
                    out_lines.append("")
            else:
                out_lines.append(line)
        normalized = "\n".join(out_lines)
        # 行内代码段之外把半角左尖括号转成实体，防止 <a href=...> 或 <tag> 被 HTML 解析吞字
        parts = re.split(r"(`+[^`\n]*`+)", normalized)
        cleaned = "".join(part if i % 2 else part.replace("<", "&lt;") for i, part in enumerate(parts))
        html = CapabilityActions._render_skill_markdown(cleaned)
        return html or f"<pre>{escape(source)}</pre>"

    def payload(self, tab):
        if tab not in (*TABS, "overview"):
            return {"error": "分类不存在"}
        self._current_tab = tab
        if self.mcpListCard and tab != "mcp":
            self.mcpListCard._sync_status_timer()
        if tab != "overview":
            result = self._data(tab)
            if tab == "mcp":
                self.mcpListCard._sync_status_timer()
                self.mcpListCard._update_mcp_token_count()
            return result
        overview = {}
        for name in TABS:
            try:
                data = self._data(name, overview=True)
                records = []
                unknown = 0
                for group in data["groups"]:
                    if not group["items"] and name in ("tools", "agents"):
                        unknown += 1
                    for item in group["items"]:
                        active = all(
                            (
                                data.get("global", True),
                                group.get("available", True),
                                group.get("checked", True),
                                item["checked"],
                            )
                        )
                        records.append(
                            {
                                "label": item["label"],
                                "detail": item.get("detail", ""),
                                "id": item.get("id", ""),
                                "source": group.get("label", ""),
                                "active": active,
                            }
                        )
                overview[name] = {
                    "items": records,
                    "unknown": unknown,
                    "loading": data.get("loading"),
                }
            except Exception:
                logger.exception(f"读取能力目录失败：{name}")
                overview[name] = {"error": "读取失败"}
        return overview
