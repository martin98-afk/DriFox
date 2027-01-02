"""团队加入、成员状态、内部消息和历史团队恢复。"""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import QTimer

from ... import window_registry
from ...dependencies import base_settings, command_parser, engine_messages, history_edits
from ...qt.info_bar import InfoBar
from ...session_client import session_ids
from ...utils.appearance import get_font_family_css
from ...utils.design_tokens import Colors, font_size_css
from ..tab_manager_window import TabManagerWindow
from .message_batches_mixin import MessageBatchMixin
from .session_support import _bottom_notice, _edit_session, _mw_attr
from .team_state import (
    _member_mail_context,
    _release_team_mail,
    _remaining_team_mail,
    _mw_member_id_from_mailbox_path,
    _mw_team_current_session_id,
    _mw_team_injected_list,
    _mw_team_is_bound_member,
    _mw_team_known_ids,
    _mw_team_member_id,
    _mw_team_member_ids,
    _mw_team_runtime,
)
from .window_host import ConversationHost


def _team_entry_target(members, leader, *, target_agent="", target_window_id="", exclude=""):
    """同一 run 的成员中选择视角：显式身份优先，随后现任队长，再取幸存成员。"""
    rows = [m for m in members if isinstance(m, dict) and m.get("window_id") and m["window_id"] != exclude]
    if target_window_id:
        for m in rows:
            if m["window_id"] == target_window_id:
                return str(m["window_id"])
    elif target_agent:
        for m in rows:
            if m.get("agent_name") == target_agent:
                return str(m["window_id"])
    if any(m["window_id"] == leader for m in rows):
        return str(leader)
    return str(rows[0]["window_id"]) if rows else ""


def _set_window_titles(widget, title: str) -> None:
    try:
        dialog = widget.window()
        if dialog is not widget:
            dialog.setWindowTitle(title)
    except (AttributeError, RuntimeError):
        pass
    try:
        widget.setWindowTitle(title)
    except (AttributeError, RuntimeError):
        pass


class TeamConversationMixin(ConversationHost):
    def _handle_team_command(self, args: str):
        """处理 /team 命令：团队管理与协作

        用法:
          /team                       显示帮助
          /team --join=<agent>        加入团队，指定角色智能体
          /team --join                弹出子智能体选择列表
          /team --leave               离开团队
          /team --save=<name>         保存当前窗口的 agent 列表为命名模板
          /team --load=<name>         一键应用模板（重新分配所有活跃窗口的身份）
          /team --load                显示所有可用模板
          /team --delete=<name>       删除模板（不指定名称时列出可用模板）
          /team --create=<描述>       走 PROMPT 注入（prompt_sections 自动匹配，无需 Python handler）
        """
        import re

        args = args.strip()

        if not args:
            _bottom_notice(
                self,
                InfoBar.info,
                "团队命令",
                "选角色  /team --join\n"
                "加入  /team --join=build\n"
                "离开  /team --leave\n"
                "模板列表  /team --load\n"
                "加载  /team --load=名称\n"
                "保存  /team --save=名称\n"
                "删除  /team --delete=名称\n"
                "生成  /team --create=描述",
                duration=6000,
            )
            return

        # ── --join / --join=xxx ──
        if args.startswith("--join"):
            m = re.match(r"^--join(?:=(.*))?$", args)
            if m:
                agent_name = (m.group(1) or "").strip()
                self._handle_team_join(agent_name)
            else:
                _bottom_notice(
                    self, InfoBar.warning, "格式错误", "用法: /team --join=<agent> 或 /team --join", duration=3000
                )
            return

        # ── --leave ──
        if args == "--leave":
            self._handle_team_leave()
            return

        # ── --save=<name> ──
        if args.startswith("--save"):
            m = re.match(r"^--save=(\S+)\s*$", args)
            if m:
                self._handle_team_save(m.group(1))
            else:
                _bottom_notice(self, InfoBar.warning, "格式错误", "用法: /team --save=<name>", duration=3000)
            return

        # ── --load=<name> / --load ──
        if args.startswith("--load"):
            m = re.match(r"^--load=(\S+)\s*$", args)
            if m:
                self._handle_team_load(m.group(1))
            else:
                # --load 或 --load= 不指定名称 → 显示可用模板列表
                self._handle_team_templates()
            return

        # ── --delete=<name> / --delete ──
        if args.startswith("--delete"):
            m = re.match(r"^--delete=(\S+)\s*$", args)
            if m:
                self._handle_team_delete(m.group(1))
            else:
                # --delete 或 --delete= 不指定名称 → 显示可用模板列表
                self._handle_team_templates()
            return

        # --create=<描述>：无 Python handler → 抛 CommandNeedDegrade 降级到
        # prompt 注入（_execute_command 捕获后 select_prompt 按 --create= 参数
        # 匹配 `<!-- section:create -->` 段，AI 自动生成团队模板）。
        if args.startswith("--create"):
            raise command_parser.CommandNeedDegrade("team", args)

        _bottom_notice(self, InfoBar.warning, "未知参数", f"未知的 team 参数: {args}", duration=3000)

    # ── 团队操作 ─────────────────────────────────────

    def _handle_team_join(self, agent_name: str):
        """加入团队：--join=<agent> 直接指定，--join 由命令卡片枚举选择"""
        agent_mgr = self.backend.agent_manager
        if not agent_mgr:
            _bottom_notice(self, InfoBar.error, "未就绪", "智能体管理器未初始化")
            return

        if not agent_name:
            _bottom_notice(self, InfoBar.warning, "未指定角色", "请使用 --join=<agent> 指定子代理角色", duration=3000)
            return

        # 验证 agent 存在
        self._do_join_team(agent_name)

    def _do_join_team(self, agent_name: str):
        """实际执行加入团队（会话化：当前会话作为成员加入，成员身份 = session_id）"""
        agent_mgr = self.backend.agent_manager
        if not agent_mgr:
            return
        available_names = [a.name for a in agent_mgr.list_agents(include_hidden=False) if a.mode in ("subagent", "all")]
        if agent_name not in available_names:
            _bottom_notice(
                self,
                InfoBar.warning,
                "未知智能体",
                f"未找到: {agent_name}\n可用: {', '.join(available_names)}",
                duration=5000,
            )
            return

        # 切换智能体 + 注入 agent 工具权限(与 agent 命令路径一致)
        self._on_agent_changed(agent_name)
        self._apply_agent_command_permissions(agent_name)
        tm = self._get_team_manager()
        # 🆕 项目隔离：按当前标签页所属项目解析团队运行——同项目复用同一
        # run，项目尚无团队（无成员归属的 run）时新建一个空团队运行。
        project = str(self.__dict__.get("_current_project") or "")
        # 临时对话页的工作目录是 tmp-sessions/{window_id}，不能写进团队级
        # workdir（会污染整个团队的统一工作树）。
        join_workdir = "" if self.__dict__.get("_is_temp_scope", False) else (self._resolve_project_workdir() or "")
        run_id = tm.resolve_run_id_for_project(project, join_workdir)
        if not run_id:
            run_id = tm.get_team_run_id()
        self._team_run_id = run_id
        # 🛡️ M1'：按 run_id 粒度读模板名，多团队并存下不再被顶层 template
        # 单槽的最新一次写入覆盖（A 团队成员 /team --join 时不会拿到
        # B 团队的模板名）。未命中时用项目名兜底（新建团队槽 name=项目名），
        # 再退 "default" 兼容老数据。
        self._team_name = (tm.get_template_for_run_id(run_id) or {}).get("name") or project or "default"
        # 🛡️ M1：手动 join 路径也透传 run_id / team_label 到 TeamManager，
        # 让成员记录带上团队归属（多团队分组、跨团队拦截的前置条件）。
        team_label = tm.get_team_label_by_run(run_id)
        if not team_label or team_label == run_id:
            team_label = self._team_name
        # 🛡️ B1：self._team_agent_name 必须与 agent_name 同步（界面投影）
        self._team_agent_name = agent_name

        # 会话级团队身份：写当前绑定会话 metadata + 落库（切回/重载仍识别成员身份）
        session = None
        try:
            session = self.session_manager.get_current_session() if self.session_manager else None
        except Exception:  # noqa: BLE001
            session = None
        member_id = _mw_team_member_id(self)
        if session is not None:
            try:
                from ...dependencies import tools_team_members

                tools_team_members.set_session_team_meta(session, run_id=run_id, name=team_label, agent=agent_name)
                self._persist_session_team_meta(session, run_id=run_id, team_name=team_label, agent_name=agent_name)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[_do_join_team] 写入会话团队身份失败: {e}")

        tm.join_team(
            window_id=member_id,
            agent_name=agent_name,
            run_id=run_id,
            team_label=team_label,
        )
        # 应用团队级统一项目（若已设置）：手动加入团队后与团队共享同一项目。
        team_project = ""
        join_run_id = getattr(self, "_team_run_id", "") or ""
        join_team_name = getattr(self, "_team_name", "") or tm.DEFAULT_TEAM
        if join_run_id:
            team_project = tm.get_project_for_run_id(join_run_id, team_name=join_team_name)
        if not team_project:
            team_project = tm.get_team_project(team_name=join_team_name)
        if team_project:
            self._apply_team_project(team_project)
        # 应用团队级统一工作目录/工作树（若已设置）：与团队共享同一工作树
        if join_run_id:
            team_workdir = tm.get_team_workdir(join_run_id, team_name=join_team_name)
        else:
            team_workdir = tm.get_team_workdir(team_name=join_team_name)
        if team_workdir:
            self._apply_team_workdir(team_workdir)
        self._refresh_team_ui(agent_name)

        # 同步活跃会话集合（触发失效成员清理）
        self._sync_active_windows_to_team_manager()

        # 🛡️ 团队 hook 补注入：手动 /team --join 不新建会话，SessionStart 不再
        # 触发，团队三 hook 挂在 SessionStart 的 #team_member matcher 下会缺失。
        self._ensure_team_session_start_hooks()

        _bottom_notice(
            self, InfoBar.success, "已加入团队", f"你现在是 {agent_name}，可以接收队友派发的任务。", duration=4000
        )

    def _handle_team_leave(self, silent: bool = False, batch_disband: bool = False):
        """离开团队（会话化：当前会话解绑成员身份，会话本身保留为普通对话）。

        Args:
            silent: True 时跳过 InfoBar 提示（批量解散场景）。
            batch_disband: True 时跳过逐步全局同步（解散循环结束后统一同步）。
        """
        # 仅脏会话需要先提交压缩状态、用量和最新消息。等待旧写入结束，避免异步快照在离队后恢复团队身份。
        self._auto_save_current_session(flush_mode="sync")
        tm = self._get_team_manager()
        member_id = _mw_team_member_id(self)
        # 工具 leave 可能已从成员表摘除自身；离队前窗口投影仍持有原 run。
        leaving_run = str(_mw_attr(self, "_team_run_id", "") or "")
        if not leaving_run and not batch_disband:
            try:
                leaving_run = str(tm.get_member_run_id(member_id) or "")
            except Exception:
                pass
        session = None
        try:
            session = self.session_manager.get_current_session() if self.session_manager else None
        except Exception:  # noqa: BLE001
            session = None
        # 清会话 metadata 团队身份并落库（避免切回/重载又被当团队成员）
        self._clear_session_team_identity(member_id, session=session)
        _mw_attr(self, "_team_mail_errors", set()).discard(member_id)

        tm.leave_team(member_id, save_now=not batch_disband)
        self._tool_permission_controller.restore_user()

        # 2) 清除窗口投影团队标记后刷新 UI
        self._team_agent_name = ""
        self._team_name = ""
        self._team_run_id = ""
        self._refresh_team_ui(is_team=False)
        if session is not None:
            self.title_edit.setText(self._get_session_display_title(session))
            self._sync_dialog_title()

        # 3) 同步活跃会话集合（触发失效成员清理）
        if not batch_disband:
            self._sync_active_windows_to_team_manager()

        # 4) 批量解散由窗口在全部身份落库后统一重建监听和侧栏。
        if not batch_disband:
            self._notify_history_data_changed()

        # 5) 还原智能体身份到系统 hook 设定
        try:
            default_agent = base_settings().llm_primary_agent.value or "build"
            if not self.backend.get_agent(default_agent):
                agents = self.backend.get_primary_agents()
                default_agent = agents[0].name if agents else "build"
            self._on_agent_changed(default_agent, skip_welcome=batch_disband)
        except Exception:
            logger.exception("[_handle_team_leave] 切换默认智能体失败")

        # 6) 恢复模型选择按钮的 tooltip（离开团队后不再显示 agent 信息）
        self._update_model_selector_btn()
        # 7) 立即刷新共享团队抽屉（批量解散/事件未及主线程时也保证 UI 同步收掉）
        try:
            host = TabManagerWindow.get_instance()
            if host is not None and host.get_current_window() is self:
                host._sync_team_tray()
        except Exception:  # noqa: BLE001
            pass

        # 离队只改变成员身份，不消灭团队。若当前成员是前台视角，
        # 切换到原 run 的现任队长（或任一幸存成员），而不是旧会话/其他团队。
        # 批量解散、后台离队以及已经在途的用户主动导航均不得触发此跳转。
        target = ""
        if leaving_run and not batch_disband:
            try:
                host = TabManagerWindow.get_instance()
                if (
                    host is not None
                    and host.get_current_window() is self
                    and host._current_view_session_id() == member_id
                    and not self.__dict__.get("_history_activation_pending")
                    and not self.__dict__.get("_pending_history_load")
                ):
                    target = _team_entry_target(
                        tm.get_members(run_id=leaving_run),
                        tm.get_leader_window_id(run_id=leaving_run),
                        exclude=member_id,
                    )
                    if target:
                        host._request_history_activation(target, member=True)
            except Exception:
                logger.exception("[TeamLeave] 切换到剩余成员失败")
                target = ""
        if not silent:
            message = "离队会话已保存，正在切换到其他团队成员" if target else "当前会话已恢复为普通对话"
            _bottom_notice(self, InfoBar.info, "已离开团队", message, duration=3000)

    # ── 团队模板（save / load / list / delete）────────

    def _handle_team_save(self, name: str):
        """保存当前团队成员的 agent 角色列表为命名模板到 user-custom 插件（会话化）。

        团队会话：取当前 run 的 TeamManager 成员角色（去重）；非团队会话：
        取当前会话绑定的 agent（若有）。
        """
        from ...dependencies import templates as _templates_service
        from ...dependencies import tools_template_types

        tm_mgr = self._get_team_manager()
        source_run = getattr(self, "_team_run_id", "") or ""
        if not source_run:
            sid = _mw_team_current_session_id(self)
            if sid:
                try:
                    if tm_mgr.is_team_member(sid):
                        source_run = tm_mgr.get_member_run_id(sid) or ""
                except Exception:
                    source_run = ""
        seen: set = set()
        agent_names: List[str] = []
        active_count = 0
        if source_run:
            try:
                for m in tm_mgr.get_members(run_id=source_run) or []:
                    agent = str(m.get("agent_name") or "").strip()
                    if not agent:
                        continue
                    active_count += 1
                    if agent in seen:
                        continue
                    seen.add(agent)
                    agent_names.append(agent)
            except Exception:
                pass
        if not agent_names:
            try:
                cur_agent = str(getattr(self, "_current_agent", "") or "").strip()
            except Exception:
                cur_agent = ""
            if cur_agent:
                agent_names.append(cur_agent)
                active_count = 1

        if not agent_names:
            _bottom_notice(
                self,
                InfoBar.warning,
                "无法保存",
                "当前团队成员为空。请先 /team --load=<模板> 或 /team --join=<agent>",
                duration=4000,
            )
            return
        # 角色描述复用：若当前团队已加载过模板（/team --load），该模板 agents 中
        # 带有的角色描述可直接复用到保存的模板；手动加入的成员无描述则保持旧格式（兼容）
        # 🛡️ M1'：按当前 run_id 读模板，避免多团队并存下顶层 template 单槽
        # 覆盖导致角色描述取错（/team --save 时混进其他团队的描述）。
        role_descs = {}
        try:
            _tm_mgr = self._get_team_manager()
            _tpl_run_id = source_run or _tm_mgr.get_team_run_id()
            _tpl = _tm_mgr.get_template_for_run_id(_tpl_run_id)
            for item in (_tpl or {}).get("agents") or []:
                if isinstance(item, dict) and item.get("agent_name"):
                    desc = str(item.get("description") or "").strip()
                    if desc:
                        role_descs[item["agent_name"]] = desc
        except Exception:
            role_descs = {}
        template = tools_template_types.Template(
            schema_version=1,
            template_name=name,
            description=f"由 {active_count} 个活跃窗口保存（去重 {len(agent_names)} 个角色）",
            agents=[
                tools_template_types.TemplateAgent(agent_name=a, description=role_descs.get(a, "")) for a in agent_names
            ],
        )

        try:
            tm = _templates_service()
            path = tm.save(template)
            _bottom_notice(
                self,
                InfoBar.success,
                "模板已保存",
                f"  名称: {name}\n  角色: {', '.join(agent_names)}\n  路径: {path}",
                duration=5000,
            )
        except tools_template_types.TemplateError as e:
            _bottom_notice(self, InfoBar.error, "保存失败", str(e), duration=5000)
        except Exception as e:  # noqa: BLE001
            _bottom_notice(self, InfoBar.error, "保存失败", f"未预期错误: {e}", duration=5000)

    def _handle_team_load(self, name: str, *, confirmed_roles: tuple[str, ...] | None = None):
        """命令入口自行确认。团队面板已展示成员，须核对确认时的角色，避免模板热更新后误建。"""
        from ...dependencies import templates as _templates_service
        from ...dependencies import tools_template_types

        try:
            tm = _templates_service()
            template = tm.load(name)
        except tools_template_types.TemplateError as e:
            _bottom_notice(self, InfoBar.error, "加载失败", str(e), duration=5000)
            return

        # 校验 agent_name 在系统中存在
        agent_mgr = self.backend.agent_manager
        if not agent_mgr:
            _bottom_notice(self, InfoBar.error, "未就绪", "智能体管理器未初始化", duration=3000)
            return
        available_names = [a.name for a in agent_mgr.list_agents(include_hidden=False) if a.mode in ("subagent", "all")]
        missing = template.validate_agent_names(available_names)
        if missing:
            # 🆕 缺失角色不再弹 InfoBar 报错 → 抛 CommandNeedDegrade 降级到
            # prompt 注入补全流程：由 _execute_command 捕获后 select_prompt 按
            # --load= 参数匹配 `<!-- section:load_missing -->` 段（详见
            # `plugins/system-commands/commands/team.md`），AI 走补全流程。

            raise command_parser.CommandNeedDegrade("team", f"--load={name} 缺失角色: {', '.join(missing)}")

        agents_needed = [a.agent_name for a in template.agents]
        needed_count = len(agents_needed)

        if confirmed_roles is not None:
            if tuple(agents_needed) != confirmed_roles:
                raise ValueError("团队成员已变更，请重新选择团队。")
        else:
            from ..common_dialogs import ConfirmDialog

            _confirmed: list[bool] = [False]

            def _on_load_confirm():
                _confirmed[0] = True

            # 角色列表拼接展示（agent_name 为短英文名，单行拼接避免逐行列表超出弹框固定高度）
            role_names = "、".join(a.agent_name for a in template.agents)
            _dialog = ConfirmDialog(
                title="加载团队模板",
                content=(
                    f"确定要加载模板「{name}」吗？\n"
                    f"将新建 {needed_count} 个成员会话并加入团队，当前对话不会被修改或移动。\n\n"
                    f"将加载角色：{role_names}"
                ),
                confirm_text="确认",
                cancel_text="取消",
                # parent 取顶层主窗口（Tab 模式下为 TabManagerWindow），而非 self 这个
                # 嵌入 QStackedWidget 的子 widget——MaskDialogBase 用 parent 尺寸铺遮罩，
                # 传子 widget 会导致遮罩只覆盖聊天区、弹窗层级/定位异常。
                parent=self.window(),
            )
            _dialog.confirmed.connect(_on_load_confirm)
            _dialog.exec_()
            if not _confirmed[0]:
                return

        # 方案 A：开始一次团队运行（force=True 强制生成新 run_id），
        # 每次新建团队对话都是独立运行，不复用旧 run_id，与一键恢复路径
        # force=True 语义对齐；本次模板加载的所有新窗口共享同一 run_id，
        # 团队会话自动保存时落库。
        # 🛡️ M1：捕获返回值 new_run_id，批量透传给后续 _spawn_team_members，
        # 保证一次 /team --load 创建的所有成员共享同一团队归属（多团队分组）。
        # 🛡️ M1'：必须在 set_template_for_run_id 之前——后者按 run_id 粒度
        # 写入 templates_by_run_id[run_id]，需要先有 run_id。
        tm_mgr = self._get_team_manager()
        new_run_id = tm_mgr.start_team_run(force=True)
        # 记录团队模板上下文（供 SessionStart hook 注入团队描述 + 各成员角色描述）
        # 🛡️ M1'：按 run_id 粒度写入 templates_by_run_id[run_id]，避免
        # 多次 /team --load=不同模板 时顶层 template 单槽互相覆盖（A 团队
        # 成员窗口 _team_name 变成 B 的模板名）。
        tm_mgr.set_template_for_run_id(
            {
                "name": template.template_name,
                "description": template.description,
                "agents": [{"agent_name": a.agent_name, "description": a.description} for a in template.agents],
            },
            run_id=new_run_id,
        )

        # 🐛 构建团队默认项目继承：团队级项目是持久化的（team.json 顶层，
        # 任一成员切项目即写入）。若不在此重置，新团队会沿用上次构建残留的
        # 旧项目，而不是继承「执行本次 /team --load 的那个标签页」的项目。
        # 修复：开新团队时无条件把团队级项目重置为源标签页当前项目，使本次
        # 所有新成员窗口（_spawn_team_member_window）在 _apply_team_project
        # 时共享同一项目。
        src_project = self.__dict__.get("_current_project") or ""
        if src_project:
            # #5a-fix Plan C：按 run_id 粒度重置本次新团队的项目，避免与之前
            # 团队残留的 DEFAULT_TEAM.project 互相覆盖（bug：之前团队框
            # header icon 被新团队项目覆盖）
            tm_mgr.set_project_for_run_id(src_project, new_run_id)

        # 🐛 构建团队默认工作目录继承：团队 workdir 与团队级项目同理按 run_id
        # 粒度存储（workdirs_by_run_id[run_id]，与 projects_by_run_id 平级），
        # 若不在此重置，新团队会沿用上次构建残留的旧工作目录，导致新成员窗口
        # 左上角分支标签显示旧工作目录（其他项目/worktree）的分支，而非当前
        # 团队项目。修复：开新团队时把本次 run_id 的团队工作目录重置为源标签页
        # 当前工作目录，使本次所有新成员窗口在 _apply_team_workdir 时共享同一
        # 工作树。带 run_id 写入后不再污染顶层/其他 run_id 槽位。
        # 临时对话页的工作目录是 tmp-sessions/{window_id}，不能写进团队级
        # workdir（会污染整个团队的统一工作树）；与 _do_join_team 同款守卫。
        src_workdir = "" if self.__dict__.get("_is_temp_scope", False) else (self._resolve_project_workdir() or "")
        tm_mgr.set_team_workdir(src_workdir, run_id=new_run_id)

        # 为模板的每个角色新建一个全新空白窗口（复用公共创建链路：
        # 会话创建时同步登记成员身份）。
        # 注意：这是"开新团队"路径，run_id 已在上方 force 生成，
        # _spawn_team_member_window 内部 get_team_run_id() 取到的即新 run_id。
        # 🛡️ M1：透传 run_id + 模板名作为 team_label（多团队并存时按 label
        # 分组展示）；team_label 优先用 template.template_name，无则回退
        # 当前 TeamManager 推断值（get_team_label 会取 template["name"]）。
        team_label = template.template_name or tm_mgr.get_team_label()
        created = self._spawn_team_members(
            agents_needed,
            run_id=new_run_id,
            team_label=team_label,
            keep_current_active=confirmed_roles is not None,
            origin_session=_mw_team_current_session_id(self),
        )
        if confirmed_roles is not None:
            return new_run_id, created

    def _apply_model_selection_to_window(self, win, model_name: str = "", provider_name: str = "", config_id: str = ""):
        """把模型选择应用到团队新窗口（构建继承 / 恢复还原）。

        - model_name 非空（团队恢复路径）：按成员历史会话消息还原其最后
          使用的模型——匹配优先级：config_id 直查（最精确）→ provider_name
          （display_name / provider_name / name 字段比对）→ 遍历 _valid_configs
          按模型名唯一匹配（多匹配不明确则跳过）；
        - model_name 空（团队构建路径）：继承构建者标签页（self）当前选中的
          模型，保证模板各角色默认与发起构建的标签页一致。

        同时把构建者（self）的 _valid_configs / _display_to_config_id 配置
        视图复制给新窗口：新窗口 _load_model_configs 异步（1500ms）完成前
        即可完成匹配与按钮渲染；异步加载 force_global=False 保留窗口已有
        选择（old_provider 分支），不会覆盖此处设置。
        """
        try:
            if not getattr(win, "_is_destroyed", False) and self._valid_configs:
                win._valid_configs = dict(self._valid_configs)
                win._display_to_config_id = dict(getattr(self, "_display_to_config_id", {}))

            def _inherit_builder_selection():
                """回退/构建路径：继承构建者标签页当前选中的模型

                模型名必须落成具体值：空模型名会让窗口长期以「跟随全局配置
                模型名称」的方式运行，其他标签页改模型时本窗口实际请求模型
                跟着变（团队成员窗口复现路径）。构建者字段为空时从其配置视图
                取该服务商的「模型名称」补全。
                """
                if getattr(self, "_current_provider_name", ""):
                    win._current_provider_name = self._current_provider_name
                    _model = getattr(self, "_current_model_name", "") or ""
                    if not _model:
                        _model = (self._valid_configs.get(self._current_provider_name, {}) or {}).get("模型名称", "")
                    win._current_model_name = _model
                    win._user_manually_selected_model = getattr(self, "_user_manually_selected_model", False)

            if model_name:
                valid = getattr(win, "_valid_configs", {}) or {}
                resolved = ""
                # 0) config_id 直查：消息元数据里最精确的键（服务商改名/换配置都不失效）
                if config_id and config_id in valid:
                    resolved = config_id
                # 1) provider_name 优先：display_name 反查 / config_id 直通
                if not resolved and provider_name:
                    cid = getattr(win, "_display_to_config_id", {}).get(provider_name, provider_name)
                    if cid in valid:
                        resolved = cid
                    if not resolved:
                        # 1b) 遍历比对 provider_name / name / display_name 字段。
                        #     _display_to_config_id 只在模型选择卡片打开时构建，
                        #     团队恢复时通常为空，不能只依赖该映射（否则 provider
                        #     匹配必然失败，全团队回退到构建者模型）。
                        for _cid, info in valid.items():
                            if provider_name in (
                                info.get("provider_name"),
                                info.get("name"),
                                info.get("display_name"),
                            ):
                                if resolved:
                                    resolved = ""  # 多匹配不明确，跳过
                                    break
                                resolved = _cid
                # 2) 兜底：遍历按模型名唯一匹配（与 _auto_save_current_session
                #    回填 provider 的匹配语义一致）
                if not resolved:
                    matched = None
                    for cid, info in valid.items():
                        model_list = info.get("模型列表") or []
                        if isinstance(model_list, str):
                            try:
                                import ast

                                model_list = ast.literal_eval(model_list) or []
                            except Exception:
                                model_list = []
                        if info.get("模型名称") == model_name or model_name in model_list:
                            if matched is None:
                                matched = cid
                            else:
                                matched = ""  # 多匹配不明确，跳过
                                break
                    resolved = matched or ""
                if resolved:
                    win._current_provider_name = resolved
                    win._current_model_name = model_name
                    win._user_manually_selected_model = True
                else:
                    # 恢复的模型无法匹配任何配置 → 回退继承构建者当前模型
                    logger.warning(
                        "[_apply_model_selection_to_window] 无法还原成员模型 "
                        f"model={model_name!r} provider={provider_name!r} config_id={config_id!r}"
                        f"（候选配置 {len(valid)} 条），回退构建者当前模型"
                    )
                    _inherit_builder_selection()
            else:
                # 团队构建：继承构建者标签页当前选中的模型
                _inherit_builder_selection()
            if hasattr(win, "_update_model_selector_btn"):
                win._update_model_selector_btn()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_apply_model_selection_to_window] 应用模型选择失败: {e}")

    def _team_model_for_profile(self, profile_id: str) -> str:
        """通过 system-subagent 能力池读取团队成员的模型档案。"""
        profile_id = str(profile_id or "").strip().lower()
        if not profile_id:
            return ""
        try:
            from drifox_zero.sdk import caps_for

            lookup = caps_for("service.system-subagent:profile_model", surface="ui")
            return lookup(profile_id) if lookup else ""
        except Exception as exc:  # noqa: BLE001 - 档案不可用时回退发起窗口模型
            logger.debug(f"[team] 模型档案解析失败 profile={profile_id}: {exc}")
            return ""

    def _resolve_model_selection_query(self, query: str) -> Optional[tuple]:
        from ...dependencies import model_selection

        cid, model, _ = model_selection.query_target(
            self._valid_configs, self._current_provider_name, query, profile=True
        )
        return (cid, model) if cid and model else None

    def _team_member_model_selection(self, model_profile: str = "") -> Optional[tuple]:
        """为团队新成员解析独立模型选择 (config_id, model_name)。

        优先级：model_profile 指定的模型档案 → 继承构建者当前选中的模型。
        解析不到返回 None（由调用方跳过，不写半截元数据）。
        """
        profile = str(model_profile or "").strip().lower()
        if profile:
            try:
                model_str = self._team_model_for_profile(profile)
            except Exception:  # noqa: BLE001
                model_str = ""
            target = self._resolve_model_selection_query(model_str) if model_str else None
            if target:
                return target
        cid = str(self.__dict__.get("_current_provider_name", "") or "")
        model = str(self.__dict__.get("_current_model_name", "") or "")
        valid = self.__dict__.get("_valid_configs") or {}
        if cid and not model and isinstance(valid, dict):
            model = str((valid.get(cid) or {}).get("模型名称", "") or "")
        if cid and model:
            return (cid, model)
        return None

    def _store_window_model_for_session(self, session, *, persist=True) -> None:
        """把窗口当前模型选择写入会话 metadata["model"]（已有则保留）。

        普通会话（「当前智能体」）与各团队成员会话都各自持有模型选择，
        切换时按 metadata["model"] 恢复，不再共享窗口当前模型。
        """
        if session is None:
            return
        meta = getattr(session, "metadata", None)
        if isinstance(meta, dict):
            cur = meta.get("model")
            if isinstance(cur, dict) and str(cur.get("model_name") or ""):
                return
        cid = str(getattr(self, "_current_provider_name", "") or "")
        model = str(getattr(self, "_current_model_name", "") or "")
        valid = getattr(self, "_valid_configs", None) or {}
        if cid and not model and isinstance(valid, dict):
            model = str((valid.get(cid) or {}).get("模型名称", "") or "")
        if not cid or not model:
            return
        info = valid.get(cid) if isinstance(valid, dict) else {}
        provider_name = str((info or {}).get("provider_name", "") or "")
        if not isinstance(meta, dict):
            meta = {}
            session.metadata = meta
        meta["model"] = {"config_id": cid, "model_name": model, "provider_name": provider_name}
        backend = _mw_attr(self, "backend")
        if (
            persist and callable(getattr(backend, "set_session_model", None))
            and self.session_manager.get_current_session() is session
        ):
            backend.set_session_model(session.session_id, cid, model, provider_name)

    # 旧接口始终投影当前会话。切换成员时不能把上一位成员的锁或正在处理的来信带过去。
    @property
    def _team_processing(self) -> bool:
        return _mw_team_member_id(self) in _mw_attr(self, "_team_processing_sessions", ())

    @_team_processing.setter
    def _team_processing(self, active: bool) -> None:
        sessions = self.__dict__.setdefault("_team_processing_sessions", set())
        mid = _mw_team_member_id(self)
        if active:
            sessions.add(mid)
        else:
            sessions.discard(mid)

    @property
    def _current_team_mail(self):
        return _mw_attr(self, "_team_mail_ctx", {}).get(_mw_team_member_id(self))

    @_current_team_mail.setter
    def _current_team_mail(self, context) -> None:
        contexts = self.__dict__.setdefault("_team_mail_ctx", {})
        mid = _mw_team_member_id(self)
        if context is None:
            contexts.pop(mid, None)
        else:
            contexts[mid] = context

    def _persist_session_team_meta(self, session, *, run_id: str, team_name: str = "", agent_name: str = ""):
        _edit_session(self, session, "team", run_id=run_id, team_name=team_name, agent=agent_name)
        return history_edits(
            "persist_member",
            self.history_manager,
            session,
            self.__dict__.get("_current_project"),
            run_id=run_id,
            team_name=team_name,
            agent_name=agent_name,
        )

    def _label_departing_member(self, sid, session=None, record=None) -> str:
        return history_edits("label_departing_member", self.history_manager, sid, session, record)

    def _clear_session_team_identity(self, session_id: str, session=None) -> None:
        sid = str(session_id or "")
        if not sid:
            return
        if session is None:
            try:
                backend = getattr(self, "backend", None)
                if backend is not None:
                    session = backend.get_current_session(sid)
            except Exception:  # noqa: BLE001
                session = None
        if session is None:
            try:
                sm = getattr(self, "session_manager", None)
                cur = sm.get_current_session() if sm is not None else None
                if cur is not None and str(getattr(cur, "session_id", "") or "") == sid:
                    session = cur
            except Exception:  # noqa: BLE001
                session = None
        history_edits(
            "clear_member", getattr(self, "history_manager", None), sid, session, self.__dict__.get("_current_project")
        )
        if session is not None:
            _edit_session(self, session, "team", run_id="")

    def _forget_archived_team_members(self, session_ids) -> None:
        """归档成功后把已归档会话从 TeamManager 成员表移除（归档 = 不再算团队成员）。"""
        try:
            tm = self._get_team_manager()
        except Exception:  # noqa: BLE001
            return
        removed = False
        for sid in session_ids or ():
            sid_s = str(sid or "")
            if not sid_s:
                continue
            try:
                if tm.is_team_member(sid_s):
                    tm.leave_team(sid_s)
                    removed = True
            except Exception:  # noqa: BLE001
                pass
        if not removed:
            return
        try:
            self._sync_active_windows_to_team_manager()
        except Exception:  # noqa: BLE001
            pass

    def _create_team_member_session(
        self,
        agent_name: str,
        *,
        run_id: str = "",
        team_label: str = "",
        team_name: str = "",
        model_profile: str = "",
        model_selection: Optional[dict] = None,
        agent_runtime: Optional[str] = None,
        is_leader: bool = False,
        initial_messages=None,
        title: str = "",
        project: str = "",
        trigger_hook: bool = True,
    ):
        """提交界面当前选择。创建、入队、Hook 和持久化由会话服务统一执行。"""

        if not isinstance(model_selection, dict) or not model_selection.get("model_name"):
            target = (
                self._team_member_model_selection(model_profile)
                if hasattr(self, "_team_member_model_selection")
                else None
            )
            if target:
                cid, name = target
                info = (getattr(self, "_valid_configs", None) or {}).get(cid) or {}
                model_selection = dict(config_id=cid, model_name=name, provider_name=info.get("provider_name"))
        try:
            return self.backend.create_team_member(
                agent_name,
                run_id=run_id,
                team_label=team_label or team_name,
                model_profile=model_profile,
                model_selection=model_selection,
                agent_runtime=agent_runtime,
                is_leader=is_leader,
                initial_messages=initial_messages,
                title=title,
                project=project,
                default_project=self.__dict__.get("_current_project") or "默认项目",
                trigger_hook=trigger_hook,
            )
        except Exception:
            logger.exception("[team] 创建成员会话失败 {}", agent_name)
            return None

    def _spawn_team_members(
        self,
        agent_names: List,
        run_id: str = "",
        team_label: str = "",
        team_name: str = "",
        keep_current_active: bool = False,
        leader_agent: str = "",
        origin_session: str = "",
    ) -> int:
        """批量创建团队成员会话（会话化）。

        Args:
            agent_names: 角色名或 [{agent_name, model_profile}] 列表
            run_id / team_label / team_name: 团队归属（成员会话 metadata + TeamManager）
            keep_current_active: True 时不把 UI 切到首个新成员会话（create 路径）
            leader_agent: leader 角色名（缺省按 "leader"）

        Returns:
            成功创建的会话数
        """
        created = []
        runtime = (
            _mw_team_runtime(self._get_team_manager(), self.backend, run_id, origin_session) if origin_session else None
        )
        leader_assigned = False
        leader_role = str(leader_agent or "leader").strip()
        for entry in agent_names or []:
            is_dict = isinstance(entry, dict)
            name = str(entry.get("agent_name", "") if is_dict else entry).strip()
            if not name:
                continue
            profile = str(entry.get("model_profile", "") if is_dict else "").strip().lower()
            is_leader = (not leader_assigned) and (name == leader_role)
            if is_leader:
                leader_assigned = True
            session = self._create_team_member_session(
                name,
                run_id=run_id,
                team_label=team_label,
                team_name=team_name,
                model_profile=profile,
                agent_runtime=runtime,
                is_leader=is_leader,
            )
            if session is not None:
                created.append(session)
        # 活跃成员集合（防 _cleanup_stale_members 误清）
        try:
            self._sync_active_windows_to_team_manager()
        except Exception:  # noqa: BLE001
            pass
        # 切到首个成员会话（leader 在首位时即 leader）
        if created and not keep_current_active:
            try:
                _tmw = TabManagerWindow.get_instance()
                if _tmw is not None:
                    _tmw._bind_session(str(getattr(created[0], "session_id", "") or ""))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[_spawn_team_members] 切换到首个成员会话失败: {e}")
        return len(created)

    def _handle_team_add_member(self):
        """团队框"快速新建成员"交互：列出可选角色（可重复），选择后创建成员会话。

        交互（QMenu 以鼠标位置弹出，样式与 TabPanel contextMenuEvent 一致）：
        - 角色列表 = 模板 agents 全部角色（若有模板）∪ 当前成员 agent_name（去重展示）
        - **全部可点击、不去重**（F14：允许重复角色，可建多个 build 等）
        - 点击角色 → 创建该角色成员会话（并入当前 run_id）

        兜底：
        - 无模板且无成员 → InfoBar 提示先 /team --load=<模板> 或先加入成员
        """
        tm_mgr = self._get_team_manager()
        # 🛡️ M1'：get_template 必须按当前 run_id 过滤——多团队并存下顶层
        # template 单槽被最新一次 /team --load 覆盖，导致快速新建成员弹窗
        # 展示错误模板的角色（"快速新建混入其他团队角色"bug 根因）。
        # 与 get_members(run_id=...) 的 M1' 过滤对齐——同源上下文同源过滤。
        _target_run_id = self._team_run_id or ""
        if not _target_run_id:
            _sid = _mw_team_current_session_id(self)
            if _sid:
                try:
                    _target_run_id = tm_mgr.get_member_run_id(_sid) or ""
                except Exception:
                    _target_run_id = ""
        if not _target_run_id:
            _target_run_id = tm_mgr.get_team_run_id()
        template = tm_mgr.get_template_for_run_id(_target_run_id)
        # 可选角色：模板 agents ∪ 当前成员角色（去重展示；选择时可重复创建）
        all_agents: List[str] = []
        if template and template.get("agents"):
            all_agents = [a.get("agent_name") for a in template["agents"] if a.get("agent_name")]
        # 🛡️ M1'：get_members 必须按当前 run_id 过滤——多团队并存下 tm_mgr 全量
        # get_members() 含所有 run 的成员，会把别的团队成员混入快速新建弹窗
        # （"弹窗全部团队显示最新新建的团队的成员"bug 根因）。ref_win 的
        # _team_run_id 即为目标 run_id（团队框 UI 上下文）；空串时回退到
        # team.json 顶层（兼容历史单团队语义）。
        member_agents = [
            m.get("agent_name") for m in tm_mgr.get_members(run_id=_target_run_id or None) if m.get("agent_name")
        ]
        for name in member_agents:
            if name not in all_agents:
                all_agents.append(name)
        if not all_agents:
            _bottom_notice(
                self,
                InfoBar.warning,
                "无法新建成员",
                "当前团队无模板且无成员角色，请先 /team --load=<模板> 或 /team --join=<角色>",
                duration=4000,
            )
            return

        from PyQt5.QtGui import QCursor
        from PyQt5.QtWidgets import QMenu

        menu = QMenu(self.window())
        menu.setStyleSheet(
            f"""
            QMenu {{
                background: {Colors.CARD_BG.format(alpha=180)};
                border: 1px solid {Colors.BORDER};
                border-radius: 6px;
                padding: 4px;
            }}
            QMenu::item {{
                padding: 6px 20px;
                border-radius: 4px;
                color: {Colors.TEXT_PRIMARY};
                {get_font_family_css()} {font_size_css(13)}
            }}
            QMenu::item:selected {{
                background: {Colors.HOVER_BG};
            }}
            """
        )
        for agent_name in all_agents:
            menu.addAction(agent_name)  # 可重复选，不置灰不去重（F14）

        chosen = menu.exec_(QCursor.pos())
        if chosen is None:
            return
        agent_name = chosen.text()
        # 🛡️ M1：透传调用方窗口所属团队的 run_id / team_name / team_label，
        # 避免新成员落到 team.json 顶层 run_id 的错误团队框（多团队并存场景：
        # team.json 顶层 run_id 是其他团队时，新成员会"漂"到那个团队）。
        # _handle_team_load 路径透传 new_run_id 同理。
        created = self._spawn_team_members(
            [agent_name],
            run_id=_target_run_id,
            team_label=self._team_name or "",
            team_name=self._team_name or "",
        )
        if created:
            _bottom_notice(self, InfoBar.success, "已创建成员", f"角色 {agent_name} 的成员会话已创建", duration=4000)

    def _handle_team_new_task(self):
        """团队框"新建任务"：全员换新会话 + 团队级生成新 run_id（会话化，F14）。

        1. advance_run 生成新 run_id 并复制本队模板/项目/工作目录槽位；
        2. 旧成员会话离队（会话历史保留在旧 run_id 分组下，不删除）；
        3. 为每个旧成员角色建一个全新成员会话（空会话，归属新 run_id）；
        4. 切到新 leader 会话。
        """
        tm_mgr = self._get_team_manager()
        current_sid = _mw_team_current_session_id(self)
        previous_run = ""
        try:
            if current_sid and tm_mgr.is_team_member(current_sid):
                previous_run = tm_mgr.get_member_run_id(current_sid) or ""
        except Exception:
            previous_run = ""
        if not previous_run:
            previous_run = getattr(self, "_team_run_id", "") or ""
        if not previous_run:
            return
        members = tm_mgr.get_members(run_id=previous_run)
        if not members:
            _bottom_notice(self, InfoBar.warning, "无法新建任务", "当前团队没有成员会话，无法新建任务", duration=4000)
            return

        old_ids = [m["window_id"] for m in members if m.get("window_id")]
        old_roles = []
        for m in members:
            mid = m.get("window_id")
            if not mid:
                continue
            model_sel = None
            runtime = ""
            try:
                rec = self.history_manager.get_session_header(mid) if self.history_manager else None
                md = (rec or {}).get("metadata") if isinstance(rec, dict) else None
                from ...dependencies import agent_runtimes

                runtime = agent_runtimes.session_choice(md)
                if isinstance(md, dict) and isinstance(md.get("model"), dict):
                    model_sel = md["model"]
            except Exception:  # noqa: BLE001
                model_sel = None
            old_roles.append(
                (str(m.get("agent_name") or "").strip(), str(m.get("model_profile") or "").strip(), model_sel, runtime)
            )
        team_label = ""
        try:
            team_label = (tm_mgr.get_template_for_run_id(previous_run) or {}).get("name") or ""
        except Exception:
            team_label = ""
        new_run_id = tm_mgr.advance_run(previous_run, old_ids)
        if not new_run_id:
            _bottom_notice(self, InfoBar.warning, "无法新建任务", "团队成员状态已变化，请重试", duration=4000)
            return
        # 旧成员会话离队（旧会话记录/历史保留，仅解绑成员身份）
        for mid in old_ids:
            try:
                tm_mgr.leave_team(mid)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[_handle_team_new_task] 旧成员会话离队失败 {str(mid)[:8]}: {e}")
        created = []
        leader_assigned = False
        for role, profile, model_sel, runtime in old_roles:
            if not role:
                continue
            is_leader = (not leader_assigned) and role == "leader"
            if is_leader:
                leader_assigned = True
            session = self._create_team_member_session(
                role,
                run_id=new_run_id,
                team_label=team_label,
                model_profile=profile,
                model_selection=model_sel,
                agent_runtime=runtime,
                is_leader=is_leader,
            )
            if session is not None:
                created.append(session)
        if created and not leader_assigned:
            # 旧团队无 leader 角色成员（如全员 build/plan）：新团队不设 leader 会
            # 导致外部消息改投/leader 移交等全部退化，兜底首个新成员担任 leader。
            try:
                first_sid = str(getattr(created[0], "session_id", "") or "")
                if first_sid:
                    tm_mgr.set_leader_window_id(first_sid)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[_handle_team_new_task] 兜底设置 leader 失败: {e}")
        try:
            self._sync_active_windows_to_team_manager()
        except Exception:  # noqa: BLE001
            pass
        if created:
            try:
                tmw = TabManagerWindow.get_instance()
                if tmw is not None:
                    tmw._bind_session(str(getattr(created[0], "session_id", "") or ""))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[_handle_team_new_task] 切换到新成员会话失败: {e}")
        _bottom_notice(
            self,
            InfoBar.success,
            "已新建任务",
            f"已为 {len(created)} 个成员会话开启新一轮任务\n新 run: {new_run_id[:8]}…",
            duration=4000,
        )

    def _handle_team_templates(self):
        """列出所有已保存模板。"""
        from ...dependencies import templates as _templates_service

        try:
            tm = _templates_service()
            templates = tm.list_templates()
        except Exception as e:  # noqa: BLE001
            _bottom_notice(self, InfoBar.error, "列出失败", f"读取模板目录失败: {e}", duration=5000)
            return

        if not templates:
            user_dir = tm.user_dir
            dir_hint = str(user_dir) if user_dir else "user-custom 插件"
            _bottom_notice(
                self,
                InfoBar.info,
                "无模板",
                f"当前没有模板。\n保存: /team --save=<name>\n保存目录: {dir_hint}",
                duration=5000,
            )
            return

        source_labels = {
            tm.SOURCE_USER: "\U0001f464 用户",
            tm.SOURCE_PLUGIN: "\U0001f4e6 插件",
            tm.SOURCE_SYSTEM: "\U00002699 系统",
        }
        groups: Dict[str, List] = {}
        for t in templates:
            src = t.get("source", tm.SOURCE_SYSTEM)
            groups.setdefault(src, []).append(t)

        lines = ["加载  /team --load=名称"]
        for src_key in [tm.SOURCE_USER, tm.SOURCE_PLUGIN, tm.SOURCE_SYSTEM]:
            group = groups.get(src_key)
            if not group:
                continue
            label = source_labels.get(src_key, src_key)
            lines.append(f"  \u2500\u2500 {label} \u2500\u2500")
            for t in group:
                desc = t.get("description") or "(无描述)"
                agents = ", ".join(t.get("agent_names", []))
                lines.append(f"    \u2022 {t['name']} \u2014 {t['agent_count']} 个角色 [{agents}]")
                lines.append(f"      {desc}")
        lines.append("\n保存  /team --save=名称\n删除  /team --delete=名称")
        _bottom_notice(self, InfoBar.info, f"团队模板 ({len(templates)})", "\n".join(lines), duration=10000)

    def _handle_team_delete(self, name: str):
        """删除模板文件。"""
        from ...dependencies import template_manager
        from ...dependencies import templates as _templates_service

        try:
            tm = _templates_service()
            deleted = tm.delete(name)
        except template_manager.TemplateError as e:
            _bottom_notice(self, InfoBar.error, "删除失败", str(e), duration=5000)
            return
        except Exception as e:  # noqa: BLE001
            _bottom_notice(self, InfoBar.error, "删除失败", f"未预期错误: {e}", duration=5000)
            return

        if deleted:
            _bottom_notice(self, InfoBar.success, "模板已删除", f"  名称: {name}", duration=3000)
        else:
            # 检查模板是否存在于其他来源（系统/插件），给出更具体的提示
            source = tm.get_source(name)
            if source:
                source_labels = {
                    tm.SOURCE_SYSTEM: "系统内置",
                    tm.SOURCE_PLUGIN: "插件提供",
                    tm.SOURCE_USER: "用户自定义",
                }
                src_label = source_labels.get(source, source)
                _bottom_notice(
                    self,
                    InfoBar.warning,
                    "只读模板",
                    f"模板「{name}」来自 {src_label}，只读不可删除。\n仅用户保存的模板（来源: user）可删除。",
                    duration=5000,
                )
            else:
                _bottom_notice(self, InfoBar.warning, "模板不存在", f"  名称: {name}", duration=3000)

    # ── 邮箱监听与任务处理 ───────────────────────────

    def _ensure_team_watcher(self):
        timer = self.__dict__.get("_team_watch_guard_timer")
        if timer is None or not timer.isActive() or self.__dict__.get("_team_watch_run_id") != self._team_run_id:
            self._start_team_watcher()

    def _start_team_watcher(self):
        """挂上邮箱监听，并补领启动之前已落盘的邮件。"""
        run_id = self.__dict__.get("_team_run_id", "")
        member_ids = _mw_team_member_ids(self)
        history = getattr(self, "history_manager", None)
        backend = _mw_attr(self, "backend", None)
        if run_id and history is not None and backend is not None:
            # 已登记的冷启动成员不一定已经被本客户端接管；先登记轻量记录，
            # 后台接单时 runner 才能按会话 id 加载历史正文。
            try:
                registered = set(member_ids)
                for record in history.get_team_sessions_by_run_id(run_id) or ():
                    if record.get("team_run_id") == run_id and record.get("session_id") in registered:
                        backend.register_owned_session(record)
            except Exception:
                logger.exception("[TeamMail] 恢复成员会话归属失败")
        self._rearm_team_watcher(process_pending=False)
        # 启动快照区分新邮件和状态写回；补扫所有成员，不只当前绑定会话。
        for mid in member_ids:
            _mw_team_known_ids(self, mid).update(self._snapshot_mail_ids(mid))
            self._check_and_process_pending(mid)
        if not member_ids:
            self._check_and_process_pending()
        self._team_watch_run_id = run_id
        # 目录被删/路径丢失自愈定时器（低频重挂）
        timer = getattr(self, "_team_watch_guard_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(5000)
            timer.timeout.connect(self._schedule_team_watch_rearm)
            self._team_watch_guard_timer = timer
        if not timer.isActive():
            timer.start()

    def _schedule_team_watch_rearm(self):
        """周期性巡检经能力池取执行端快照，Qt 仅增删目录监听。"""
        if self.__dict__.get("_is_destroyed") or self.__dict__.get("_team_watch_rearm_pending"):
            return
        query = getattr(self.__dict__.get("backend"), "query_team_watch", None)
        if not callable(query):
            self._rearm_team_watcher()  # 旧宿主/测试替身
            return
        from weakref import ref

        token = object()
        self._team_watch_rearm_pending = token
        owner = ref(self)
        watched = list(self._team_fs_watcher.directories())

        def settled(rows, error):
            host = owner()
            if host is None or host.__dict__.get("_is_destroyed") or host.__dict__.get("_team_watch_rearm_pending") is not token:
                return
            host._team_watch_rearm_pending = None
            if error is not None or rows is None:
                return
            wanted = {path for path, mid, ids in rows}
            for p in list(host._team_watch_paths):
                if p not in wanted:
                    host._team_fs_watcher.removePath(p)
                    host._team_watch_paths.discard(p)
            for path, mid, ids in rows:
                if path not in host._team_fs_watcher.directories() and host._team_fs_watcher.addPath(path):
                    host._team_watch_paths.add(path)
                    if ids is not None:
                        known = _mw_team_known_ids(host, mid)
                        current = set(ids)
                        changed = bool(current - known)
                        known.clear()
                        known.update(current)
                        if changed:
                            host._check_and_process_pending(mid)

        try:
            query(watched, settled)
        except Exception as error:  # noqa: BLE001
            settled(None, error)

    def _rearm_team_watcher(self, *, process_pending=True):
        """确保所有成员会话的 mailbox 目录存在且处于监听中（目录被删可自愈重建）。"""
        if getattr(self, "_is_destroyed", False):
            return
        from ...dependencies import teams

        try:
            tm = teams()
            member_ids = _mw_team_member_ids(self)
            # 测试桩/旧路径：无成员表但有旧窗口身份时保留旧邮箱监听
            if not member_ids:
                legacy = _mw_team_member_id(self)
                if not legacy or not getattr(self, "_team_agent_name", ""):
                    return
                member_ids = [legacy]
            wanted = {}
            for mid in member_ids:
                wanted[tm.mailbox_path(mid)] = mid
            # 移除已不在成员表的旧路径
            for p in list(getattr(self, "_team_watch_paths", set())):
                if p not in wanted:
                    try:
                        self._team_fs_watcher.removePath(p)
                    except Exception:
                        pass
                    self._team_watch_paths.discard(p)
            for p, mid in wanted.items():
                if p not in self._team_fs_watcher.directories():
                    self._team_fs_watcher.addPath(p)
                    self._team_watch_paths.add(p)
                    # 目录曾消失后重挂：补一次 diff 检查（只处理出现的新邮件 id）
                    current = self._snapshot_mail_ids(mid)
                    known = _mw_team_known_ids(self, mid)
                    if process_pending and current - known:
                        known.clear()
                        known.update(current)
                        self._check_and_process_pending(mid)
                    else:
                        known.clear()
                        known.update(current)
                try:
                    tm.retry_assignment_notifications(mid)
                except Exception:
                    pass
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[TeamWatcher] 重挂邮箱监听失败: {e}")

    def _stop_team_watcher(self):
        """停止邮箱文件监听（全部成员目录）。"""
        self._team_watch_rearm_pending = None
        timer = getattr(self, "_team_watch_guard_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
        for p in list(getattr(self, "_team_watch_paths", set())):
            try:
                self._team_fs_watcher.removePath(p)
            except Exception:
                pass
        self._team_watch_paths.clear()

    def _snapshot_mail_ids(self, member_id=None) -> set:
        """扫描某成员会话邮箱目录的邮件 id 集合（F1 P0-1）。

        用于区分「新邮件到达」与「状态写回」：TeamManager 状态写回
        （mark_mail_running/pending/done 改写 mail_*.json）也会触发
        directoryChanged；id 集合不变 → 纯状态写回；出现新 id → 新邮件。
        """
        try:
            tm = self._get_team_manager()
            mid = str(member_id or _mw_team_member_id(self))
            return {m.get("id") for m in tm.get_mailbox_mails(mid) if m.get("id")}
        except Exception:  # noqa: BLE001
            return set()

    def _on_team_mailbox_changed(self, path: str):
        """邮箱目录变更 → 只检查对应成员会话的新邮件（F1 P0-1）。"""
        if getattr(self, "_is_destroyed", False):
            self._stop_team_watcher()
            return
        mid = _mw_member_id_from_mailbox_path(self, path or "") or _mw_team_member_id(self)
        if not mid:
            return
        current_ids = self._snapshot_mail_ids(mid)
        known = _mw_team_known_ids(self, mid)
        if current_ids == known:
            return  # 纯状态写回（running/pending/done），不回流处理
        known.clear()
        known.update(current_ids)
        self._check_and_process_pending(mid)

    def _check_and_process_pending(self, member_id=None):
        """检查并处理某成员会话的待办任务邮件（每会话串行：一次只处理一个）。

        member_id 缺省 = 当前绑定成员会话；运行中（当前绑定流式或后台 runner
        忙）→ hook 注入不打断；空闲 → 走各会话的普通发送路径拉起新一轮。
        """
        mid = str(member_id or _mw_team_member_id(self))
        if not mid:
            return
        processing = _mw_attr(self, "_team_processing_sessions", None)
        if processing is None:
            processing = self._team_processing_sessions = set()
        if mid in processing:
            return  # 正在处理中，跳过
        if _mw_team_is_bound_member(self, mid) and _mw_attr(self, "_team_processing", False):
            return

        # 🛡️ 停止后冷却（F1 P1-3）：手动停止后 1s 内不自动拉起 pending 邮件。
        if time.monotonic() - _mw_attr(self, "_team_stop_times", {}).get(mid, 0.0) < 1.0:
            logger.debug("[TeamMail] 停止冷却期内，跳过 pending 自动处理")
            # G3：冷却只延迟不吞掉本次检查——安排过期后自动重检
            self._schedule_pending_recheck(mid)
            return

        tm = self._get_team_manager()
        pending = tm.get_pending_tasks(mid)
        if not pending:
            return

        mail = pending[0]
        _mw_attr(self, "_team_mail_errors", set()).discard(mid)

        # 该会话是否正在运行：当前绑定看 UI 流式标志；后台会话看 runner.busy
        running = False
        if _mw_team_is_bound_member(self, mid):
            running = bool(getattr(self, "_is_streaming", False))
        else:
            try:
                runner = self.backend.session_runner(mid) if getattr(self, "backend", None) else None
                running = bool(runner is not None and getattr(runner, "busy", False))
            except Exception:
                running = False
        if running:
            self._inject_team_mail_as_hook(mail, mid)
        else:
            processing.add(mid)
            if _mw_team_is_bound_member(self, mid):
                self._team_processing = True
            self._process_team_task(mail, mid)

    def _schedule_pending_recheck(self, member_id=None):
        """安排冷却过期后的 pending 重检（G3：冷却窗口错过不丢邮件）。

        防重入：同一成员会话同一时刻至多一个待触发重检。
        """
        mid = str(member_id or _mw_team_member_id(self))
        pending = _mw_attr(self, "_team_pending_recheck", None)
        if pending is None:
            pending = self._team_pending_recheck = set()
        if mid in pending:
            return
        pending.add(mid)
        from PyQt5.QtCore import QTimer as _QTimer

        _QTimer.singleShot(1150, lambda m=mid: self._pending_recheck_fire(m))

    def _pending_recheck_fire(self, member_id=None):
        """冷却重检回调：复位防重入标志后重新检查 pending（窗口已销毁则跳过）"""
        mid = str(member_id or _mw_team_member_id(self))
        pending = _mw_attr(self, "_team_pending_recheck", None)
        if pending is not None:
            if mid not in pending:
                return
            pending.discard(mid)
        if getattr(self, "_is_destroyed", False):
            return
        self._check_and_process_pending(mid)

    def _inject_team_mail_as_hook(self, mail: dict, member_id=None):
        """流式中：将团队任务邮件作为 hook 消息注入对应会话的消息流。

        复用 backend.deliver_internal_message（按 expected_session_id 定向；
        会话忙时进入可靠 hook 队列由该会话 worker 下一轮消费）。
        """
        from ...dependencies import session_hooks

        tm = self._get_team_manager()
        mid = str(member_id or _mw_team_member_id(self))

        content = engine_messages.team_mail_content(mail, injected=True)
        hook_content = session_hooks.format_hook_output("TeamMail", content, wrap_system_reminder=False)

        team_mail = engine_messages.team_mail_envelope(mail)
        delivery = getattr(self.backend, "deliver_internal_message", None)
        if tm.mark_mail_running(mail["id"], mid) is False:
            return
        try:
            if callable(delivery):
                accepted = delivery(
                    hook_content,
                    event_id=f"team-mail:{mail['id']}",
                    hook_event="TeamMail",
                    expected_session_id=mid,
                    team_mail=team_mail,
                )
            else:
                # 旧版后端没有定向投递能力时才使用兼容队列。
                accepted = self.backend.queue_hook(
                    {
                        "role": "user",
                        "content": hook_content,
                        "_hook_event": "TeamMail",
                        "_team_mail": team_mail,
                        "_hook_injected": True,
                        "_delivery_id": f"team-mail:{mail['id']}",
                        "_delivery_session_id": mid,
                    }
                )
        except Exception:
            logger.exception(f"[TeamMail] 投递失败 #{mail['id']}")
            accepted = False
        if not accepted:
            tm.mark_mail_pending(mail["id"], mid)
            self._schedule_pending_recheck(mid)
            return

        _mw_team_injected_list(self, mid).append(
            {
                "mail_id": mail["id"],
                "mail": mail,
                "injected_at": time.time(),
            }
        )
        logger.info(f"[TeamMail] 流式注入团队邮件: #{mail['id']} → {str(mid)[:8]}")

    def _process_team_task(self, mail: dict, member_id=None):
        """处理任务邮件：标记运行中，走对应成员会话的发送路径。"""
        tm = self._get_team_manager()
        mid = str(member_id or _mw_team_member_id(self))
        user_msg = engine_messages.team_mail_content(mail)
        if tm.mark_mail_running(mail["id"], mid) is False:
            # 另一消费者已抢先处理，释放本次预置的本地锁，不能回滚他人的邮件。
            _mw_attr(self, "_team_processing_sessions", set()).discard(mid)
            if _mw_team_is_bound_member(self, mid):
                self._team_processing = False
            return
        from_agent = mail.get("from_agent", "?")
        team_mail = engine_messages.team_mail_envelope(mail)
        ctx = {"mail": mail, "from_agent": from_agent}
        ctxs = _mw_attr(self, "_team_mail_ctx", None)
        if not isinstance(ctxs, dict):
            ctxs = self._team_mail_ctx = {}
        ctxs[mid] = ctx

        if _mw_team_is_bound_member(self, mid):
            # 当前绑定会话：走 UI 发送路径（卡片/流式渲染/哨兵）
            self._current_team_mail = ctx
            self._on_send_clicked(user_msg, hook_event="TeamMail", preserve_input=True, team_mail=team_mail)
            # 已排队的请求也持有邮件锁，不能回滚成 pending 造成重复投递。
            if not self._is_streaming and not MessageBatchMixin._session_is_running(self, mid):
                self._rollback_team_mail_processing(mid)
                return
            from PyQt5.QtCore import QTimer as _QTimer

            _QTimer.singleShot(1500, lambda m=mid, c=ctx: self._delayed_team_mail_lock_guard(m, c))
            return

        # 后台成员会话：经统一服务向该会话提交消息（无头运行 + 活动条可见）
        delivered = False
        try:
            send = getattr(self.backend, "send_to_session", None) if getattr(self, "backend", None) else None
            if callable(send):
                # send_to_session 的 extra 原样进 engine.send_message，引擎只认
                # _hook_event；传 hook_event 会被忽略 → 消息无 TeamMail 标记 →
                # _mail_was_responded 永假 → 邮件回滚 pending 后立即重跑（死循环）
                delivered = bool(send(mid, user_msg, _hook_event="TeamMail", _team_mail=team_mail))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[TeamMail] 后台成员会话发送失败 {str(mid)[:8]}: {e}")
        if not delivered:
            self._rollback_team_mail_processing(mid)
            return
        from PyQt5.QtCore import QTimer as _QTimer

        _QTimer.singleShot(1500, lambda m=mid, c=ctx: self._delayed_team_mail_lock_guard(m, c))

    def _rollback_team_mail_processing(self, member_id=None):
        """团队邮件处理被拦截（未进入流式）时复位锁 + 回滚 pending（Bug2）。"""
        mid = str(member_id or _mw_team_member_id(self))
        tm = self._get_team_manager()
        ctx = _member_mail_context(self, mid)
        if ctx:
            try:
                tm.mark_mail_pending(ctx["mail"]["id"], mid)
            except Exception as e:  # noqa: BLE001
                logger.debug(f"[TeamMail] 回滚 pending 失败: {e}")
        _release_team_mail(self, mid, ctx)

    def _delayed_team_mail_lock_guard(self, member_id=None, expected=None):
        """1.5s 后只检查原来的投递，旧定时器不能释放下一封信的锁。"""
        if getattr(self, "_is_destroyed", False):
            return
        mid = str(member_id or _mw_team_member_id(self))
        if expected is not None and _mw_attr(self, "_team_mail_ctx", {}).get(mid) is not expected:
            return
        processing = _mw_attr(self, "_team_processing_sessions", None)
        held = bool(processing and mid in processing)
        if not held and _mw_team_is_bound_member(self, mid) and _mw_attr(self, "_team_processing", False):
            held = True
        if not held:
            return
        if _mw_team_is_bound_member(self, mid) and getattr(self, "_is_streaming", False):
            return
        if not MessageBatchMixin._session_is_running(self, mid):
            self._rollback_team_mail_processing(mid)

    def _finalize_single_team_mail(self, mail: dict, done_result: str = "", member_id=None) -> bool:
        """按实际响应状态收尾单封团队邮件（有响应→done；无响应→回滚 pending）。"""
        tm = self._get_team_manager()
        mid = str(member_id or _mw_team_member_id(self))
        session = None
        backend = getattr(self, "backend", None)
        try:
            if backend is not None and hasattr(backend, "get_current_session"):
                session = backend.get_current_session(mid)
        except Exception:  # noqa: BLE001
            session = None
        if session is None:
            try:
                if _mw_team_is_bound_member(self, mid):
                    session = self.session_manager.get_current_session()
            except Exception:  # noqa: BLE001
                session = None
        if session is not None and self._mail_was_responded(session, mail):
            result = done_result or self._last_non_hook_assistant_text(session)
            tm.mark_mail_done(mail["id"], mid, result)
            if mail.get("origin_session") and (host := TabManagerWindow.get_instance()):
                host._sync_team_tray()
            return True
        tm.mark_mail_pending(mail["id"], mid)
        return False

    def _queued_team_mail_ids(self, member_id: str) -> set[str]:
        """前一轮终态不能释放仍由续发队列持有的邮件领取锁。"""
        entries = {
            e["id"]: (mail["id"], e.get("state"))
            for e in _mw_attr(self, "_pending_message_queue", ())
            if e.get("session_id") == member_id
            and e.get("state") != "failed"
            and isinstance(mail := (e.get("input_meta") or {}).get("_team_mail"), dict)
            and mail.get("id")
        }
        if not entries:
            return set()
        # 已受理的续发按后端真实 request_id 判定。后台开始事件可能未送到窗口，
        # 此时本地队列仍有旧条目，但已出队的邮件必须正常走本轮结算。
        pending = None
        try:
            snapshot = self.backend.session_snapshot(member_id)
            if "pending_turn_ids" in snapshot:
                pending = set(snapshot["pending_turn_ids"])
        except AttributeError, LookupError, RuntimeError, OSError, TypeError:
            pass
        return {
            mail_id
            for request_id, (mail_id, state) in entries.items()
            if state != "queued" or pending is None or request_id in pending
        }

    def _on_task_stream_finished(self, member_id=None):
        """流式完成后标记任务邮件为已完成（Bug3：按实际响应状态收尾）"""
        mid = str(member_id or _mw_team_member_id(self))
        ctx = _member_mail_context(self, mid)
        if not ctx:
            return
        mail = ctx["mail"]
        if mail["id"] in TeamConversationMixin._queued_team_mail_ids(self, mid):
            return
        self._finalize_single_team_mail(mail, member_id=mid)
        _release_team_mail(self, mid, ctx)

    def _on_team_session_terminal(self, session_id: str, event_name: str = "", request_id: str = ""):
        """后台终态和前台按同样的顺序收尾。下一封只在本轮所有来信结算后才启动。"""
        mid = str(session_id or "")
        if not mid:
            return
        # 后台落盘可迟于服务的下一轮派发。旧终态不能结算已开始的新邮件；
        # 新轮终态仍会正常按真实响应收口。无请求号的旧后端保持原兼容行为。
        if request_id:
            try:
                active_id = (self.backend.session_snapshot(mid) or {}).get("request_id")
            except AttributeError, LookupError, RuntimeError, OSError, TypeError:
                active_id = None
            if active_id and active_id != request_id:
                return
        manager = self._get_team_manager()
        # 切到其他成员后，原会话已不再经过前台的 _set_ai_state("idle")。
        # 只有最终失败才释放忙碌标记，流内自动重试期间仍保持 busy。
        if event_name and manager.is_team_member(mid) and not self._session_is_running(mid):
            manager.set_member_runtime_status(mid, "idle")
        processing = _mw_attr(self, "_team_processing_sessions", None) or set()
        if mid not in processing and not manager.get_running_tasks(mid):
            return
        if event_name == "error":
            # 未答的邮件退回待处理。不能像正常完成一样立即再请求同一个故障模型。
            self._sync_team_mail_on_stop(mid, done_result="")
            if not _member_mail_context(self, mid):
                processing.discard(mid)
            if manager.get_pending_tasks(mid):
                self.__dict__.setdefault("_team_mail_errors", set()).add(mid)
            return
        self._on_task_stream_finished(mid)
        self._finalize_injected_team_mails(mid)

    def _mail_was_responded(self, session, mail) -> bool:
        return history_edits("mail_was_responded", session, mail)

    @staticmethod
    def _last_non_hook_assistant_text(session) -> str:
        return history_edits("last_assistant_text", session)

    def _finalize_injected_team_mails(self, member_id=None):
        """流式结束时，按处理状态收尾注入的团队邮件（按成员会话）。

        覆盖两条注入路径：
        1. _inject_team_mail_as_hook → 按会话记录的跟踪列表
        2. 运行时 直接注入的 "running" 邮件（tm.get_running_tasks）

        **注入 ≠ 处理**：按 _mail_was_responded 判断：有响应→done；无响应→回滚
        pending 并立即重新拉起（_check_and_process_pending）。
        """
        tm = self._get_team_manager()
        mid = str(member_id or _mw_team_member_id(self))

        done = 0
        requeued = 0
        tracked_ids = TeamConversationMixin._queued_team_mail_ids(self, mid)

        for mail in _remaining_team_mail(self, tm, mid, tracked_ids):
            if self._finalize_single_team_mail(mail, member_id=mid):
                done += 1
            else:
                requeued += 1

        if done or requeued:
            logger.info(f"[TeamMail] 流式结束：{done} 封已处理标 done，{requeued} 封未处理回滚 pending")

        # G1：回滚 pending 的邮件必须立即重新拉起（内部自带冷却守卫）
        self._check_and_process_pending(mid)

    def _sync_team_mail_on_stop(self, member_id=None, *, done_result="用户手动停止"):
        """手动停止时，按处理状态收尾团队邮件（未处理回滚 pending，按会话）。

        用户停止对话 ≠ 邮件处理完毕：已被 LLM 响应的邮件标 done（结果记录为
        手动停止）；未被响应的回滚 pending，下次对话重新处理。
        """
        tm = self._get_team_manager()
        mid = str(member_id or _mw_team_member_id(self))

        # 1. 正在处理的团队任务邮件
        ctx = _member_mail_context(self, mid)
        tracked_ids = set()
        if ctx is not None:
            mail = ctx["mail"]
            tracked_ids.add(mail["id"])
            self._finalize_single_team_mail(mail, done_result=done_result, member_id=mid)
            _release_team_mail(self, mid, ctx)
        for mail in _remaining_team_mail(self, tm, mid, tracked_ids):
            self._finalize_single_team_mail(mail, done_result=done_result, member_id=mid)

    def _sync_active_windows_to_team_manager(self):
        """同步当前活跃会话集合到 TeamManager，触发失效成员清理。

        会话化后成员身份 = session_id：活跃集合 = 进程内所有存活会话 id
        （各 backend 归属/会话表/runner + 当前会话）∪ 旧窗口身份（兼容老数据）。
        """
        from ...dependencies import teams

        # 窗口构造早期尚无历史服务。此时仅有 win_XX 不是完整权威集合，
        # 不得据此清理已持久化的团队成员及其邮箱。
        hm = getattr(self, "history_manager", None)
        if hm is None:
            return
        tm = teams()
        active_ids = set()
        for inst in list(window_registry.alive_window_instances()):
            wid = getattr(inst, "_window_id", None)
            if wid and not getattr(inst, "_is_destroyed", False):
                active_ids.add(wid)
            if getattr(inst, "_is_destroyed", False):
                continue
            backend = getattr(inst, "backend", None)
            if backend is not None:
                try:
                    active_ids.update(str(s) for s in getattr(backend, "owned_session_ids", set()) or ())
                except Exception:
                    pass
                try:
                    active_ids.update(str(s) for s in getattr(backend, "owned_session_ids", ()) or ())
                except Exception:
                    pass
                try:
                    for s in backend.get_all_sessions() or []:
                        sid = str(getattr(s, "session_id", "") or "")
                        if sid:
                            active_ids.add(sid)
                except Exception:
                    pass
            try:
                sm = getattr(inst, "session_manager", None)
                if sm is not None:
                    for session_id in session_ids(sm):
                        sid = str(session_id or "")
                        if sid:
                            active_ids.add(sid)
            except Exception:
                pass
        self_wid = getattr(self, "_window_id", None)
        if self_wid and not getattr(self, "_is_destroyed", False):
            active_ids.add(self_wid)
        self_sid = str(getattr(self, "_current_session_id", "") or "")
        if self_sid:
            active_ids.add(self_sid)
        # 团队会话成员（DB 里有 team_run_id 的会话）也算活跃：应用重启后未恢复的
        # 成员不在进程内会话表，若只按进程内活跃集合清理，打开/加入单个成员会
        # 把其他成员的 members / team_members 快照与邮箱目录误清掉。
        try:
            for rid in tm.get_team_run_ids() or []:
                for rec in hm.get_team_sessions_by_run_id(rid) or []:
                    sid = str(rec.get("session_id") or "").strip()
                    if sid:
                        active_ids.add(sid)
        except Exception:
            # 历史读取失败不能被解释为“没有持久化成员”。
            logger.warning("[Team] 历史身份暂不可用，跳过本轮失效成员清理")
            return
        tm.set_active_window_ids(active_ids)

    def _get_team_manager(self):
        from ...dependencies import teams

        return teams()

    def _agent_to_color(self, agent_name: str) -> str:
        """用智能体名称的 hash 生成稳定的辨识色

        保证输出的 HSL 颜色有良好的饱和度和亮度，避免过亮/过暗。
        同一 agent_name 始终返回同一颜色（跨进程/重启一致）。
        """
        import hashlib

        h = int(hashlib.md5(str(agent_name).encode("utf-8")).hexdigest()[:8], 16) % 360
        # 固定饱和 65%，亮度 50%（中等亮度）
        return f"hsl({h}, 65%, 50%)"

    def _refresh_team_ui(self, agent_name: str = "", is_team: bool = True):
        """刷新团队模式下的 UI

        - 更新窗口标题（保持会话标题，角色名只进胶囊/边框颜色，不覆盖标题）
        - 更新窗口边框样式
        """
        # 标题始终使用会话标题（让 Windows 任务栏能区分各窗口；
        # 团队模式下角色名通过 Tab 胶囊 / 窗口边框颜色标识，不覆盖标题）
        session = self.session_manager.get_current_session() if self.session_manager else None
        if session:
            title = session.topic_summary or session.name or "飘狐"
        else:
            title = "飘狐"

        if is_team and agent_name:
            # 团队模式：窗口边框 + 标题字体颜色：根据 agent 生成辨识色
            color = self._agent_to_color(agent_name)
            self._set_dialog_border(color)
            if self._title_bar:
                self._title_bar.set_title_color(color)
        else:
            # 独立模式：恢复默认边框与字体颜色
            self._set_dialog_border("none")
            # 恢复默认字体颜色：清除行内颜色样式 + 刷新标题栏样式
            if self._title_bar:
                self._title_bar.set_title_color("")
                if hasattr(self._title_bar, "refresh_style"):
                    self._title_bar.refresh_style()

        try:
            if self._title_bar:
                self._title_bar.set_title(title)
        except Exception:
            pass

        _set_window_titles(self, title)

        manager = TabManagerWindow.get_instance()
        if manager is not None and manager.get_current_window() is self:
            manager._sync_team_tray()

    def _get_session_display_title(self, session=None) -> str:
        """取得会话页显示标题。团队成员共用 run 级任务名，会话自身标题仍独立保存。"""
        session = session or (self.session_manager.get_current_session() if self.session_manager else None)
        if not session:
            return "新对话"
        local_title = session.topic_summary or session.name or "新对话"
        run_id = str(getattr(self, "_team_run_id", "") or "")
        if not run_id:
            return local_title
        projected = self.__dict__.get("_activation_team_title")
        if projected and projected[0] == run_id:
            return projected[1] or local_title
        try:
            from ...dependencies import teams

            team_manager = teams()
            title = team_manager.get_team_title_for_run_id(run_id)
            if title:
                return title
        except Exception:
            pass
        try:
            host = TabManagerWindow.get_instance()
            if host is not None:
                return host._resolve_team_title(self) or local_title
        except Exception:
            pass
        return local_title

    def _publish_team_title(self, title: str, *, overwrite: bool = False) -> bool:
        """写入团队 run 的共享标题。普通会话与空标题不产生团队状态。"""
        run_id = str(getattr(self, "_team_run_id", "") or "")
        clean = " ".join(str(title or "").split())
        if not run_id or not clean:
            return False
        try:
            from ...dependencies import teams

            return teams().set_team_title_for_run_id(clean, run_id, overwrite=overwrite)
        except Exception:
            logger.debug("写入团队共享标题失败", exc_info=True)
            return False

    def _sync_dialog_title(self):
        """同步会话页窗口标题。团队成员显示团队 run 共享标题，会话记录保留各自标题。"""
        session = self.session_manager.get_current_session() if self.session_manager else None
        if not session:
            return
        title = self._get_session_display_title(session)
        # 临时对话页：窗口/Tab 标题加「临时」前缀（Tab 标题跟随窗口标题）
        if self.__dict__.get("_is_temp_scope", False) and not title.startswith("临时 · "):
            title = f"临时 · {title}"
        _set_window_titles(self, title)

    def _set_dialog_border(self, color: str):
        """设置外层弹窗的边框颜色"""
        try:
            dialog = self.window() if hasattr(self, "window") else None
            if dialog and hasattr(dialog, "set_border_color"):
                dialog.set_border_color(color)
        except Exception:
            pass

    def _execute_subagent_task(
        self,
        agent_name: str,
        task_description: str,
        with_context: bool = False,
        model_value: str = "",
    ):
        """触发子智能体任务（智能体命令 + --subagent 参数）

        Args:
            agent_name: 智能体名称（来自 agents 目录）
            task_description: 子智能体任务描述
            with_context: 是否传递当前会话历史作为上下文（对应 --with-context）
            model_value: 模型/服务商指定（对应 --model=xxx，支持 "模型名"、"服务商名"、"服务商:模型名"）
        """
        if not agent_name:
            _bottom_notice(self, InfoBar.warning, "参数错误", "缺少智能体名称")
            return

        # 清空输入框（和函数型命令一样处理）
        self._clear_input_area()

        # 检查 AgentManager 中是否存在该智能体
        agent_mgr = self.backend.agent_manager
        if not agent_mgr:
            _bottom_notice(self, InfoBar.error, "未就绪", "智能体管理器未初始化")
            return

        available_agents = [a.name for a in agent_mgr.list_agents(include_hidden=True)]
        if agent_name not in available_agents:
            _bottom_notice(
                self,
                InfoBar.warning,
                "未知智能体",
                f"未找到智能体: {agent_name}，可用: {', '.join(available_agents)[:100]}",
            )
            return

        sub_agent_mgr = self._subagent_service()
        if not sub_agent_mgr:
            _bottom_notice(self, InfoBar.error, "未就绪", "子代理插件未加载")
            return

        # 解析模型配置（支持 --model=xxx 覆盖）
        llm_config = self._resolve_model_config_by_query(model_value)

        # 触发子智能体任务
        sub_agent_mgr.execute_task(
            task_id=f"agent_{uuid.uuid4().hex[:8]}",
            agent_name=agent_name,
            task_description=task_description,
            parent_context="",
            share_context=with_context,  # 由 --with-context 控制
            on_finished=None,
            on_error=None,
            llm_config=llm_config,
            # 会话标识必须随任务锁定：OpenCode 网关缺 x-opencode-session 直接
            # 400 MissingSessionID（manager._current_session_id 无写入方，不能靠它）
            session_id=self._current_session_id or "",
        )
        logger.info(f"[BuiltinCommands] 触发子代理任务: agent={agent_name}, task={task_description[:50]}...")

    def _subagent_service(self):
        """窗口级子智能体服务（system-subagent 插件注入；未加载返回 None）。

        主程序不持有子智能体任何字段：管理器由插件宿主建好后写入窗口服务表，
        这里只按 window_id 取实例。
        """
        try:
            from ...window_services import get_window_services

            return get_window_services().get("subagent", str(getattr(self, "_window_id", "") or ""))
        except Exception as e:  # noqa: BLE001 - 插件表不可用按未加载处理
            logger.debug(f"[MainWidget] 子代理服务不可用: {e}")
            return None

        # ★ 页签保持（仅流式分支）：流式时点会话开新标签页不改变工作台当前页签，
        # 保持批量翻阅体验；非流式路径已在上方加载后收起

    def _on_team_restore_requested(self, run_id: str, target_agent: str = "", target_window_id: str = ""):
        """从历史面板恢复团队会话（复用原 run_id 与既有成员会话）。

        会话化后成员会话本身已持久在历史库中，恢复 = 重新登记 TeamManager
        成员并打开目标成员会话；不再复制新 run/新 session（否则历史列表
        会多出一条重复团队会话）。快照只作旧成员/同角色多成员的补充依据，
        且合并该 run 下全部会话的 team_members（单条快照常只含部分成员）。

        Args:
            run_id: 要恢复的团队运行标识（来自 history 团队动作）
            target_agent: 恢复后要进入的成员角色名（点无会话成员触发恢复时传入）
            target_window_id: 目标成员的旧 window_id（同角色多成员时消歧）
        """
        if not run_id or getattr(self, "_is_destroyed", False):
            return
        if not self.history_manager:
            return

        # 活跃团队的登记表是权威身份。仅进入现有成员，不重复 join、
        # 重置代理队长/任务状态或从历史快照复活已经离队的成员。
        tm_mgr = self._get_team_manager()
        try:
            live_members = [m for m in tm_mgr.get_members(run_id=run_id) if isinstance(m, dict) and m.get("window_id")]
        except Exception as exc:
            logger.warning(f"[_on_team_restore_requested] 读取成员失败: {exc}")
            return
        # 即使已有一个活跃成员，旧版本启动时也可能误清理过其他成员。
        # 用轻量权威团队记录补齐缺失的既有会话，不从旧快照复活已离队成员，
        # 不重新 join 活跃成员，避免重置其任务/忙碌状态。
        member_sessions = []
        try:
            member_sessions = self.history_manager.get_team_sessions_by_run_id(run_id)
        except Exception:
            member_sessions = []
        if live_members:
            live_ids = {str(m["window_id"]) for m in live_members}
            backend = getattr(self, "backend", None)
            repaired = False
            for rec in member_sessions:
                sid = str(rec.get("session_id") or "")
                agent = str(rec.get("agent_name") or "")
                if not sid or not agent or sid in live_ids or rec.get("team_run_id") != run_id:
                    continue
                try:
                    if tm_mgr.is_team_member(sid):
                        continue
                    meta = rec.get("metadata")
                    meta = meta if isinstance(meta, dict) else {}
                    tm_mgr.join_team(
                        window_id=sid, agent_name=agent, run_id=run_id,
                        team_label=str(rec.get("team_name") or ""),
                        model_profile=str(rec.get("model_profile") or meta.get("team_model_profile") or ""),
                    )
                    repaired = True
                    if backend is not None:
                        backend.register_owned_session(rec)
                except Exception as exc:
                    logger.warning(f"[_on_team_restore_requested] 补登记成员失败: {exc}")
            if repaired:
                live_members = tm_mgr.get_members(run_id=run_id)
            target_sid = _team_entry_target(
                live_members, tm_mgr.get_leader_window_id(run_id=run_id),
                target_agent=target_agent, target_window_id=target_window_id,
            )
            host = TabManagerWindow.get_instance()
            if host and target_sid:
                host._request_history_activation(target_sid, member=True)
            return

        # 1) 收集该团队会话（权威数据源 = SQLite，绕开 _history_limit 截断）
        if not member_sessions:
            _bottom_notice(self, InfoBar.warning, "恢复失败", "未找到该团队的会话记录", duration=3000)
            return

        from ...dependencies import history_manager as _history_manager_service

        team_label = next(
            (str(s.get("team_name") or "").strip() for s in member_sessions if str(s.get("team_name") or "").strip()),
            "",
        )
        if not team_label:
            try:
                team_label = str(tm_mgr.get_team_label_by_run(run_id) or "").strip()
            except Exception:  # noqa: BLE001
                team_label = ""
        team_label = team_label or "团队对话"

        # 2) 合并全部成员会话的 team_members 快照（同一批成员同秒落库时，
        #    单条快照常只含创建当时已 join 的部分成员，按单条读取会漏人）
        snapshot_members: List[Dict[str, Any]] = []
        current_ids = {str(s.get("session_id") or "") for s in member_sessions}
        checked_headers = {}
        for session in member_sessions:
            for rec in _history_manager_service.parse_team_members_snapshot(
                (session.get("team_members") or "").strip()
            ):
                key = (rec.get("agent_name") or "", rec.get("window_id") or "")
                old_sid = key[1]
                if old_sid and old_sid not in current_ids:
                    if old_sid not in checked_headers:
                        checked_headers[old_sid] = self.history_manager.get_session_header(old_sid, allow_full_read=False)
                    header = checked_headers[old_sid]
                    if isinstance(header, dict) and header.get("session_id") == old_sid and header.get("team_run_id") != run_id:
                        # 原会话已离队/加入另一团队；过期快照不能重建该成员。
                        continue
                existing = next(
                    (r for r in snapshot_members if (r.get("agent_name"), r.get("window_id")) == key),
                    None,
                )
                if existing is None:
                    snapshot_members.append(dict(rec))
                elif not existing.get("model_profile") and rec.get("model_profile"):
                    existing["model_profile"] = rec["model_profile"]

        sessions_by_agent: Dict[str, List[Dict[str, Any]]] = {}
        for session in member_sessions:
            agent_name = str(session.get("agent_name") or "").strip()
            sid = str(session.get("session_id") or "").strip()
            if agent_name and sid:
                sessions_by_agent.setdefault(agent_name, []).append(session)
        for lst in sessions_by_agent.values():
            lst.sort(key=lambda s: str(s.get("last_time") or ""), reverse=True)

        # 3) 成员槽：有 window_id 的快照优先；同角色的无 window_id 模板/旧格式槽不再重复
        wid_agents = {str(r.get("agent_name") or "") for r in snapshot_members if r.get("window_id")}
        slots: List[Dict[str, Any]] = []
        seen_slot_keys: set = set()
        for rec in snapshot_members:
            agent = str(rec.get("agent_name") or "").strip()
            old_wid = str(rec.get("window_id") or "").strip()
            if not agent:
                continue
            if not old_wid and agent in wid_agents:
                continue
            key = (agent, old_wid)
            if key in seen_slot_keys:
                continue
            seen_slot_keys.add(key)
            slots.append(
                {
                    "agent_name": agent,
                    "old_window_id": old_wid,
                    "model_profile": str(rec.get("model_profile") or ""),
                    "session": None,
                    "sid": "",
                }
            )
        if not slots:
            for agent in sessions_by_agent:
                slots.append(
                    {
                        "agent_name": agent,
                        "old_window_id": "",
                        "model_profile": "",
                        "session": None,
                        "sid": "",
                    }
                )

        # 4) 给槽匹配既有会话（不新建）：先精确匹配 old_window_id == session_id
        #    （会话化快照把成员 session_id 记在 window_id），再按同角色最新未用会话兜底。
        used_sids: set = set()
        for slot in slots:
            agent = slot["agent_name"]
            agent_sessions = sessions_by_agent.get(agent, [])
            matched = None
            old_wid = slot["old_window_id"]
            if old_wid:
                matched = next(
                    (
                        s
                        for s in agent_sessions
                        if str(s.get("session_id") or "") == old_wid and str(s.get("session_id") or "") not in used_sids
                    ),
                    None,
                )
                if matched is None:
                    # 旧数据：快照 window_id 是 win_xx，不映射会话 id → 取同角色最新未用会话
                    matched = next(
                        (s for s in agent_sessions if str(s.get("session_id") or "") not in used_sids),
                        None,
                    )
            else:
                matched = next(
                    (s for s in agent_sessions if str(s.get("session_id") or "") not in used_sids),
                    None,
                )
            if matched is not None:
                sid = str(matched.get("session_id") or "")
                slot["session"] = matched
                slot["sid"] = sid
                used_sids.add(sid)
                if not slot["model_profile"]:
                    # 轻量会话记录无 model_profile 字段：从会话 metadata 的
                    # team_model_profile 兜底（快照缺失时恢复成员档案）
                    _md = matched.get("metadata") if isinstance(matched, dict) else None
                    slot["model_profile"] = str(
                        matched.get("model_profile")
                        or (_md.get("team_model_profile") if isinstance(_md, dict) else "")
                        or ""
                    )

        # 旧快照可能整个漏掉某角色（如 leader）：数据库里有会话的角色补槽
        for agent, agent_sessions in sessions_by_agent.items():
            if any(slot["agent_name"] == agent for slot in slots):
                continue
            cand = next(
                (s for s in agent_sessions if str(s.get("session_id") or "") not in used_sids),
                None,
            )
            if cand is None:
                continue
            sid = str(cand.get("session_id") or "")
            used_sids.add(sid)
            slots.append(
                {
                    "agent_name": agent,
                    "old_window_id": sid,
                    "model_profile": "",
                    "session": cand,
                    "sid": sid,
                }
            )

        # 5) 重新登记团队成员：既有会话直接 join（成员 id = session_id）；
        #    仅快照里有、数据库无会话的成员才在原 run 下补建空成员会话。
        restored_infos: List[tuple] = []  # (sid, agent, old_wid, model_profile)
        backend = getattr(self, "backend", None)
        for slot in slots:
            agent_name = slot["agent_name"]
            model_profile = slot["model_profile"]
            old_wid = slot["old_window_id"]
            sid = slot["sid"]
            if slot["session"] is not None and sid:
                try:
                    tm_mgr.join_team(
                        window_id=sid,
                        agent_name=agent_name,
                        run_id=run_id,
                        team_label=team_label,
                        model_profile=model_profile,
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[_on_team_restore_requested] 登记成员 {agent_name} 失败: {e}")
                    continue
                if backend is not None:
                    try:
                        backend.register_owned_session(slot["session"])
                    except Exception:  # noqa: BLE001
                        pass
                restored_infos.append((sid, agent_name, old_wid, model_profile))
                continue
            # 快照成员无历史会话：在原 run 下补一个空成员会话（不产生新团队/新 run）
            try:
                new_sess = self._create_team_member_session(
                    agent_name,
                    run_id=run_id,
                    team_label=team_label,
                    model_profile=model_profile,
                    is_leader=False,
                )
                if new_sess is None:
                    continue
                new_sid = str(getattr(new_sess, "session_id", "") or "")
                if not new_sid:
                    continue
                try:
                    already_member = bool(tm_mgr.is_team_member(new_sid))
                except Exception:  # noqa: BLE001
                    already_member = False
                if not already_member:
                    try:
                        tm_mgr.join_team(
                            window_id=new_sid,
                            agent_name=agent_name,
                            run_id=run_id,
                            team_label=team_label,
                            model_profile=model_profile,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                if backend is not None:
                    try:
                        backend.register_owned_session(new_sess)
                    except Exception:  # noqa: BLE001
                        pass
                restored_infos.append((new_sid, agent_name, old_wid, model_profile))
            except Exception as e:  # noqa: BLE001
                logger.error(f"[_on_team_restore_requested] 补建成员 {agent_name} 失败: {e}")

        if not restored_infos:
            _bottom_notice(
                self, InfoBar.warning, "团队会话恢复失败", "未创建任何恢复成员会话（可能为空会话）", duration=4000
            )
            return

        # 6) 团队模板槽：老 run 的模板槽可能已被裁剪/无槽；缺失时按本 run 成员重建
        #    最小模板，避免 get_template_for_run_id 回退顶层残留模板（别的团队/为空）。
        try:
            existing_tpl = tm_mgr.get_template_for_run_id(run_id)
            tpl_name = str(existing_tpl.get("name") or "") if isinstance(existing_tpl, dict) else ""
            if not tpl_name or tpl_name != team_label:
                template_agents = []
                seen_agents: set = set()
                for _sid, agent_name, _wid, _profile in restored_infos:
                    if agent_name in seen_agents:
                        continue
                    seen_agents.add(agent_name)
                    template_agents.append({"agent_name": agent_name, "description": ""})
                if template_agents:
                    tm_mgr.set_template_for_run_id(
                        {
                            "name": team_label,
                            "description": "",
                            "agents": template_agents,
                            "runtime": True,
                        },
                        run_id,
                    )
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[_on_team_restore_requested] 补团队模板槽失败: {e}")

        # 7) leader：优先角色名 leader 的成员；否则保留现有合法 leader / 首个成员
        leader_sid = next((sid for sid, agent, _w, _p in restored_infos if agent == "leader"), "")
        if not leader_sid:
            try:
                cur_leader = str(tm_mgr.get_leader_window_id(run_id=run_id) or "")
            except Exception:  # noqa: BLE001
                cur_leader = ""
            if cur_leader and any(sid == cur_leader for sid, *_rest in restored_infos):
                leader_sid = cur_leader
        leader_sid = leader_sid or restored_infos[0][0]
        try:
            tm_mgr.set_leader_window_id(leader_sid)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_on_team_restore_requested] 设置 leader 失败: {e}")

        # 8) 只重建本 run 的快照记录（保留其它团队快照，防多团队互相清空）
        try:
            tm_mgr.rebuild_team_members_snapshot(
                [
                    (sid, agent_name, run_id, team_label, model_profile)
                    for sid, agent_name, _wid, model_profile in restored_infos
                ],
                run_id=run_id,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_on_team_restore_requested] 更新成员快照失败: {e}")

        try:
            self._sync_active_windows_to_team_manager()
        except Exception:  # noqa: BLE001
            pass

        # 9) 切到目标成员会话（点无会话成员触发恢复时进入该成员）；未指定目标则 leader
        try:
            target_sid = ""
            if target_agent:
                candidates = [info for info in restored_infos if info[1] == target_agent]
                if target_window_id:
                    for sid, _agent, old_wid, _p in candidates:
                        if old_wid and old_wid == target_window_id:
                            target_sid = sid
                            break
                if not target_sid and candidates:
                    target_sid = candidates[0][0]
            enter_sid = target_sid or leader_sid
            tmw = TabManagerWindow.get_instance()
            if tmw is not None and enter_sid:
                tmw._bind_session(enter_sid)
            if enter_sid:
                # 当前已在该会话时 _bind_session 不会重载（不触发 _follow_session_meta_model）：
                # 显式按会话 metadata 恢复模型，防恢复后模型停在窗口旧值
                try:
                    _cur = self.session_manager.get_current_session() if self.session_manager else None
                    if _cur is not None and str(getattr(_cur, "session_id", "") or "") == enter_sid:
                        self._follow_session_meta_model(_cur)
                except Exception:  # noqa: BLE001
                    pass
                self._ensure_team_session_start_hooks()
            # 当前已在该会话时 _bind_session 不会重载：显式补同步团队标记
            if (
                enter_sid
                and str(getattr(self, "_current_session_id", "") or "") == enter_sid
                and not str(getattr(self, "_team_run_id", "") or "")
            ):
                enter_agent = next((agent for sid, agent, _w, _p in restored_infos if sid == enter_sid), "")
                try:
                    self._sync_team_markers_from_record(
                        {
                            "session_id": enter_sid,
                            "team_run_id": run_id,
                            "team_name": team_label,
                            "agent_name": enter_agent,
                        }
                    )
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_on_team_restore_requested] 切换到恢复成员会话失败: {e}")

        _bottom_notice(self, InfoBar.success, "团队已恢复", f"已恢复 {len(restored_infos)} 个成员会话", duration=4000)
        # 会话数据变更统一通知（补建快照成员时产生新会话记录）
        try:
            self._notify_history_data_changed()
        except Exception:  # noqa: BLE001
            pass
