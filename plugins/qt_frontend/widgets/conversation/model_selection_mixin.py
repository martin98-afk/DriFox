"""模型选择与供应商配置、思考强度、上下文占用。"""

from __future__ import annotations

import copy
import time
from typing import Callable, Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import Qt, QTimer

from ...dependencies import constants, engine_messages, model_metadata, provider_profiles
from ...qt.info_bar import InfoBar, InfoBarPosition
from ...utils import memory_governor
from ...utils.appearance import get_icon
from ...utils.design_tokens import Colors, font_size_css
from ...utils.provider_icons import get_provider_icon
from ...session_client import display_state
from ..composer_buttons import model_button_text
from ..tab_manager_window import TabManagerWindow
from .session_support import _bottom_notice, _start_usage_snapshot, _mw_attr
from .team_state import _mw_team_member_id
from .window_host import ConversationHost


class ModelSelectionMixin(ConversationHost):
    def _resolve_drifted_provider_config(self, old_info: dict) -> str:
        """旧 config_id 消失时，按服务商身份在新配置里找回对应条目 id。

        config_id 由 (API_URL, API_KEY) hash 生成，改 KEY 必换 id；密钥解锁后的
        配置迁移、云同步重写条目同样会换 id，而窗口仍握着旧 id。直接走
        「失效 → 回退列表第一项」会让用户看到模型被重置。这里用旧快照的
        provider_name 做唯一匹配（同名多条时再用配置名 name 收窄）；多匹配
        视为不明确，返回空串交给既有回退链。
        """
        if not old_info:
            return ""
        pname = str(old_info.get("provider_name", "") or "")
        if not pname:
            return ""
        candidates = [
            cid for cid, info in self._valid_configs.items() if str(info.get("provider_name", "") or "") == pname
        ]
        name = str(old_info.get("name", "") or "")
        if name and len(candidates) > 1:
            named = [cid for cid in candidates if str(self._valid_configs.get(cid, {}).get("name", "") or "") == name]
            if named:
                candidates = named
        if len(candidates) != 1:
            return ""
        return candidates[0]

    def _resolve_service_provider(self, name: str) -> Optional[str]:
        from ...dependencies import model_selection

        return model_selection.provider_id(self._valid_configs, name, getattr(self, "_display_to_config_id", {}))

    def _resolve_model_config_by_query(
        self, model_value: str, show_error: bool = True, capability_type: str = "chat"
    ) -> Optional[Dict]:
        from ...dependencies import model_selection

        cid, model, error = model_selection.query_target(
            self._valid_configs, self._current_provider_name, model_value, capability_type
        )
        if show_error and error:
            _bottom_notice(self, InfoBar.warning, *error)
        if not cid or not model:
            return None
        config = self._finalize_model_config(self._valid_configs[cid], model)
        config["capability_type"] = capability_type
        return config

    def _get_model_list_for_provider(self, provider: str) -> List[str]:
        from ...dependencies import model_selection

        return model_selection.provider_models(self._valid_configs.get(provider, {}), provider)

    def _fuzzy_match_model_name(
        self, provider: str, query: str, get_model_list: Callable[[], List[str]]
    ) -> Optional[str]:
        from ...dependencies import model_selection

        return model_selection.match_model(get_model_list(), query)

    def _stop_stream_for_actions(self):
        """动作队列的停流处理：否则 _create_new_session 会走 spawn_tab 另开标签页

        含团队邮件收尾与停止冷却，与手动停止路径保持一致。
        """
        if not self.backend.engine_state:
            return
        # 用 worker 真实状态而不是 UI 标志：_is_streaming 可能已复位但 worker 仍在跑
        # （日志出现 current_worker=None 的失联场景），漏停会让后续 new/send 撞上繁忙，
        # 结果是新会话只留下一张不会更新的空卡片
        if not (getattr(self, "_is_streaming", False) or self._worker_actually_busy()):
            return
        self._is_streaming = False
        self._set_ai_state("idle")
        self._toggle_send_stop(False)
        if self._current_assistant_card and not memory_governor._is_sip_deleted(self._current_assistant_card):
            self._current_assistant_card.stop_streaming_anim()
            self._current_assistant_card.finish_streaming(force_dock_off=True)
        try:
            # 停流预算要足够：500ms 对卡在 API 读上的 worker 不够，
            # 没停住就切会话 → 旧 worker 继续 emit，把新会话写成旧内容
            # （新会话里冒出旧任务的工具卡片就是这个原因）
            interrupted = self.backend.stop_streaming(timeout_ms=3000)
            if interrupted:
                self._apply_interrupted_messages_to_session(interrupted)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 停流失败: {e}")
        self.__dict__.setdefault("_team_stop_times", {})[_mw_team_member_id(self)] = time.monotonic()
        try:
            self._sync_team_mail_on_stop()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[ActionQueue] 收尾团队邮件失败: {e}")
            # 刷新上下文使用率指示器（清空后会回到 0%）
            self._refresh_context_usage_indicator()
        finally:
            self._pending_session_hook = False

    # ========== 命令卡片处理 ==========

    def _on_slash_triggered(self, query: str):
        """输入框 / 触发 - 更新命令卡片并显示"""
        if not hasattr(self, "_command_card"):
            return
        # 先按实际搜索结果定高，避免首帧先展开整张列表再收缩。
        card = self._command_card
        card.show_card(query)
        if card.filtered_count:
            self._card_manager.show_card("command", self._window_id)
            self.input_area.setFocus(Qt.OtherFocusReason)
        elif self._card_manager.is_card_visible("command", self._window_id):
            self._card_manager.hide_card("command", self._window_id)

    def _on_slash_dismissed(self):
        """输入框 / 触发结束 - 隐藏命令卡片"""
        if not hasattr(self, "_command_card"):
            return
        # 直接调用卡片的 dismiss 方法确保关闭，同时通过 CardManager 通知容器
        self._command_card.dismiss()
        self._card_manager.hide_card("command", self._window_id)

    def _on_slash_show_hint(self, cmd_name: str, selected_type: str = ""):
        """输入框 完整命令 + 空格 - 显示参数提示

        将命令卡片切换到 detail 模式，显示该命令的参数提示信息。
        按参数提示的实际高度展开容器。

        Args:
            cmd_name: 命令名（不含 /）
            selected_type: 选中项的 display_type（"command"/"prompt"/"agent"），
                          用于 detail 模式显示对应类型的 hint
        """
        if not hasattr(self, "_command_card"):
            return
        card = self._command_card
        # 只有进入对应参数时才需要枚举。普通命令无需读取所有模型能力和团队模板。
        data_provider = {
            "model_options": self._get_all_model_options_flat,
            "agent_options": self._get_selectable_agent_names,
            "template_options": self._get_team_template_names,
            "plugin_options": self._get_plugin_names,
        }
        # 提取当前输入文本和光标位置，让 show_command_detail 重建 widgets
        # 后能立即应用 active 状态（修复失焦→重新聚焦时 active 状态丢失）
        # ⚠️ 卡片在 plain 域消费 cursor_pos（与 full_text 切片比较），命令胶囊
        # 存在时 doc 与 plain 坐标不等长，必须经输入框换算
        full_text = self.input_area.toPlainText()
        cursor_pos = self.input_area._plain_offset_from_doc(self.input_area.textCursor().position())
        # 切换到 detail 模式（按选中类型显示对应 hint）
        card.show_command_detail(
            cmd_name,
            selected_type,
            data_provider=data_provider,
            full_text=full_text,
            cursor_pos=cursor_pos,
        )
        if card.is_card_visible:
            self._card_manager.show_card("command", self._window_id)
        # 把焦点还给输入框
        self.input_area.setFocus(Qt.OtherFocusReason)

    # ========== 文件提及卡片处理 ==========

    def _get_current_workdir(self) -> str:
        """获取当前工作目录（项目根目录）"""
        # 临时对话页：工作目录固定为整页临时目录（tmp 目录不入 _current_workdir
        # 实例缓存，直接读缓存会拿到项目目录 → metadata.workdir / @ 文件列表错位）
        if self.__dict__.get("_is_temp_scope", False):
            try:
                workdir = self.backend.tool_resources.get_workdir()
                if workdir:
                    return str(workdir)
            except Exception:
                pass
            return ""
        # 优先从实例缓存获取
        project = getattr(self, "_current_project", "")
        if project and hasattr(self, "_current_workdir") and self._current_workdir:
            if project in self._current_workdir:
                return self._current_workdir[project]
        # 降级：尝试从 tool_resources 获取
        try:
            workdir = self.backend.tool_resources.get_workdir()
            if workdir:
                return workdir
        except Exception:
            pass
        return ""

    def _on_at_triggered(self, query: str):
        """首次 @ 由 show_card 异步建立目录缓存，之后复用。"""
        if not hasattr(self, "_file_mention_card"):
            return

        workdir = self._get_current_workdir()
        if not workdir:
            return

        card = self._file_mention_card
        # ⚠️ 先加载卡片内容并设置正确高度，再让 CardManager 展开容器
        # 若顺序反转（先 CardManager 后 show_card），_do_expand 会在卡片
        # fixedHeight 尚未设置时读取 QScrollArea 默认 sizeHint（≈72px=2 item），
        # 导致容器动画到错误高度且因动画钳制 maximumHeight 不触发 Resize 修正。
        project = getattr(self, "_current_project", "")
        # 同一次 @ 筛选只读一次工作区表。附加目录单独变更也会重新发布
        # _last_project_ctx，即使主目录未变，需按对象身份判定失效。
        context = self.__dict__.get("_last_project_ctx")
        scope = (project, workdir, self.__dict__.get("_current_session_id"), self._is_temp_scope)
        cached = self.__dict__.get("_mention_workspaces")
        if cached and cached[0] is context and cached[1] == scope and card.is_card_visible:
            extras = cached[2]
        else:
            memory = None if self._is_temp_scope else self.backend.memory_manager
            extras = memory.additional_workspaces(project, workdir) if memory else []
            self._mention_workspaces = (context, scope, extras) if memory else None
        card.show_card(workdir, query, project=project, additional_roots=extras)
        self._card_manager.show_card("file_mention", self._window_id)
        # 把焦点还给输入框
        self.input_area.setFocus(Qt.OtherFocusReason)

    def _on_at_dismissed(self):
        """输入框 @ 触发结束 - 隐藏文件提及卡片"""
        if not hasattr(self, "_file_mention_card"):
            return
        self._file_mention_card.dismiss()
        self._card_manager.hide_card("file_mention", self._window_id)

    def _on_file_mention_selected(self, file_path: str):
        """文件被选中 - 添加为 attachment chip，移除 @ 文本"""
        if not hasattr(self, "_file_mention_card"):
            return
        # 关闭卡片
        self._file_mention_card.dismiss()
        self._card_manager.hide_card("file_mention", self._window_id)

        # 普通文件替换为胶囊，媒体只移除 @query。
        self.input_area.insert_file_mention(file_path)

        # 添加到附件列表（复用拖拽文件的 chip 机制）
        if self._add_attachment(file_path):
            self._rebuild_attachment_chips()

        # 聚焦输入框
        self.input_area.setFocus(Qt.OtherFocusReason)

    def _on_mention_selected(self, entry: dict):
        """插件提及条目被选中（@ 卡片顶部智能体区）

        通用行为：@query 替换为 ``@名称 `` 字面文本；随后派发给
        提供者插件接管语义行为（如 assistant_hub 临时切换会话助手）。
        """
        if not hasattr(self, "_file_mention_card"):
            return
        self._file_mention_card.dismiss()
        self._card_manager.hide_card("file_mention", self._window_id)

        self.input_area.insert_assistant_mention(entry.get("name", ""), entry.get("color", ""))

        try:
            from ...ui_plugin_registry import UIPluginRegistry

            session = self.backend.get_current_session() if self.backend else None
            UIPluginRegistry.get_instance().dispatch_mention_selected(
                str(entry.get("provider_id", "")),
                entry,
                {
                    "window_id": self._window_id,
                    "main_widget": self,
                    "session_id": getattr(session, "session_id", "") if session else "",
                },
            )
        except Exception as e:
            logger.warning(f"[MainWidget] 派发 mention 选中失败: {e}")

        self.input_area.setFocus(Qt.OtherFocusReason)

    def _on_session_selected(self, entry: dict):
        """引用随编辑器对象保存，只有发送时仍在正文中的引用才交给引擎。"""
        if not hasattr(self, "_file_mention_card"):
            return
        self._file_mention_card.dismiss()
        self._card_manager.hide_card("file_mention", self._window_id)
        sid = str(entry.get("session_id") or "")
        if sid:
            self.input_area.insert_session_mention(sid, str(entry.get("name") or "历史会话"))
        self.input_area.setFocus(Qt.OtherFocusReason)

    def _get_all_model_options_flat(self) -> list:
        """平展所有服务商:模型名选项列表（带描述）

        条目格式：{"value": "display:model", "description": "..."}，
        描述来自 models.dev / 硬编码能力字典的 note 字段（无则空串）。
        供命令卡片枚举值模式显示当前模型描述。
        """

        options = []
        for config_id, config in self._valid_configs.items():
            # 用 display_name 给用户看，避免 UUID 出现
            display = config.get("display_name", config.get("provider_name", config_id))
            models = self._get_model_list_for_provider(config_id)
            provider = config.get("provider_name", "")
            for model in models:
                caps = model_metadata.get_model_capabilities(model, provider)
                note = (caps.get("note", "") or "").strip()
                options.append({"value": f"{display}:{model}", "description": note})
        return sorted(options, key=lambda x: x["value"])

    def _get_selectable_agent_names(self) -> list:
        """可作为子智能体/智能体命令取用的 agent 选项列表（带描述）

        条目格式：{"value": name, "description": "..."}（无描述则空串）。
        供命令卡片枚举值模式显示当前 agent 描述。
        """
        if not self.backend or not self.backend.agent_manager:
            return []
        all_agents = self.backend.agent_manager.list_agents(include_hidden=False)
        items = [
            {"value": a.name, "description": (a.description or "").strip()}
            for a in all_agents
            if a.mode in ("subagent", "all")
        ]
        return sorted(items, key=lambda x: x["value"])

    def _get_team_template_names(self) -> list:
        """获取所有已保存的团队模板选项列表（带描述）

        条目格式：{"value": name, "description": "..."}（无描述则空串）。
        供命令卡片枚举值模式显示当前模板描述。
        """
        try:
            from ...dependencies import templates as _templates_service

            templates = _templates_service().list_templates()
            items = [{"value": t["name"], "description": (t.get("description") or "").strip()} for t in templates]
            return sorted(items, key=lambda x: x["value"])
        except Exception:
            return []

    def _get_plugin_names(self) -> list:
        """获取所有已发现的插件选项列表（带描述）

        条目格式：{"value": name, "description": "..."}（无描述则空串）。
        供命令卡片枚举值模式显示当前插件描述。
        """
        try:
            from ...dependencies import plugin_catalog

            pm = plugin_catalog
            if not pm.is_initialized():
                return []
            plugins = pm.list_plugins()
            items = [{"value": p.name, "description": (p.description or "").strip()} for p in plugins if p.name]
            return sorted(items, key=lambda x: x["value"])
        except Exception:
            return []

    def _prepare_model_selector(self):
        """首次点击前准备浮层和本地页面，显示时再取最新模型目录。"""
        self._ensure_model_selector_card_content()
        self._model_selector_card.prepare_view()

    def _needs_first_provider(self) -> bool:
        # 已保存的供应商在启动期间可能还没有进入可用列表。
        return not self._valid_configs and not self.cfg.llm_saved_providers.value

    def _show_missing_model_warning(self, *, setup_id: str = "", disabled: bool = False) -> None:
        from ...qt.controls import PrimaryPushButton
        from ...qt.info_bar import InfoBarIcon

        draft = self._input_draft_key()
        first = self._needs_first_provider()
        if first:
            message, action = "先添加模型供应商，草稿会保留。", "添加供应商"
        elif setup_id:
            message, action = "这家供应商还没有启用模型，草稿会保留。", "去启用模型"
        elif disabled:
            message, action = "原模型已停用，请重新选择。草稿已保留。", "选择模型"
        else:
            message, action = "请先选择聊天模型，草稿会保留。", "选择模型"
        warning = getattr(self, "_missing_model_warning", None)
        if self._qt_widget_alive(warning) and warning.isVisible():
            if (
                warning.property("draftKey") == draft
                and warning.property("firstProvider") == first
                and warning.property("setupId") == setup_id
                and warning.contentLabel.text() == message
            ):
                return
            warning.close()

        warning = self._missing_model_warning = InfoBar(
            InfoBarIcon.WARNING,
            "消息未发送",
            message,
            parent=TabManagerWindow.get_instance() or self.window(),
            duration=7000,
            position=InfoBarPosition.TOP,
        )
        warning.setProperty("draftKey", draft)
        warning.setProperty("firstProvider", first)
        warning.setProperty("setupId", setup_id)
        choose = PrimaryPushButton(action, warning)
        warning.addWidget(choose)
        choose.clicked.connect(warning.close)
        choose.clicked.connect(lambda: self._open_model_selector_for_draft(draft, setup_id))
        warning.show()

    def _open_model_selector_for_draft(self, draft: str, setup_id: str = "") -> None:
        # 通知挂在主窗口。切换项目、会话或进入设置后不再替旧草稿打开选模框。
        if not self.current_model_btn.isVisible() or self._input_draft_key() != draft:
            return
        if setup_id:
            from ...dependencies import provider_save_plan
            from ..cards.global_card_controller import get_global_card_controller

            # 绑定原配置。提示尚未消失时，用户也可能已经删除配置或在原供应商选好了模型。
            config = self._get_session_model_config(self._current_session_id) or {}
            if config.get("config_id") != setup_id or setup_id not in self._valid_configs:
                return
            current = str(config.get("模型名称") or "").strip()
            if current and not provider_save_plan.is_model_disabled(current, config):
                return
            controller = get_global_card_controller()
            if controller is not None:
                controller.open_provider_workspace("edit", setup_id, self._valid_configs[setup_id])
        elif self._needs_first_provider():
            self._on_add_provider_from_card()
        elif not self._model_selector_visible():
            self.current_model_btn.click()

    def _toggle_model_selector_card(self):
        """切换模型选择浮层的显示"""
        self._ensure_model_selector_card()
        popup = self._model_selector_card
        if popup.isVisible() and not popup.is_closing:
            popup.dismiss()
            return
        # 键盘或极快点击未经过悬停，先启动本地页面，加载期间再构建模型目录。
        self._prepare_model_selector()
        popup.content.request_providers()
        # 顶层窗口从最小化恢复后再锚定，否则坐标按最小化前的几何算
        top_window = self.window()
        if top_window:
            if top_window.isMinimized():
                top_window.showNormal()
            top_window.activateWindow()
            top_window.raise_()
        popup.show_at(getattr(self, "current_model_btn", None))

    def _load_model_selector_to_card(self):
        """加载模型数据到模型选择卡片"""
        # 兜底：延迟构建未完成（800ms 未到 / P2 懒加载 pending / 构建失败）时
        # 立即构建内容，避免 _model_selector_card_content 为 None 崩溃
        self._ensure_model_selector_card_content()
        from ...dependencies import selector_data

        # 启动早期实例配置仍在等待供应商，读取合并目录会在主线程等待插件扫描。
        # 配置到达后 _load_model_configs 会主动刷新已打开的浮层。
        loading = not self._valid_configs and bool(self.cfg.llm_saved_providers.value)
        merged_provider_models = constants.get_merged_provider_models() if self._valid_configs else {}
        provider_models_data, self._display_to_config_id, self._display_to_provider_name = (
            selector_data.build_selector_provider_data(
                self._valid_configs, self._current_provider_name, merged_provider_models
            )
        )
        # display_name → provider_name 映射（model_selector 找 icon 用）与 rows 同源产出，口径一致

        # 找当前选中服务商的 display_name（与 selector 同口径 or 链：display_name → provider_name → current 本身）
        current_display = ""
        if self._current_provider_name in self._valid_configs:
            config = self._valid_configs[self._current_provider_name]
            current_display = config.get("display_name") or config.get("provider_name") or self._current_provider_name

        self._model_selector_card_content.set_providers_data(
            provider_models_data,
            current_display,
            self._current_model_name or "",
            self._display_to_provider_name,
            loading=loading,
        )

    # ──────────────────────────────────────────────
    # models.dev 动态数据后台预热
    # ──────────────────────────────────────────────
    def _start_models_dev_sync(self):
        """各窗口共用模块级目录。若后台仍在加载，订阅同一轮结果，不额外持有旧目录。"""
        from weakref import ref

        from ...dependencies import model_catalog

        window = ref(self)

        def _on_done(result):
            target = window()
            if target is not None and not getattr(target, "_is_destroyed", False):
                try:
                    target._models_dev_ready.emit(result)
                except RuntimeError:
                    pass  # Qt 窗口已销毁

        if model_catalog.join_pending_refresh(_on_done):
            return
        cached = model_catalog.get_dynamic_models()
        if cached.provider_models or cached.model_capabilities:
            self._models_dev_ready.emit(cached)
            return
        model_catalog.refresh_dynamic_models_async(on_done=_on_done, join_if_busy=True)

    def _on_add_provider_from_card(self):
        """从模型选择浮层点击「新建供应商」 - 直达设置 › 供应商 › 供应商墙"""
        if self._model_selector_visible():
            self._model_selector_card.close()
        from ..cards.global_card_controller import get_global_card_controller

        cc = get_global_card_controller()
        if cc is not None:
            cc.open_provider_workspace("wall")

    def _on_configure_providers_from_card(self, display_name: str = ""):
        """从模型选择卡片点供应商编辑入口 - 直达该供应商的编辑页。

        display_name 是网页分组行的供应商显示名；映射不到时回退到当前选中的
        服务商（一跳到位），再回退到设置 › 供应商列表。
        """
        if self._model_selector_visible():
            self._model_selector_card.close()

        config_id = ""
        if display_name:
            config_id = getattr(self, "_display_to_config_id", {}).get(display_name, "")
            if not config_id:
                for cid, info in (getattr(self, "_valid_configs", {}) or {}).items():
                    if display_name in (
                        info.get("name"),
                        info.get("provider_name"),
                        info.get("display_name"),
                        info.get("config_id"),
                    ):
                        config_id = cid
                        break
        if not config_id:
            current_provider = getattr(self, "_current_provider_name", "")
            if current_provider in (getattr(self, "_valid_configs", {}) or {}):
                config_id = current_provider
        provider_info = (getattr(self, "_valid_configs", {}) or {}).get(config_id) if config_id else None

        from ..cards.global_card_controller import get_global_card_controller

        cc = get_global_card_controller()
        if cc is not None:
            if config_id and provider_info is not None:
                cc.open_provider_workspace("edit", config_id, provider_info)
            else:
                cc.open_provider_workspace("list")

    def _on_model_selected_from_popup(self, provider_name: str, model_name: str):
        """从弹窗/卡片选中模型后切换

        provider_name 可能是 display_name（如 "OpenCode Zen #2"）或 config_id，
        统一转回 config_id 后再处理。

        全局配置保存手动选中的服务商和模型，作为新会话默认值，
        但窗口实例的 _current_provider_name/_current_model_name 不受其他窗口影响。
        """
        # 关键修复：先转 config_id，避免后续 _valid_configs[display_name] 创建新条目
        display_to_config = getattr(self, "_display_to_config_id", {})
        config_id = display_to_config.get(provider_name, provider_name)
        # 用户已在本窗口明确选择模型，优先于延迟应用的历史会话模型。
        self._user_manually_selected_model = True
        self._current_provider_name = config_id
        self._current_model_name = model_name
        # [并发] 模型选择按会话保存：单窗口多会话共用窗口模型，不记录到会话会出现
        # 「改一个会话的模型、切到别的会话全变」。会话无历史消息时也据此恢复。
        try:
            cur_session = self.session_manager.get_current_session()
            if cur_session is not None:
                meta = getattr(cur_session, "metadata", None)
                if not isinstance(meta, dict):
                    meta = {}
                    cur_session.metadata = meta
                meta["model"] = {
                    "config_id": config_id,
                    "model_name": model_name,
                    "provider_name": str((self._valid_configs.get(config_id) or {}).get("provider_name", "") or ""),
                }
                # 选择随即落库：切走会话时按 metadata["model"] 恢复
                change = getattr(_mw_attr(self, "backend"), "set_session_model", None)
                if callable(change):
                    change(cur_session.session_id, config_id, model_name, meta["model"]["provider_name"])
                # （仅改元数据不置脏会被切会话保存链跳过）
                self._session_dirty = True
                self._save_current_session_to_history()
                # 空会话（无消息的团队成员会话等）被 _session_has_history_to_save
                # 守卫跳过：按 session_id 定向更新已存在记录的 metadata，不新建空记录
                if self._session_dirty and _mw_attr(self, "history_manager") is not None:
                    _sid = str(getattr(cur_session, "session_id", "") or "")
                    if callable(change):
                        # 不能在保存失败后用前端消息覆盖后端。空成员记录也由持有会话的进程更新。
                        if not getattr(cur_session, "is_temp", False) and not self._session_has_history_to_save(
                            cur_session
                        ):
                            _, updated = self.backend.persist_session(_sid, mode="metadata")
                            self._session_dirty = not updated
                    elif _sid and self.history_manager.update_session_by_id(
                        _sid,
                        list(getattr(cur_session, "messages", None) or []),
                        metadata=self._persistable_session_metadata(cur_session),
                    ):
                        self._session_dirty = False
        except Exception:  # noqa: BLE001 - 记录失败不拦模型切换
            logger.exception("[Session] 保存会话模型选择失败")
        # 手动选择更新新会话默认值；自动跟随历史模型只改窗口状态。
        self.cfg.set(self.cfg.llm_selected_model, config_id, save=True)

        # 更新 saved_providers 中的模型名称
        # 注意：必须用 deepcopy！ConfigItem.value 返回内部 dict 引用，原地修改后 set 回同一对象不会触发 valueChanged 信号
        saved_providers = copy.deepcopy(self.cfg.llm_saved_providers.value) or {}
        # 优先用 _display_to_config_id 映射找 config_id；
        # 找不到时回退到遍历查找（兼容旧代码路径）
        if config_id not in saved_providers:
            config_id = None
            for cid, info in saved_providers.items():
                if cid == provider_name or info.get("provider_name") == provider_name:
                    config_id = cid
                    break
        if config_id and config_id in saved_providers:
            saved_providers[config_id]["模型名称"] = model_name
            self.cfg.set(self.cfg.llm_saved_providers, saved_providers, save=True)
            # 更新 _valid_configs 确保 ChatEngine 能读到最新配置
            self._valid_configs[config_id] = saved_providers.get(config_id, {}).copy()
            self._valid_configs[config_id]["模型名称"] = model_name
            # ★ 用量聚合（T6）：配置快照变更后失效用量/余额缓存（幂等）
            try:
                from ...dependencies import base_usage

                base_usage().invalidate(config_id)
            except Exception:
                pass

        # 重新加载模型配置（_load_model_configs 已修复：保持窗口自身选择优先）
        self._load_model_configs()

        self._update_model_selector_btn()
        self._refresh_context_usage_indicator()
        self._update_balance_display()

        # 关闭模型选择浮层（如果已打开）
        if self._model_selector_visible():
            self._model_selector_card.dismiss()

    def _select_new_session_model(self) -> None:
        """新建时读取上次手选的服务商和模型，不沿用浏览历史时的窗口选择。"""
        # 启动期供应商可能尚未就绪，稍后的配置加载不能再补用旧会话的模型。
        self._pending_model_restore = None
        self._user_manually_selected_model = False
        configs = _mw_attr(self, "_valid_configs")
        if not configs:
            return
        cid = self.cfg.llm_selected_model.value
        if cid not in configs:
            cid = provider_profiles.chat_fallback_candidate(configs)
        model = configs.get(cid, {}).get("模型名称", "")
        if (cid, model) != (self._current_provider_name, self._current_model_name):
            self._current_provider_name, self._current_model_name = cid, model
            self._update_model_selector_btn()

    def _follow_session_meta_model(self, session) -> None:
        """按会话元数据里记录的模型选择恢复窗口当前模型（切会话优先于消息扫描）。

        单窗口多会话共用窗口级 _current_model_name；模型选择必须按会话记录
        （_on_model_selected_from_popup 写入 session.metadata["model"]），
        否则切会话时会沿用上一个会话的模型（或按历史消息误恢复）。
        """
        meta = getattr(session, "metadata", None) or {}
        m = meta.get("model") if isinstance(meta, dict) else None
        model_name = str(m.get("model_name") or "") if isinstance(m, dict) else ""
        if not model_name:
            # 成员会话未写 metadata["model"]（旧数据/外部恢复）：按模型档案兜底
            profile = str(meta.get("team_model_profile") or "") if isinstance(meta, dict) else ""
            if profile:
                try:
                    model_str = self._team_model_for_profile(profile)
                except Exception:  # noqa: BLE001
                    model_str = ""
                if model_str:
                    valid = getattr(self, "_valid_configs", None) or {}
                    if not valid:
                        provider, separator, model = model_str.partition(":")
                        self._pending_model_restore = (
                            model.strip() if separator else provider.strip(),
                            provider.strip() if separator else "",
                            "",
                        )
                        return
                    try:
                        target = self._resolve_model_selection_query(model_str)
                    except Exception:  # noqa: BLE001
                        target = None
                    if target and target != (self._current_provider_name, self._current_model_name):
                        self._current_provider_name, self._current_model_name = target
                        self._user_manually_selected_model = True
                        self._update_model_selector_btn()
                        self._refresh_context_usage_indicator()
            return
        config_id = str(m.get("config_id") or "")
        provider_hint = str(m.get("provider_name") or "")
        if not self._valid_configs:
            # 启动早期配置晚于会话显示就绪：暂存待 _load_model_configs 补恢复
            self._pending_model_restore = (model_name, provider_hint, config_id)
            return
        target = None
        valid = self._valid_configs or {}
        if config_id and config_id in valid and self._model_belongs_to_provider(model_name, config_id):
            target = (config_id, model_name)
        else:
            target = self._resolve_history_model_target(model_name, provider_hint, config_id)
        if not target:
            return
        if target == (self._current_provider_name, self._current_model_name):
            return
        self._current_provider_name, self._current_model_name = target
        self._user_manually_selected_model = True
        self._update_model_selector_btn()
        self._refresh_context_usage_indicator()

    def _follow_session_model(self, messages) -> None:
        """加载历史会话后跟随该会话最后使用的模型。

        来源：倒序扫 assistant 消息，取第一条带 model_name 的（与团队恢复
        `_apply_model_selection_to_window` 同源口径）。解析到可用服务商配置
        后切到该模型；解析不到（模型已被删除 / 服务商已移除）时保持当前
        窗口选择不动。

        只改窗口实例态，不走 `_on_model_selected_from_popup` —— 后者会
        save=True 把全局默认模型也改成历史模型，污染新窗口的默认选择。

        窗口初始化早期 `_valid_configs` 尚未加载（启动恢复会话早于延迟
        1500ms 的 `_load_model_configs`），此时暂存待补，由
        `_load_model_configs` 末尾补应用。
        """
        if not isinstance(messages, list) or not messages:
            return
        model_name = ""
        provider_hint = ""
        config_id = ""
        for msg in reversed(messages):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            if msg.get("model_name"):
                model_name = str(msg["model_name"])
                provider_hint = str(msg.get("provider_name") or "")
                config_id = str(msg.get("config_id") or "")
                break
        if not model_name:
            return
        if not self._valid_configs:
            self._pending_model_restore = (model_name, provider_hint, config_id)
            return
        target = self._resolve_history_model_target(model_name, provider_hint, config_id)
        if not target:
            # 同模型名多供应商（历史消息缺 config_id）：按会话记录消歧，
            # 不用窗口当前（此刻窗口可能还是上一个会话的模型）
            target_cid = self._disambiguate_model_provider(
                model_name, self._providers_for_model_name(model_name), allow_window_current=False
            )
            if target_cid:
                target = (target_cid, model_name)
        if not target:
            return
        if target == (self._current_provider_name, self._current_model_name):
            return  # 已经是该模型，不重复刷新（余额/套餐/圆环刷新的副作用不必要）
        self._current_provider_name, self._current_model_name = target
        # 已恢复会话的模型，后续延迟恢复以此为准。
        self._user_manually_selected_model = True
        self._update_model_selector_btn()
        self._refresh_context_usage_indicator()

    def _resolve_history_model_target(
        self, model_name: str, provider_hint: str = "", config_id: str = ""
    ) -> Optional[tuple]:
        from ...dependencies import model_selection

        return model_selection.history_target(self._valid_configs, model_name, provider_hint, config_id)

    def _reply_messages(self, messages):
        """定位当前回复的助手消息，预处理尚未写入本轮提问时返回空列表。"""
        card = self._current_assistant_card
        turn_id = getattr(card, "_turn_id", None)
        start = getattr(card, "_ephemeral_message_start", 0)
        replies = []
        for index in range(len(messages) - 1, start - 1, -1):
            msg = messages[index]
            if turn_id and msg.get("_delivery_id") == turn_id:
                return replies
            if msg.get("role") == "user" and not engine_messages.is_hook_message(msg):
                if turn_id and engine_messages.user_turn_id(msg) != turn_id:
                    return []
                return replies
            if msg.get("role") == "assistant":
                replies.append(msg)
        return [] if turn_id else replies

    @staticmethod
    def _latest_reply_message(messages, card=None):
        """插话换卡后没有轮次标识时按最后一条提问定位，有标识则必须属于这一轮。"""
        turn_id = getattr(card, "_turn_id", None)
        if not isinstance(turn_id, str):
            turn_id = None
        start = getattr(card, "_ephemeral_message_start", None)
        if not isinstance(start, int) or start < 0:
            start = None
        target = None
        for index in range(len(messages or []) - 1, (start or 0) - 1, -1):
            msg = messages[index]
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "assistant" and target is None:
                target = msg
                if not turn_id:
                    return target
            if role == "user":
                # 带事件 ID 的内部投递也可以归属自己的回复，跳过其余 hook 上下文。
                if turn_id and (engine_messages.user_turn_id(msg) == turn_id or msg.get("_delivery_id") == turn_id):
                    return target
                if not engine_messages.is_hook_message(msg):
                    return None
        # 临时消息可能没有持久化提问，但卡片已记录本轮消息起点。
        return target if start is not None else None

    def _stamp_final_reply_elapsed(self, elapsed: float) -> None:
        """把轮次落定的整轮耗时写入 session.messages 本轮最后一条 assistant。"""
        session = self.session_manager.get_current_session() if self.session_manager else None
        if session is None or not getattr(session, "messages", None):
            return
        target = self._latest_reply_message(session.messages, getattr(self, "_current_assistant_card", None))
        if target is None:
            return
        target["elapsed"] = round(float(elapsed), 1)
        if not (
            callable(getattr(type(_mw_attr(self, "backend")), "persist_session", None))
            and getattr(getattr(self, "history_manager", None), "writes_message_log", False) is True
        ):
            self._session_dirty = True

    def _round_model_snapshot(self) -> tuple:
        """本轮回复真实使用的 (model_name, config_id)。

        优先读当前回复卡片的快照（卡片创建时刻记录的窗口选择，天然正确），
        卡片缺失才回退当前窗口状态。防竞态：流式期间用户切换模型时，
        补写消息元数据不得用「结束时刻」的选择覆盖本轮真实来源。
        """
        card = getattr(self, "_current_assistant_card", None)
        if card is not None and not memory_governor._is_sip_deleted(card):
            m = str(getattr(card, "model_name", "") or "")
            c = str(getattr(card, "_provider_config_id", "") or "")
            if m or c:
                return m, c
        return (
            str(getattr(self, "_current_model_name", "") or ""),
            str(getattr(self, "_current_provider_name", "") or ""),
        )

    def _model_belongs_to_provider(self, model_name: str, config_id: str) -> bool:
        from ...dependencies import model_selection

        return model_selection.model_belongs(self._valid_configs, model_name, config_id)

    def _providers_for_model_name(self, model_name: str) -> list:
        """列出 _valid_configs 中模型归属成立的 config_id（「模型名称」或模型列表命中）。"""
        if not model_name or not self._valid_configs:
            return []
        return [cid for cid in self._valid_configs if self._model_belongs_to_provider(model_name, cid)]

    def _disambiguate_model_provider(
        self, model_name: str, candidates: list, *, allow_window_current: bool = True
    ) -> str:
        """同模型名多供应商时按会话记录消歧（metadata → 历史消息）→ 窗口当前。

        历史消息缺 config_id/provider_name 时，模型名可能命中多个供应商；优先
        用该会话自己的模型选择/带 config_id 的历史消息，仍不唯一才用窗口当前
        （切会话恢复时窗口还是上一个会话的选择，调用方传 allow_window_current=False）。
        返回 config_id 或空串。
        """
        if not model_name or not candidates:
            return ""
        if len(candidates) == 1:
            return candidates[0]
        session = self.session_manager.get_current_session() if self.session_manager else None
        meta = getattr(session, "metadata", None) if session is not None else None
        m = meta.get("model") if isinstance(meta, dict) else None
        if isinstance(m, dict) and str(m.get("model_name") or "") == model_name:
            cid = str(m.get("config_id") or "")
            if cid in candidates:
                return cid
        if session is not None:
            for msg in reversed(getattr(session, "messages", None) or []):
                if not isinstance(msg, dict) or msg.get("role") != "assistant":
                    continue
                if str(msg.get("model_name") or "") != model_name:
                    continue
                cid = str(msg.get("config_id") or "")
                if cid in candidates:
                    return cid
                hint = str(msg.get("provider_name") or "")
                if hint:
                    cid = self._resolve_service_provider(hint) or ""
                    if cid in candidates:
                        return cid
        if allow_window_current and str(getattr(self, "_current_model_name", "") or "") == model_name:
            cur_cid = str(getattr(self, "_current_provider_name", "") or "")
            if cur_cid in candidates:
                return cur_cid
        return ""

    def _switch_to_message_model(self, model_name: str, config_id: str = "", provider_hint: str = "") -> bool:
        """点击消息卡片模型标签：精确切回该消息使用的服务商与模型。

        解析优先级（与 _resolve_history_model_target 同口径）：
          1. config_id 直查 + 模型归属校验（防 config_id 对但模型已不在该服务商）
          2. (provider_hint, model_name) 反查
        解析不到返回 False（调用方负责提示），绝不退而切当前服务商。

        返回 True 时已切到目标（走 _on_model_selected_from_popup，含全局默认保存）。
        """
        if not model_name:
            return False
        # 1) config_id 有效且模型归属成立 → 直切
        if config_id and config_id in self._valid_configs and self._model_belongs_to_provider(model_name, config_id):
            self._on_model_selected_from_popup(config_id, model_name)
            return True
        # 2) 反查（config_id 失效 / 归属不成立时，用 provider_hint + 模型名再试一次）
        target = self._resolve_history_model_target(model_name, provider_hint, "")
        if target and self._model_belongs_to_provider(model_name, target[0]):
            self._on_model_selected_from_popup(target[0], model_name)
            return True
        # 3) 同模型名多供应商（历史消息缺 config_id/provider_hint）：按会话记录消歧
        target_cid = self._disambiguate_model_provider(model_name, self._providers_for_model_name(model_name))
        if target_cid:
            self._on_model_selected_from_popup(target_cid, model_name)
            return True
        return False

    def _on_footer_model_label_clicked(self, model_name: str, config_id: str = "", provider_hint: str = ""):
        """用户点击消息卡片页脚的模型标签 — 精确切换回该消息的服务商和模型"""
        if self._switch_to_message_model(model_name, config_id, provider_hint):
            return
        _bottom_notice(
            self,
            InfoBar.warning,
            "未找到供应商",
            f"未找到「{model_name}」对应的供应商记录，可能已被移除",
            duration=3000,
        )

    def _get_model_btn_text_style(self) -> str:
        """动态构建模型按钮文字样式（运行时重新计算 font_size_css）"""
        Colors.refresh()
        return (
            f"color: {Colors.TEXT_PRIMARY}; {font_size_css(11)} "
            "font-weight: normal; background: transparent; border: none;"
        )

    def _refresh_provider_icon_pixmap(self):
        """按当前主题重设输入框模型按钮的服务商 icon 位图。

        get_provider_icon 的 LRU 缓存键含主题状态，主题切换后取到的是新主题
        QIcon；但 QLabel.setPixmap 落的是静态位图，必须重取重设才生效。
        自定义服务商不在 ProviderRegistry → get_provider_icon 返回空 icon，
        回退 qrc 通用「大模型」图标（主题感知），避免空白。
        """
        if not hasattr(self, "_model_btn_icon"):
            return
        pname = self._current_provider_name
        if pname in self._valid_configs:
            pname = self._valid_configs[pname].get("provider_name", pname)
        icon = get_provider_icon(pname) if pname else None
        if not icon or icon.isNull():
            icon = get_icon("大模型")
        # 按屏幕像素密度取样，避免小图标被放大后发虚。
        ratio = self._model_btn_icon.devicePixelRatioF()
        side = round(15 * ratio)
        pm = icon.pixmap(side, side)
        if max(pm.width(), pm.height()) > side:
            pm = pm.scaled(side, side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pm.setDevicePixelRatio(ratio)
        self._model_btn_icon.setPixmap(pm)

    def _update_model_selector_btn(self):
        """更新模型选择按钮的图标和文字显示"""
        from ..cards.settings.model_selector_card import _format_cost_number

        if not hasattr(self, "current_model_btn"):
            return
        self._update_first_run_progress()
        display = self._current_provider_name
        if self._current_provider_name in self._valid_configs:
            config = self._valid_configs[self._current_provider_name]
            display = config.get("display_name", self._current_provider_name)
        # 设置图标（按 provider_name 查插件图标注册表，不按 UUID 查；
        # 含自定义服务商回退 + 主题感知重设，见 _refresh_provider_icon_pixmap）
        self._refresh_provider_icon_pixmap()

        # 设置文字（用 display_name 给用户看，避免 UUID 显示）
        if self._current_provider_name and self._current_model_name:
            self._model_btn_text.setText(model_button_text(self._current_model_name))
            caps = model_metadata.resolve_capabilities_for_model(
                self._current_model_name, self._current_provider_def_name()
            )
            note = caps.get("note", "")
            # 第一行：服务商 · 模型 · 价格(单位在末尾一次) · 多模态/思考
            cost_parts = []
            cost = caps.get("cost") or {}
            for key, label in (("input", "in"), ("output", "out"), ("cache_read", "cache")):
                v = cost.get(key)
                if v is not None:
                    cost_parts.append(f"{label}:{_format_cost_number(v)}")
            extra_parts = []
            if cost_parts:
                extra_parts.append(" ".join(cost_parts) + " $/M")
            # 能力段（与模型选择卡 tooltip 同源纯函数，避免两处判定漂移）
            from ..capability_badges import build_capability_tooltip

            cap_text = build_capability_tooltip(caps)
            if cap_text:
                extra_parts.append(cap_text)
            tooltip = f"{display} · {self._current_model_name}"
            if extra_parts:
                tooltip += " · " + " ".join(extra_parts)
            if note:
                tooltip += f"\n{note}"
            self.current_model_btn.setToolTip(tooltip)
        elif self._current_provider_name:
            self._model_btn_text.setText(display)
            self.current_model_btn.setToolTip(display)
        else:
            self._model_btn_text.setText("选择模型")
            self.current_model_btn.setToolTip("")

        self.current_model_btn.setAccessibleName(self.current_model_btn.toolTip() or "选择模型")
        self._update_balance_display()
        self._update_settings_effort_btn()

    def _update_settings_effort_btn(self):
        """仅在启用分级思考时展示模型支持的强度。"""
        if not hasattr(self, "effort_btn"):
            return
        effort = ""
        values = []
        if self._current_model_name:
            caps = model_metadata.resolve_capabilities_for_model(
                self._current_model_name, self._current_provider_def_name()
            )
            if caps.get("supports_thinking") and caps.get("thinking_param") == "reasoning_effort":
                config = self._get_current_model_config()
                raw_effort = config.get("思考等级", "")
                if raw_effort and self._is_thinking_enabled(config.get("思考模式", True)):
                    values = caps.get("reasoning_effort_values") or []
                    effort = model_metadata.normalize_reasoning_effort(raw_effort, values)
        self.effort_btn.set_level(effort, values)
        self.effort_btn.setVisible(bool(effort))

    @staticmethod
    def _is_thinking_enabled(value) -> bool:
        """思考模式开关是否开启（兼容 bool 与字符串存储形态）"""
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() not in ("", "0", "false", "off", "no", "disabled")

    def _cycle_effort_level(self, _event=None):
        """点击思考强度胶囊 → 在模型支持的等级间循环轮换（low→medium→high→…→low）。

        轮换顺序取 models.dev 的 reasoning_effort_values（强度升序），
        新等级写入 model_overrides 持久化，下次请求自动生效。
        """
        if not self._current_model_name:
            return
        caps = model_metadata.resolve_capabilities_for_model(
            self._current_model_name, self._current_provider_def_name()
        )
        values = [str(v) for v in (caps.get("reasoning_effort_values") or [])]
        if not values:
            # 无等级可选值 → 无可轮换，忽略点击
            return
        config = self._get_current_model_config()
        current = str(config.get("思考等级", "") or "")
        lowers = [v.lower() for v in values]
        try:
            idx = lowers.index(current.lower())
        except ValueError:
            idx = (len(values) - 1) // 2  # 保存值无效 → 从中间等级开始轮换
        next_effort = values[(idx + 1) % len(values)]
        self._save_model_override("思考等级", next_effort)
        self._update_settings_effort_btn()
        logger.info(f"[EffortCycle] {self._current_model_name}: {current or '?'} -> {next_effort}")

    def _save_model_override(self, key: str, value):
        """写模型级参数覆盖（model_overrides[服务商名||模型名]），持久化保存。"""
        provider_name = self._valid_configs.get(self._current_provider_name, {}).get(
            "provider_name", self._current_provider_name
        )
        override_key = f"{provider_name}||{self._current_model_name}"
        model_overrides = copy.deepcopy(self.cfg.llm_model_overrides.value) or {}
        existing = model_overrides.get(override_key, {}).copy()
        existing[key] = value
        model_overrides[override_key] = existing
        self.cfg.set(self.cfg.llm_model_overrides, model_overrides, save=True)

    @staticmethod
    def _context_usage_revision(session):
        """只有同一份消息、检查点和 API 计量的后台结果才能落到圆环。"""
        return (
            id(session),
            getattr(session, "_messages_version", 0),
            id(getattr(session, "compaction_cache", None)),
            getattr(session, "last_api_prompt_tokens", 0),
            getattr(session, "last_api_message_count", 0),
            getattr(session, "last_api_prompt_from_usage", None),
        )

    def _schedule_live_context_usage(self):
        """按内容变化合并补刷，等待工具或审批时不轮询。"""
        sid = self.__dict__.get("_displayed_session_id")
        if not sid or self.__dict__.get("_ctx_live_scheduled") == sid:
            return
        if not self.__dict__.get("_is_streaming") or not self.__dict__.get("context_usage_ring"):
            return
        self._ctx_live_scheduled = sid

        def refresh():
            if self.__dict__.get("_ctx_live_scheduled") != sid:
                return
            self._ctx_live_scheduled = None
            if self.__dict__.get("_is_destroyed") or not self.__dict__.get("_is_streaming"):
                return
            if sid != self.__dict__.get("_displayed_session_id"):
                return
            if self.__dict__.get("_ctx_usage_inflight"):
                self._ctx_usage_pending = True
                return
            self._refresh_context_usage_indicator(force=True)

        QTimer.singleShot(1000, refresh)

    def _refresh_context_usage_indicator(self, force: bool = False):
        """刷新上下文使用环。

        性能：① 节流（流式/工具迭代期 2s，常态 0.5s）；② 快照计算后台化（A 优化）。
        get_context_usage_snapshot → project_for_ui（8 层 tier）+ 全量 token 估算，
        长会话实测单次 500ms+（watchdog 报告阻塞主线程）；现丢应用级共享线程池
        跑，结果经 _ctx_usage_ready 信号回主线程画圆环。
        单飞守卫：上一轮未返回时只置 pending，完成后自动补一轮最新值，防任务堆积。

        force=True 绕过节流：配置类变更（上下文长度、模型能力声明）必须立即落地，
        否则刚好落在上一轮 0.5s 窗口内的刷新会被静默丢弃，圆环停在旧预算。
        """
        import time

        if self.__dict__.get("_is_destroyed", False):
            return
        ring = getattr(self, "context_usage_ring", None)
        if not ring or self.session_manager is None:
            return
        session = self.session_manager.get_current_session()
        if session is None:
            return
        session_id = session.session_id
        previous = self.__dict__.get("_ctx_usage_session_id")
        # 新建会话没有实时 API 回调；在节流和单飞判断前就切换归属，避免重复清空新快照。
        self._ctx_usage_session_id = session_id
        if previous is not None and previous != session_id:
            if self.__dict__.get("_reload_ctx_inflight_sid") != session_id:
                self._reload_ctx_inflight_sid = None
            ring.set_usage(0, 0, 0)
            self._refresh_cache_stats()  # 不等快照返回，旧会话的水位和浮层立即失效
            self._ctx_usage_empty_retries = 0
            force = True

        now = time.monotonic()
        last = getattr(self, "_last_context_refresh_time", 0.0)
        display = display_state(getattr(self, "backend", None), session_id)
        streaming_busy = bool(getattr(self, "_is_streaming", False)) or (
            bool((display["engine"] or {}).get("is_streaming")) if "engine" in display else self._worker_actually_busy()
        )
        if not force and now - last < (2.0 if streaming_busy else 0.5):
            return
        self._last_context_refresh_time = now

        if getattr(self, "_ctx_usage_inflight", False):
            self._ctx_usage_pending = True
            if force:
                self._ctx_usage_gen += 1
            return

        self._ctx_usage_revision = self._context_usage_revision(session)
        self._ctx_usage_gen = getattr(self, "_ctx_usage_gen", 0) + 1
        self._ctx_usage_inflight = True
        _start_usage_snapshot(self, session, self._ctx_usage_gen, session_id)

    def _on_ctx_usage_ready(self, gen: int, session_id: str, snapshot, error: str):
        """快照后台计算落地：gen/会话过期丢弃 → 画圆环+卡片 token → pending 补一轮"""
        if getattr(self, "_is_destroyed", False):
            return
        self._ctx_usage_inflight = False
        session = self.session_manager.get_current_session() if self.session_manager is not None else None
        current = (
            session is not None
            and session.session_id == session_id
            and self._ctx_usage_revision == self._context_usage_revision(session)
        )
        if session is not None and not current:
            self._ctx_usage_pending = True
        elif error or not isinstance(snapshot, dict):
            if error:
                logger.debug(f"[CtxRing] 快照后台计算失败: {error}")
        elif not snapshot:
            # engine 未就绪（切到被回收的会话时 runner 尚未重建）：空快照不是 0 占用，
            # 不能画成 0%，补一轮等 bind_ui_session 建好引擎；限次防无限补刷。
            retries = int(self.__dict__.get("_ctx_usage_empty_retries", 0) or 0) + 1
            self._ctx_usage_empty_retries = retries
            if retries <= 3:
                self._ctx_usage_pending = True
        elif gen == getattr(self, "_ctx_usage_gen", 0) and session is not None:
            self._ctx_usage_empty_retries = 0
            ring = getattr(self, "context_usage_ring", None)
            if ring:
                ring.set_usage(
                    snapshot.get("percent", 0),
                    snapshot.get("used_tokens", 0),
                    snapshot.get("budget_tokens", 0),
                    snapshot.get("compaction", {}),
                    snapshot.get("normal_tokens", 0),
                    snapshot.get("compacted_tokens", 0),
                    breakdown=snapshot.get("breakdown", []),
                    pruned_tokens=snapshot.get("pruned_tokens", 0),
                )
                # 卡片底部 token 显示与上下文圆环同步（同一 used_tokens 托底值）
                # 🆕 isdeleted 防线：_current_assistant_card 可能已被 deleteLater 排队销毁
                # （如 send 失败回滚 / 会话切换），C++ 对象已失效时访问 set_meta_info 会抛
                # RuntimeError: wrapped C/C++ object ... has been deleted。
                # 页脚自行累计流式正文，只传输入基线，避免重复计入。
                used_for_display = snapshot.get("input_tokens", snapshot.get("used_tokens", 0))
                card = getattr(self, "_current_assistant_card", None)
                if card and not memory_governor._is_sip_deleted(card) and used_for_display > 0:
                    card.set_meta_info(
                        token_usage={"total": used_for_display, "live_limit": snapshot.get("budget_tokens")}
                    )
            self._refresh_cache_stats()
        # 历史卡片与圆环共用同一份计算。版本变化或引擎尚未就绪时，等待补算结果。
        if (
            current
            and self.__dict__.get("_reload_ctx_inflight_sid") == session_id
            and gen == self._ctx_usage_gen
            and (snapshot or not self.__dict__.get("_ctx_usage_pending"))
        ):
            self._on_reload_ctx_ready(self._reload_ctx_gen, session_id, snapshot, error)
        # 合并等待中的刷新，立即补算最新值。
        if getattr(self, "_ctx_usage_pending", False):
            self._ctx_usage_pending = False
            self._last_context_refresh_time = 0.0
            QTimer.singleShot(0, self._refresh_context_usage_indicator)

    def _update_balance_display(self):
        """更新余额显示（用量聚合 T6：请求委托 UsageService 全局单例）"""
        balance_display = getattr(self, "balance_display", None)
        if not balance_display:
            return

        # 获取当前选中的服务商配置
        # _current_provider_name 在「单服务商多配置」改造后是 config_id（UUID），
        # 真实的服务商类型名在 config["provider_name"] 里。BalanceDisplay 按
        # provider_name 做白名单判断，所以这里必须用 config["provider_name"]。
        config_id = getattr(self, "_current_provider_name", "")
        if not config_id:
            balance_display.clear()
            return

        config = self._valid_configs.get(config_id, {})
        provider_name = config.get("provider_name", "")

        balance_display.set_provider(provider_name, config_id)

        # 委托 UsageService：缓存命中直接广播，未命中单例后台抓取（全局 1 路）
        from ...dependencies import base_usage

        base_usage().request_balance(provider_name, config_id, config)

        # 同时刷新套餐用量显示
        self._refresh_coding_plan()

    def _refresh_coding_plan(self):
        """刷新套餐用量同心圆（5小时/每周/每月）— 用量聚合 T6。

        请求委托进程级单例 UsageService：全局缓存命中直接广播，未命中
        单例后台线程抓取后写缓存再广播；active key 由单例 QTimer 统一轮询
        （60s），N tab × 同 provider 只发 1 路请求。未注册该功能的服务商
        由服务 emit None，此处隐藏圆环。
        """
        ring = getattr(self, "coding_plan_ring", None)
        if not ring:
            return

        config_id = getattr(self, "_current_provider_name", "")
        if not config_id:
            ring.clear()
            self._coding_plan_hidden = True
            return

        config = self._valid_configs.get(config_id, {})
        provider_name = config.get("provider_name", "")

        if not provider_name:
            ring.clear()
            self._coding_plan_hidden = True
            return

        from ...dependencies import base_usage

        base_usage().request_coding_plan(provider_name, config_id, config)

    def _on_coding_plan_result(self, provider_name: str, config_id: str, result):
        """主线程接收套餐用量查询结果（UsageService 广播，全窗口共享）。

        竞态防护：结果可能属于切换前的 config_id，直接丢弃。
        """
        if getattr(self, "_is_destroyed", False):
            return
        # 防竞态：用户已切换服务商，丢弃过期结果
        if config_id != getattr(self, "_current_provider_name", ""):
            return

        ring = getattr(self, "coding_plan_ring", None)
        if not ring:
            return

        # 防刷屏：无数据广播（无 fetcher 的 provider 每次 request 同步 emit None）
        # 会打到所有窗口。_coding_plan_hidden 记录当前隐藏状态（__init__ 初始化），
        # 仅当圆环由显示转为隐藏时才打日志，已隐藏则静默返回。
        if not result:
            if self._coding_plan_hidden:
                return
            logger.debug("[CodingPlan] 无数据，隐藏圆环")
            ring.clear()
            self._coding_plan_hidden = True
            return
        rolling = result.get("rolling")
        weekly = result.get("weekly")
        monthly = result.get("monthly")
        if not rolling and not weekly and not monthly:
            if self._coding_plan_hidden:
                return
            logger.debug("[CodingPlan] 三层均为空，隐藏圆环")
            ring.clear()
            self._coding_plan_hidden = True
            return
        # ★ 去重：同 payload 短窗口（5s）内不重复打 INFO 日志，避免上游多次
        # request_coding_plan 缓存命中或 _update_balance_display 重复触发时刷屏。
        # UI 仍每次都 ring.set_usage() 更新（视觉无影响，仅压制重复 INFO）。
        sig = (str(rolling), str(weekly), str(monthly))
        last = getattr(self, "_coding_plan_last_log", None)
        if last is not None and time.monotonic() - last[0] < 5.0 and last[1] == sig:
            ring.set_usage(
                rolling=rolling,
                weekly=weekly,
                monthly=monthly,
            )
            self._coding_plan_hidden = False
            return
        logger.trace(f"[CodingPlan] 收到数据: rolling={rolling}, weekly={weekly}, monthly={monthly}")
        ring.set_usage(
            rolling=rolling,
            weekly=weekly,
            monthly=monthly,
        )
        self._coding_plan_hidden = False
        self._coding_plan_last_log = (time.monotonic(), sig)

        # 插件卡主题/字体刷新由 EV_THEME_CHANGED → UIPluginRegistry 全量派发承接（依赖 batched 无条件 publish，勿加 scope 过滤）

    def _apply_synced_model_selection(self):
        """刷新同步后的服务商配置，仅用全局默认值初始化尚无选择的窗口。"""
        if getattr(self, "_is_destroyed", False):
            return
        # 团队继承和启动时取得的默认模型也属于本窗口，即使用户从未手动选择。
        self._load_model_configs(force_global=not self._current_provider_name)
        # ★ 去重：上方 _load_model_configs 末尾已调 _update_model_selector_btn，
        # 再调一次会经 _update_balance_display → _refresh_coding_plan 重复触发
        # request_coding_plan（缓存命中立即 emit），造成 [CodingPlan] 日志刷屏。
        self._refresh_context_usage_indicator()

    def _on_providers_ready(self):
        """perf: (#6a) provider 就绪回调槽（主线程）：清挂起标记并补刷模型配置"""
        if getattr(self, "_is_destroyed", False):
            return
        if not self._model_configs_waiting_provider:
            return
        self._model_configs_waiting_provider = False
        # perf: (#6a-fix) 置放行标记：异常路径 is_ready 恒 False，
        # 不放行则门会再次 re-pend → 补刷永不执行
        self._model_configs_force_pass = True
        logger.debug("[_load_model_configs] provider 就绪补刷模型配置")
        self._load_model_configs()

    def _load_model_configs(self, force_global: bool = False):
        # 检查窗口是否仍然有效，防止在初始化期间窗口被关闭后继续执行
        if getattr(self, "_is_destroyed", False):
            return

        # perf: (#6a) provider 就绪门：未就绪时不再主线程硬等 ensure_loaded
        # （wait 60s 冻结风险），挂回调 + 5s 兜底双保险，就绪后补刷
        from ...dependencies import provider_catalog

        if self._model_configs_force_pass:
            # perf: (#6a-fix) 补刷触发路径放行：fire/兜底已消费 pending，本次
            # 必须完整执行（异常路径 is_ready 恒 False，否则 re-pend 死循环）；
            # 用完即清，不影响后续普通调用（如手动选型）
            self._model_configs_force_pass = False
        elif not self._model_configs_waiting_provider and not provider_catalog.is_ready():
            self._model_configs_waiting_provider = True
            logger.debug("[_load_model_configs] provider 未就绪，挂回调补刷")
            QTimer.singleShot(5000, self._on_providers_ready)
            return
        self._model_configs_waiting_provider = False

        # 保存当前窗口的实例级选择状态（多窗口隔离的关键：优先保持自身选择）
        old_provider = self._current_provider_name
        old_model = self._current_model_name
        # 旧快照的完整配置：旧 id 消失时用它按服务商身份找回新 id（见下方漂移治愈）
        old_provider_info = dict(self._valid_configs.get(old_provider, {}) or {}) if old_provider else {}

        self._valid_configs.clear()

        from ...dependencies import model_selection

        self._valid_configs.update(model_selection.provider_configs(self.cfg.llm_saved_providers.value or {}))

        # 恢复或设置当前选中的服务商和模型
        # 优先级：窗口自身选择 > 全局默认 > 列表第一个
        # 关键修复：多窗口场景下，不应让全局配置覆盖窗口自己的选择
        if old_provider and old_provider in self._valid_configs and not force_global:
            # 优先保持当前窗口已有的选择（多窗口独立）
            self._current_provider_name = old_provider
            # 模型名缺失时用该服务商当前配置补全（一次性）。否则窗口会长期
            # 以空模型名运行，请求时回落到全局「模型名称」——其他标签页改
            # 模型时，本窗口实际使用的模型跟着变（团队窗口串味路径）。
            self._current_model_name = old_model or self._valid_configs.get(old_provider, {}).get("模型名称", "")
        else:
            # 当前选择无效：可能是服务商被删除，也可能是 config_id 漂移
            # 已锚定的窗口不再跟随全局 SelectedModel（实时值 = 最近一次在任意
            # 标签页选中的模型）；首次解析用建窗时刻快照；force_global（云端
            # 同步）仍按实时全局，与既有语义一致。
            if force_global:
                saved_model = self.cfg.llm_selected_model.value
            elif getattr(self, "_model_selection_anchored", False):
                saved_model = ""
            else:
                saved_model = str(getattr(self, "_model_selection_anchor", ("", {}))[0] or "")
            drifted = "" if force_global else self._resolve_drifted_provider_config(old_provider_info)
            keep_old_selection = False
            if old_provider and not force_global and not self._valid_configs:
                # 配置视图尚未就绪（窗口初始化期收到其他标签页的配置广播）：
                # 保留本窗口已确定的选择，绝不回退到全局 SelectedModel ——
                # 那是「其他标签页最后使用的模型」，回退会把本窗口串成别人的
                # 选择，且此后因 old_provider 恢复有效而永久固化。
                self._current_provider_name = old_provider
                self._current_model_name = old_model
                keep_old_selection = True
            elif drifted:
                # id 漂移治愈：改 API_KEY（hash id 变）、密钥解锁后的配置迁移、云同步
                # 重写条目都会换 id，但服务商还是同一个 → 跟随新 id 并保留原模型，
                # 否则整窗回退到列表第一项（用户看到“模型被重置”）。
                self._current_provider_name = drifted
                logger.info(
                    f"[_load_model_configs] config_id 漂移治愈: {old_provider!r} → {drifted!r}"
                    f"（provider={old_provider_info.get('provider_name', '')!r}, model={old_model!r}）"
                )
            elif saved_model and saved_model in self._valid_configs:
                self._current_provider_name = saved_model
            else:
                self._current_provider_name = provider_profiles.chat_fallback_candidate(self._valid_configs)

            # 回退时从配置中获取默认模型名称
            if keep_old_selection:
                pass
            elif self._current_provider_name:
                if drifted:
                    # 漂移治愈：保留用户原模型；旧模型名为空时用配置默认值
                    self._current_model_name = old_model or self._valid_configs.get(drifted, {}).get("模型名称", "")
                else:
                    provider_config = self._valid_configs.get(self._current_provider_name, {})
                    self._current_model_name = provider_config.get("模型名称", "")
            else:
                self._current_model_name = ""

        # 诊断：重载改写选择的唯一出口。正常保留路径 old == new，只有回退/
        # 漂移治愈/全局跟随会变化；复发时据此定位是哪个窗口、哪条路径。
        if (old_provider or "", old_model or "") != (self._current_provider_name or "", self._current_model_name or ""):
            logger.info(
                f"[_load_model_configs] 模型选择变更 win={self.__dict__.get('_window_id', '?')!r} "
                f"{(old_provider, old_model)!r} -> {(self._current_provider_name, self._current_model_name)!r} "
                f"force_global={force_global}"
            )
        # 本窗口已解析出选择 → 锚定：后续广播重载不再跟随全局 SelectedModel
        if self._current_provider_name:
            self._model_selection_anchored = True

        self._update_model_selector_btn()
        self._refresh_context_usage_indicator()
        # 启动恢复历史会话早于本方法：暂存的历史模型在配置就绪后补应用
        # （否则 _valid_configs 为空时无法解析 → 静默不切换）。
        if self._pending_model_restore:
            _pending = self._pending_model_restore
            self._pending_model_restore = None
            # 配置就绪前用户已手动选过模型 → 以用户选择为准，丢弃待补
            if not getattr(self, "_user_manually_selected_model", False):
                self._follow_session_model(
                    [
                        {
                            "role": "assistant",
                            "model_name": _pending[0],
                            "provider_name": _pending[1],
                            "config_id": _pending[2],
                        }
                    ]
                )

        # 首次加载和供应商变更都可能延后到浮层打开之后，在数据就绪时统一刷新。
        if self._model_selector_visible():
            self._load_model_selector_to_card()

    def _load_agent_list(self):
        """引擎就绪后同步当前角色。团队恢复早于引擎时仍应优先采用成员角色。"""
        if getattr(self, "_is_destroyed", False) or not self.backend.agent_manager:
            return
        team_agent = getattr(self, "_team_agent_name", "") or ""
        self._current_agent = team_agent or getattr(self, "_current_agent", "build")
        self.backend.set_current_agent(self._current_agent)

    def _apply_pending_agent_switch(self):
        """批4 4-0a：ChatEngine 就绪后补执行暂存的智能体切换（O8 队列任务体）"""
        pending = getattr(self, "_pending_agent_switch", None)
        if not pending:
            return
        self._pending_agent_switch = None
        self._on_agent_changed(pending)

    def _on_agent_changed(self, agent_name: str, skip_welcome: bool = False, defer: bool = True):
        """智能体切换处理

        Args:
            agent_name: 目标智能体名
            skip_welcome: True 时跳过欢迎卡片重建（批量解散场景：窗口即将
                关闭，重建 QWebEngineView 100-500ms/窗口纯属浪费）。
            defer: 引擎未就绪时是否暂存到窗口级 _pending_agent_switch。窗口级
                暂存只服务用户默认智能体；团队会话角色是会话级的，传 False，
                否则残留的团队角色会在切回普通会话时把会话角色重新翻回团队角色。
        """
        if getattr(self, "_is_destroyed", False):
            return
        if not agent_name:
            return
        if not self.backend.engine_state:
            # 批4 4-0a：引擎未就绪（ChatEngine 延迟创建中）不再静默丢弃切换，
            # 暂存后由队列 apply_pending_agent 任务在 create_engines(N18) 完成
            # 后补执行（保序对 O8：create_engines → apply_pending_agent）。
            if defer:
                self._pending_agent_switch = agent_name
            return

        logger.info(f"[_on_agent_changed] Switching from {self._current_agent} to {agent_name}")

        self._pending_agent_switch = None
        same_agent = self._current_agent == agent_name
        self._current_agent = agent_name
        self.backend.switch_agent(agent_name)
        # 启动时引擎就绪后会补发当前助手。原生首页与助手内容无关，避免销毁再绘制造成闪烁。
        footer = self.__dict__.get("_welcome_footer")
        if same_agent and footer is not None and footer.showing_home:
            return
        # 🛡️ 失效欢迎卡片缓存：卡片内容依赖 _current_agent（智能体名称/描述）。
        # 切换智能体不影响当前会话消息，但若欢迎卡片正在显示需重建。
        self._invalidate_welcome_card()
        if self._displayed_session_id is None and not skip_welcome:
            # 当前正显示欢迎卡片（空会话），立即重建
            self._show_initial_welcome()
