# -*- coding: utf-8 -*-
"""历史会话 / 项目 / 团队会话面能力 provider（host = MainWidget）。

三条能力为「工作台历史页」类插件建模，把原先插件对宿主私有方法的散装依赖
收敛成语义动作：

- ``session.history`` / ``session.history.write``：持久化历史会话数据面。
  数据源是 ``HistoryManager`` 全局单例（不是窗口内存 ``session_manager``，
  两者语义不同：前者是跨会话落库记录，后者是当前窗口的活跃会话对象）。
- ``project.read`` / ``project.write``：项目面。写操作内部承担宿主的一整套
  联动（工作目录同步 + 团队广播 + Tab 图标 + 通知），插件从此不知道这些字段。
- ``team.session``：团队历史会话的恢复 / 归档 / 成员进入，副作用跨窗口
  （spawn_tab），故单独立能力而不是塞进 ``session.history.write``。

设计约束（与 ui_core 一致）：
- provider 是纯函数，不持有窗口引用；host 由 build_pool 传入
- 写能力不在 provider 里做二次确认弹窗，确认是 UI 层的事（插件自己弹）
"""

from __future__ import annotations

from typing import Any

from loguru import logger


def _history():
    """HistoryManager 单例（延迟 import，测试 monkeypatch 时自动跟随）。"""
    from ..dependencies import shared_history

    return shared_history()


def _notify(host: Any) -> None:
    """数据变更后通知宿主联动（历史页刷新 + 欢迎卡片 + 跨窗口广播）。

    这是写操作的固有副作用，不作为独立能力暴露：允许插件「改数据但不通知」
    只会制造跨窗口脏视图。
    """
    fn = getattr(host, "_notify_history_data_changed", None)
    if callable(fn):
        try:
            fn()
        except Exception as e:
            logger.warning(f"[Capability] history 数据变更通知失败: {e}")


# ──────────────────── 历史会话（读） ────────────────────


def settle_pinned_draft(host: Any, session: Any) -> bool:
    """首问由权威执行端保存；只在已收到含正文的历史记录后清除本地草稿标记。"""
    if (
        getattr(session, "pin_on_first_save", False) is not True
        or getattr(session, "is_temp", False)
        or not session.messages
    ):
        return False
    header_reader = getattr(getattr(host, "history_manager", None), "get_session_header", None)
    if not callable(header_reader):
        return False
    try:
        header = header_reader(session.session_id, allow_full_read=False)
    except (OSError, RuntimeError, LookupError):
        # 写入失败或 worker 暂未就绪时保留意图，不能按收到 UI 事件猜测成功。
        return False
    if not header or not header.get("message_count", 0):
        return False
    session.pin_on_first_save = False
    return True


def _pinned_draft_id(host: Any) -> str:
    manager = getattr(host, "session_manager", None)
    session = manager.get_current_session() if manager else None
    if getattr(session, "pin_on_first_save", False) is True and not getattr(session, "is_temp", False):
        # 首问写入时可能在后台；切回后用权威记录收敛已完成的本地意图。
        if not settle_pinned_draft(host, session):
            return str(session.session_id)
    return ""


def _section_draft(host: Any) -> dict[str, str]:
    manager = getattr(host, "session_manager", None)
    session = manager.get_current_session() if manager else None
    section = getattr(session, "sidebar_section_draft", "")
    if isinstance(section, str) and section and not getattr(session, "is_temp", False):
        return {"id": session.session_id, "section": section}
    return {}


def _session_history(host: Any):
    """历史会话只读面。

    返回 dict of 闭包，字段取值走 HistoryManager 的公开方法（白名单即边界）。
    """

    def list_sessions(project: str = None, merge_team: bool = False) -> list:
        return list(_history().get_history_list(project, merge_team=merge_team) or [])

    def sidebar():
        history = _history()
        if callable(getattr(type(history), "sidebar", None)):
            return history.sidebar()
        return list_sessions(None, True), list_projects()

    def list_archived() -> list:
        return list(_history().get_archived_sessions() or [])

    def list_archived_with_metadata() -> list:
        return list(_history().get_archived_sessions(include_metadata=True) or [])

    def list_projects() -> list:
        return list(_history().get_project_list() or [])

    def find_index(session_id: str) -> Any:
        return _history().find_index_by_session_id(session_id)

    def get_session(session_id: str) -> Any:
        """按 session_id 取完整会话记录（含 messages）。"""
        return _history().get_session_by_session_id(session_id)

    def get_messages(session_id: str) -> Any:
        return _history().get_session_messages(session_id)

    def get_message_window(
        session_id: str,
        *,
        before_index: int | None = None,
        limit: int = 60,
        content_limit: int = 0,
        message_around_id: str = "",
    ) -> dict:
        return _history().get_session_message_window(
            session_id,
            before_index=before_index,
            limit=limit,
            content_limit=content_limit,
            message_around_id=message_around_id,
        )

    def search_content(
        query: str,
        *,
        session_ids: list[str] | None = None,
        limit: int = 100,
        is_cancelled=None,
    ) -> list[dict]:
        return _history().search_session_content(
            query, session_ids=session_ids, limit=limit, is_cancelled=is_cancelled
        )

    def team_sessions(run_id: str) -> list:
        return list(_history().get_team_sessions_by_run_id(run_id) or [])

    def temp_sessions() -> list:
        """当前窗口内存里的临时会话（不落盘、不属于任何项目，供「最近」分组显示）。"""
        fn = getattr(host, "_list_temp_sessions", None)
        if not callable(fn):
            return []
        try:
            return list(fn() or [])
        except Exception as e:
            logger.warning(f"[Capability] 读取临时会话失败: {e}")
            return []

    return {
        "list": list_sessions,
        "page": lambda **kwargs: _history().frontend_history_page(**kwargs),
        "project_map": lambda session_ids: _history().frontend_project_map(session_ids),
        "sidebar": sidebar,
        "archived": list_archived,
        "archived_with_metadata": list_archived_with_metadata,
        "projects": list_projects,
        "find_index": find_index,
        "session": get_session,
        "messages": get_messages,
        "message_window": get_message_window,
        "search_content": search_content,
        "team_sessions": team_sessions,
        "temp_sessions": temp_sessions,
        "pinned_draft": lambda: _pinned_draft_id(host),
        "section_draft": lambda: _section_draft(host),
    }


# ──────────────────── 历史会话（写） ────────────────────


def _session_history_write(host: Any):
    """历史会话写面（破坏性：置顶 / 移动 / 归档 / 恢复 / 删除 / 导入）。

    每个动作结束都触发一次宿主联动通知（``_notify``），插件不必自己再调。
    返回值统一 bool 或导入结果 dict / None，与 HistoryManager 契约一致。
    """

    def set_pinned(session_id: str, pinned: bool) -> bool:
        ok = bool(_history().set_session_pinned(session_id, bool(pinned)))
        if ok:
            _notify(host)
        return ok

    def rename(session_id: str, title: str) -> bool:
        fn = getattr(host, "_rename_history_session_by_id", None)
        return bool(callable(fn) and fn(session_id, title))

    def move_to_project(session_id: str, project: str) -> bool:
        """按 session_id 移动会话到项目（按 id 定位，避免 index 竞态）。"""
        if not session_id or not project:
            return False
        hm = _history()
        ok = bool(hm.move_to_project_by_id(session_id, project))
        if ok:
            _notify(host)
        return ok

    def archive(session_id: str) -> bool:
        """归档单个会话（当前会话归档时由宿主承担新会话切换）。

        ★ 按 session_id 直达宿主 ``_archive_session_by_id``：历史卡片列表
        （项目筛选 / 团队合并 / 置顶重排）与 HistoryManager 全量列表不同源，
        传 index 会让宿主再按卡片列表解析一次 → 归档错位（2026-11-28 修复）。
        旧宿主无该方法时回退旧入口（其语义即卡片列表 index）。
        """
        if not session_id:
            return False
        fn = getattr(host, "_archive_session_by_id", None)
        if callable(fn):
            try:
                return bool(fn(session_id))
            except Exception as e:
                logger.warning(f"[Capability] 归档会话失败 session={session_id}: {e}")
                return False
        fn = getattr(host, "_archive_history_session", None)
        if not callable(fn):
            return False
        idx = _history().find_index_by_session_id(session_id)
        if idx is None:
            return False
        try:
            fn(idx)
        except Exception as e:
            logger.warning(f"[Capability] 归档会话失败 session={session_id}: {e}")
            return False
        return True

    def restore(file_path: str, *, notify: bool = True) -> bool:
        """恢复到历史。自行提供操作反馈的界面可关闭宿主提示。"""
        fn = getattr(host, "_on_archived_session_restored", None)
        if not callable(fn) or not file_path:
            return False
        try:
            result = fn(file_path) if notify else fn(file_path, notify=False)
            return result is not False  # 兼容没有返回值的旧宿主
        except Exception as e:
            logger.warning(f"[Capability] 恢复归档会话失败: {e}")
            return False

    def delete_archived(file_path: str) -> bool:
        """彻底删除归档会话（宿主内含确认对话框）。"""
        fn = getattr(host, "_on_archived_session_deleted", None)
        if not callable(fn) or not file_path:
            return False
        try:
            fn(file_path)
        except Exception as e:
            logger.warning(f"[Capability] 删除归档会话失败: {e}")
            return False
        return True

    def import_file(file_path: str) -> Any:
        """导入会话 JSON 文件（宿主负责提示 + 通知）。"""
        fn = getattr(host, "_on_session_imported", None)
        if not callable(fn) or not file_path:
            return None
        try:
            fn({"file_path": file_path})
        except Exception as e:
            logger.warning(f"[Capability] 导入会话失败: {e}")
            return None
        return True

    return {
        "set_pinned": set_pinned,
        "rename": rename,
        "move_to_project": move_to_project,
        "archive": archive,
        "restore": restore,
        "delete_archived": delete_archived,
        "import": import_file,
    }


# ──────────────────── 会话切换（session.manage 补实现） ────────────────────


def _session_manage(host: Any):
    """切换 / 新建当前会话。

    - ``select(session_id)`` 同步绑定指定会话，供后续立即操作该会话的调用方使用。
    - ``request_select(session_id, message_id="")`` 受理界面导航，允许后台读取和合并连点。
    - ``new()``：新建空会话（切项目后的「真切换」语义由 ``project.write.switch``
      承担，这里只做纯新建）
    """

    def request_select(session_id: str, message_id: str = "") -> bool:
        """用户点击时允许后台准备。返回已受理，当前会话仍以宿主绑定通知为准。"""
        from ..widgets.tab_manager_window import TabManagerWindow

        defer = getattr(TabManagerWindow.get_instance(), "defer_session_activation", None)
        if callable(defer) and defer(session_id, message_id):
            return True
        return select(session_id, message_id)

    def select(session_id: str, message_id: str = "") -> bool:
        if not session_id:
            return False
        # 不允许重复加载同一会话：已有标签页承载该会话（含正在流式输出）时
        # 直接切过去，不再新开标签页或重新加载（避免同一会话多标签/多份状态）。
        try:
            from ..widgets.tab_manager_window import TabManagerWindow

            tm = TabManagerWindow.get_instance()
        except Exception:
            tm = None
        activate = getattr(tm, "activate_session_window", None)
        if callable(activate):
            try:
                if activate(session_id):
                    if message_id:
                        target_host = tm._single_view() if tm is not None else host
                        target = getattr(target_host, "_jump_to_history_message", None)
                        if callable(target):
                            target(message_id)
                    return True
            except Exception as e:
                logger.warning(f"[Capability] 跳转已打开会话失败 session={session_id}: {e}")
        record = _history().get_session_by_session_id(session_id)
        if record is None:
            return False
        # 流式保护：当前标签页正在输出时开新标签页加载该会话，不打断对话
        # （对齐 MainWidget._on_history_session_selected 的既有语义；插件历史页
        # 直接调 loader 会在 _load_session_from_record 里把当前对话停掉）。
        if getattr(host, "_is_streaming", False):
            try:
                from ..widgets.tab_manager_window import TabManagerWindow

                tm = TabManagerWindow.get_instance()
                if tm is not None:
                    target_host = tm.spawn_tab(host, session_record=record)
                    if target_host is not None:
                        if message_id:
                            target = getattr(target_host, "_jump_to_history_message", None)
                            if callable(target):
                                target(message_id)
                        return True
            except Exception as e:
                logger.warning(f"[Capability] 流式保护开新标签页失败: {e}")
        loader = getattr(host, "_load_session_from_record", None)
        if not callable(loader):
            return False
        try:
            if message_id:
                setattr(host, "_pending_history_message_id", message_id)
            loader(record)
        except Exception as e:
            logger.warning(f"[Capability] 加载会话失败 session={session_id}: {e}")
            return False
        return True

    def new() -> bool:
        # 新建会话是普通会话：窗口处于临时态时先退出（项目抽屉回到当前项目），
        # 否则新建会话继续继承临时态（历史面板同项目/无项目新建即此路径）。
        # 临时会话新建走 new_temp()（不经过这里）。
        setter = getattr(host, "set_temp_scope", None)
        if callable(setter):
            try:
                setter(False)
            except Exception as e:
                logger.warning(f"[Capability] 退出临时态失败: {e}")
        # 唯一新建页草稿：新建对话进入草稿（发消息前不占标签页）
        fn = getattr(host, "_new_chat_action", None)
        if not callable(fn):
            fn = getattr(host, "_create_new_session", None)
        if not callable(fn):
            return False
        try:
            fn()
        except Exception as e:
            logger.warning(f"[Capability] 新建会话失败: {e}")
            return False
        return True

    def new_placed(project: str = "", section: str = "") -> bool:
        """复用正常新建流程，只给目标空白草稿打标，不预写空历史。"""
        from ..widgets import ui_helpers

        manager = getattr(host, "session_manager", None)
        if manager is None:
            return False
        if project and project != getattr(host, "_current_project", ""):
            setter = getattr(host, "set_temp_scope", None)
            if callable(setter):
                setter(False)
            if not _project_write(host)["switch"](project) or project != getattr(host, "_current_project", ""):
                return False
        elif not new():
            return False
        draft = manager.get_current_session()
        if not draft or getattr(draft, "is_temp", False) or not ui_helpers.is_session_empty(draft):
            return False
        draft.pin_on_first_save = not section
        draft.sidebar_section_draft = section
        _notify(host)
        return True

    def clear_section_draft(session_id: str) -> bool:
        if not session_id or _section_draft(host).get("id") != session_id:
            return False
        host.session_manager.get_current_session().sidebar_section_draft = ""
        return True

    def cancel_draft_pin(session_id: str) -> bool:
        if not session_id or _pinned_draft_id(host) != session_id:
            return False
        host.session_manager.get_current_session().pin_on_first_save = False
        _notify(host)
        return True

    def new_temp() -> bool:
        # 先走正常新建（旧会话在 _create_new_session 内落盘），再把空白新会话切到临时态；
        # 不直接调 set_temp_scope(True) 否则旧会话会被提前标成临时而跳过落盘。
        fn = getattr(host, "_new_chat_action", None)
        if not callable(fn):
            fn = getattr(host, "_create_new_session", None)
        if not callable(fn):
            return False
        try:
            fn()
            setter = getattr(host, "set_temp_scope", None)
            if callable(setter):
                setter(True)
            input_area = getattr(host, "input_area", None)
            if input_area is not None and hasattr(input_area, "setFocus"):
                input_area.setFocus()
        except Exception as e:
            logger.warning(f"[Capability] 新建临时会话失败: {e}")
            return False
        return True
    def close_temp(session_id: str = "") -> bool:
        # 关闭（丢弃）窗口内存里的临时会话；不落盘、不归档
        fn = getattr(host, "_close_temp_session", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(session_id))
        except Exception as e:
            logger.warning(f"[Capability] 关闭临时会话失败: {e}")
            return False
    return {
        "select": select,
        "request_select": request_select,
        "new": new,
        "new_pinned": lambda project="": new_placed(project),
        "new_in_section": new_placed,
        "clear_section_draft": clear_section_draft,
        "cancel_draft_pin": cancel_draft_pin,
        "new_temp": new_temp,
        "close_temp": close_temp,
    }


# ──────────────────── 项目（读 / 写） ────────────────────


def _project_read(host: Any):
    """项目只读面：当前项目 + 项目清单 + 元数据映射。"""

    def current() -> str:
        return str(getattr(host, "_current_project", "") or "")

    def list_projects() -> list:
        return list(_history().get_project_list() or [])

    def meta(projects=None) -> dict:
        names = list(projects) if projects else list_projects()
        builder = getattr(host, "_build_project_meta_map", None)
        if not callable(builder):
            return {}
        try:
            return dict(builder(names) or {})
        except Exception as e:
            logger.warning(f"[Capability] 项目元数据构建失败: {e}")
            return {}

    def root_dirs(projects=None) -> dict:
        names = list(projects) if projects else list_projects()
        builder = getattr(host, "_build_project_root_dir_map", None)
        if not callable(builder):
            return {}
        try:
            return dict(builder(names) or {})
        except Exception as e:
            logger.warning(f"[Capability] 项目根目录构建失败: {e}")
            return {}

    return {
        "current": current,
        "list": list_projects,
        "meta": meta,
        "root_dirs": root_dirs,
        "directory": lambda projects=None: _history().frontend_project_directory(projects),
    }


def _project_workspace_dialog(host: Any):
    """仅提供用户确认的工作区设置入口，不授予项目改名、归档或删除权限。"""

    def show(project: str) -> bool:
        if not project or project != getattr(host, "_current_project", "") or getattr(host, "_is_temp_scope", False):
            return False
        edit = getattr(host, "_on_edit_project", None)
        if not callable(edit):
            return False
        return edit(project, workspaces_only=True) is not None

    return show


def _project_write(host: Any):
    """项目写面。

    每个动作都是宿主的完整语义链（切项目含工作目录 + 团队广播 + Tab 图标；
    新建含根目录绑定），插件不需要知道其中任何一步。
    """

    def _call(name: str, *args) -> bool:
        fn = getattr(host, name, None)
        if not callable(fn):
            return False
        try:
            fn(*args)
        except Exception as e:
            logger.warning(f"[Capability] 项目操作 {name} 失败: {e}")
            return False
        return True

    def switch(project: str) -> bool:
        """切换当前项目（含新建会话，故标 high）。"""
        if not project:
            return False
        return _call("_on_project_selected", project)

    def create(project: str, root_dir: str = "") -> bool:
        """新建项目（root_dir 非空时绑定该目录为工作目录）。"""
        if not project:
            return False
        return _call("_on_new_project_created", project, root_dir)

    def submit(name: str) -> bool:
        """新建或切换（命中已有项目则切换，否则新建）——工具条输入框语义。"""
        if not name:
            return False
        return _call("_on_header_new_project", name)

    def archive(project: str) -> bool:
        if not project:
            return False
        return _call("_on_archive_project", project)

    def delete(project: str) -> bool:
        """永久删除项目（会话/工作目录/偏好关联数据）。"""
        if not project:
            return False
        fn = getattr(host, "_on_delete_project", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(project))
        except Exception as e:
            logger.warning(f"[Capability] 项目操作 _on_delete_project 失败: {e}")
            return False

    def export_archive(project: str) -> bool:
        if not project:
            return False
        return _call("_on_export_project", project)

    def import_archive() -> bool:
        return _call("_on_import_project")

    def open_folder(project: str, root_dir: str = "") -> bool:
        if not project:
            return False
        return _call("_on_open_project_folder", project, root_dir)

    def drop_file(file_path: str) -> bool:
        if not file_path:
            return False
        return _call("_on_project_file_dropped", file_path)

    def drop_folder(folder_path: str) -> bool:
        if not folder_path:
            return False
        return _call("_on_project_folder_dropped", folder_path)

    def pick_folder() -> bool:
        return _call("_on_project_open_folder_btn")

    def edit(project: str) -> str | None:
        """弹出项目设置，返回最终项目名，供历史页迁移偏好。"""
        fn = getattr(host, "_on_edit_project", None)
        return fn(project) if project and callable(fn) else None

    def rename(old_name: str, new_name: str) -> bool:
        """更新 SQLite 项目归属和工作目录键，并刷新项目树数据。"""
        history = _history()
        rename_fn = getattr(history, "rename_project", None)
        if not callable(rename_fn) or not rename_fn(old_name, new_name):
            return False
        notify = getattr(host, "_on_project_renamed", None)
        if callable(notify):
            try:
                notify(old_name, new_name)
            except Exception as e:
                logger.warning(f"[Capability] 刷新重命名项目状态失败: {e}")
        return True

    return {
        "switch": switch,
        "create": create,
        "submit": submit,
        "archive": archive,
        "delete": delete,
        "export_archive": export_archive,
        "import_archive": import_archive,
        "open_folder": open_folder,
        "drop_file": drop_file,
        "drop_folder": drop_folder,
        "pick_folder": pick_folder,
        "edit": edit,
        "rename": rename,
    }


# ──────────────────── 团队历史会话 ────────────────────


def _team_member_open(host: Any):
    """允许访问同队成员。跨团队跳转必须和当前会话中真实来信的完整路由相符。"""

    def open_member(
        session_id: str, *, label: str = "", run_id: str = "", expected_session_id: str = "", mail_id: str = ""
    ) -> bool:
        from ..dependencies import teams, tools_team_members

        session = host.session_manager.get_current_session()
        current = getattr(session, "session_id", "")
        if not current or (expected_session_id and expected_session_id != current):
            return False
        manager = teams()
        team = tools_team_members.session_team_meta(session).get("run_id") or manager.get_member_run_id(current)
        if (not session_id and "@" not in label) or session_id == current:
            return False

        def verified_letter():
            # 旧标签只允许在同一活动团队内唯一匹配。离队或跨团队需要原信和双方的完整身份。
            if not mail_id or not run_id or not session_id or current != expected_session_id:
                return False
            former = (getattr(session, "metadata", None) or {}).get("past_team_runs")
            for msg in reversed(getattr(session, "messages", ()) or ()):
                if not isinstance(msg, dict) or msg.get("role") != "user" or msg.get("_hook_event") != "TeamMail":
                    continue
                route = msg.get("_team_mail")
                if not isinstance(route, dict) or route.get("id") != mail_id:
                    continue
                recipient = route.get("to_run_id")
                if (
                    route.get("from_window") == session_id
                    and route.get("from_run_id") == run_id
                    and route.get("from_agent") != "user"
                    and route.get("to_window") == current
                    and recipient
                    and (recipient == team if team else isinstance(former, list) and recipient in former)
                ):
                    return True
            return False

        if not team or (run_id and run_id != team):
            if not verified_letter():
                return False
            team = run_id

        def candidates():
            for member in manager.get_members(run_id=team) or ():
                if (member.get("run_id") or team) == team:
                    yield member
            # 重启后还未绑定的成员可能只在会话历史中。只读元数据，不解压消息。
            for record in _history().get_team_sessions_by_run_id(team) or ():
                if (record.get("team_run_id") or team) == team:
                    yield {"window_id": record.get("session_id"), "agent_name": record.get("agent_name")}

        matches = set()
        for member in candidates():
            sid = member.get("window_id")
            if not sid or sid == current:
                continue
            if session_id:
                if sid == session_id:
                    matches.add(sid)
                    break
            elif tools_team_members.member_ident_matches(member, label):
                matches.add(sid)
        if not matches and session_id and verified_letter():
            # 优先正常成员跳转。只在发件人已离队且记录仍可见时打开原始普通会话。
            record = _history().peek_session_record(session_id)
            if not isinstance(record, dict) or record.get("session_id") != session_id or record.get("team_run_id"):
                return False
            metadata = record.get("metadata") or {}
            previous = metadata.get("past_team_runs")
            if metadata.get("team") or not isinstance(previous, list) or run_id not in previous:
                return False
            if manager.get_member_run_id(session_id):
                return False
            host._on_team_member_selected(record)
            return True
        # 旧标识的四位后缀可能重合。绝不能用同名的新会话代替缺失的会话。
        if len(matches) != 1:
            return False
        target = matches.pop()
        select = getattr(host.window(), "_select_team_member", None)
        if callable(select):
            select(target)
        else:
            host._on_team_member_selected({"session_id": target, "team_run_id": team})
        return True

    return open_member


def _team_session(host: Any):
    """团队历史会话动作（副作用跨窗口：spawn_tab / 批量归档）。"""

    def restore(run_id: str) -> bool:
        fn = getattr(host, "_on_team_restore_requested", None)
        if not callable(fn) or not run_id:
            return False
        try:
            fn(run_id)
        except Exception as e:
            logger.warning(f"[Capability] 团队会话恢复失败 run={run_id}: {e}")
            return False
        return True

    def archive(run_id: str) -> bool:
        fn = getattr(host, "_on_team_archive_requested", None)
        if not callable(fn) or not run_id:
            return False
        try:
            fn(run_id)
        except Exception as e:
            logger.warning(f"[Capability] 团队会话归档失败 run={run_id}: {e}")
            return False
        return True

    def enter_member(member_record: dict, message_id: str = "") -> bool:
        fn = getattr(host, "_on_team_member_selected", None)
        if not callable(fn) or not isinstance(member_record, dict):
            return False
        try:
            fn(member_record, message_id=message_id)
        except Exception as e:
            logger.warning(f"[Capability] 进入团队成员会话失败: {e}")
            return False
        return True

    from .team_controls import team_controls

    return {"restore": restore, "archive": archive, "enter_member": enter_member, **team_controls(host)}


# ──────────────────── 注册 ────────────────────


def register(registry) -> None:
    """把本模块的能力注册到 ui surface。"""
    registry.register("session.history", _session_history, surface="ui", owner="qt_frontend")
    registry.register("session.history.write", _session_history_write, surface="ui", owner="qt_frontend")
    registry.register("session.manage", _session_manage, surface="ui", owner="qt_frontend")
    registry.register("project.read", _project_read, surface="ui", owner="qt_frontend")
    registry.register("project.workspace_dialog", _project_workspace_dialog, surface="ui", owner="qt_frontend")
    registry.register("project.write", _project_write, surface="ui", owner="qt_frontend")
    registry.register("team.member.open", _team_member_open, surface="ui", owner="qt_frontend")
    registry.register("team.session", _team_session, surface="ui", owner="qt_frontend")
