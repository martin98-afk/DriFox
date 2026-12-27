"""工具运行时在窗口上下文中的能力。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from . import process_core
from ._shared_policy import tool_policy_api as _tool_policy_api

from .injection import tool_inject


def _subagent_manager(host: Any):
    """子智能体窗口服务（按 window_id 取插件注册的门面；未就绪返回 None）。

    管理器归 system-subagent 插件所有，主程序不持有实例：插件把每窗口门面
    写入 ``WindowServiceRegistry``，这里只做按窗口查询。
    """
    try:
        from ..dependencies import frontend_subagent

        return frontend_subagent(str(getattr(host, "_window_id", "") or "")) if frontend_subagent else None
    except Exception as e:  # noqa: BLE001 - 服务表不可用按未加载处理
        logger.debug(f"[Capability] 子代理服务查询失败: {e}")
        return None


def _workdir_read(host: Any):
    return lambda: host._resolve_project_workdir() or ""


def _workdir_write(host: Any):
    def set_workdir(path: str, broadcast: bool = True) -> None:
        """一次语义动作：实例缓存 + tool_executor 同步 + 团队广播 + UI 同步。

        插件不需要知道这三个内部字段存在（worktree-manager 曾自己拼这三步）。

        Args:
            broadcast: False = 不向团队窗口广播。会话级临时工作目录（独立工作树
                模式）用 False：单个会话的 worktree 不应把同团队其他窗口带走。
        """
        project = getattr(host, "_current_project", "")
        path = str(path or "")
        if project and path:
            host._current_workdir[project] = path
        backend = getattr(host, "backend", None)
        executor = getattr(backend, "tool_executor", None) if backend else None
        if executor is not None and path:
            executor.set_workdir(path)
        if path and broadcast:
            try:
                host._broadcast_team_workdir(path)
            except Exception:
                pass
        try:
            host._sync_working_directory()
        except Exception:
            pass

    return set_workdir


def _branch_refresh(host: Any):
    """刷新标题栏分支标签（git 分支名变了之后调用）。

    为什么要单独的语义能力：分支标签的检测有 30s 类级缓存
    （WorktreeService._branch_cache），切分支后缓存里还是旧分支名。
    插件自己清不到那份缓存（在别的模块），也调不到主程序的刷新入口。
    这里由宿主统一做「失效缓存 + 重新检测」，插件只需说「分支变了」。
    """

    def refresh() -> None:
        # 1) 失效分支缓存：worktree-manager 的 service 缓存与 detector 缓存
        try:
            from drifox_zero.sdk import GitWorktreeDetector

            GitWorktreeDetector._branch_cache.clear()
        except Exception:
            pass
        try:
            import sys

            mod = sys.modules.get("ui_plugin_worktree_manager.service")
            svc_cls = getattr(mod, "WorktreeService", None)
            if svc_cls is not None:
                svc_cls._branch_cache.clear()
        except Exception:
            pass

        # 2) 让宿主窗口重新检测并上屏
        backend = getattr(host, "backend", None)
        fn = getattr(host, "_update_branch", None)
        if callable(fn):
            try:
                fn()
                return
            except Exception:
                pass
        # 回退：直接走 service（宿主没有 _update_branch 时）
        try:
            import sys

            mod = sys.modules.get("ui_plugin_worktree_manager.service")
            svc_cls = getattr(mod, "WorktreeService", None)
            if svc_cls is not None:
                svc_cls().update_branch(host)
        except Exception:
            pass

    return refresh


def _project_workdir(host: Any):
    """写库式切换项目工作目录（worktree / 分支切换场景）。

    与 ``workdir.write`` 的分界：那条只改会话内状态（缓存 + executor + 广播 +
    UI 同步），进程重启即失效；本能力把改动**持久化**到 project_workdir 表。
    """

    def _mm():
        backend = getattr(host, "backend", None)
        return getattr(backend, "memory_manager", None) if backend else None

    def _resolve_project(project: str) -> str:
        return str(project or getattr(host, "_current_project", "") or "")

    def switch(project: str, path: str, *, added_by: str = "", restore_mark: bool = True) -> bool:
        """持久化项目工作目录。

        ``added_by`` / ``restore_mark`` 保留在签名里仅为兼容既有插件调用点：
        关键文档表下线后，工作目录已是单值语义，无需「登记条目标记」这类动作。
        """
        project, path = _resolve_project(project), str(path or "")
        mm = _mm()
        if mm is None or not project or not path:
            return False
        try:
            return bool(mm.set_working_directory(project, path))
        except Exception as e:
            logger.warning(f"[Capability] 切换项目工作目录失败 project={project}: {e}")
            return False

    def set_only(project: str, path: str) -> bool:
        """只持久化工作目录（与 switch 等价，保留给回主仓库场景的调用点）。"""
        return switch(project, path)

    return {"switch": switch, "set_only": set_only}


def _sync_working_directory(host: Any):
    return host._sync_working_directory


def _tool_execute(host: Any):
    from ..execution.workspace import executor_for

    scope = getattr(host, "_window_id", "")
    return lambda: executor_for(scope)


def _tool_read(host: Any):
    """工具注册表的只读查询面（不含注册/修改，那是 tool.inject）。"""

    def api() -> dict:
        from ..toolkit.registry import ToolRegistry

        reg = ToolRegistry.get_instance()
        return {
            "names": reg.names,
            "schemas": reg.schemas,
            "get": reg.get,
            "has": reg.has,
            "groups": reg.group_map,
            "is_no_prune": reg.is_no_prune,
            "is_no_offload": reg.is_no_offload,
            "is_danger": reg.get_danger,
            "is_protected": reg.is_protected,
            # 工具权限策略（tool_search 中转前的安全判定）
            "policy": _tool_policy_api(),
        }

    return api


def _tool_register(host: Any, ctx: Any):
    """运行时注册插件工具。

    source 强制 ``plugin:<name>``（不能冒充 builtin），danger 必须由插件显式
    声明；卸载/热重载时 PluginToolLoader 按 source 兜底清理，插件也可主动
    调 tool.unregister。
    """
    plugin_name = str(ctx.plugin or "")

    def register(
        name: str,
        schema: Any,
        impl: Any = None,
        danger: str = "safe",
        description: str = "",
        group: str = "",
        cn_name: str = "",
        icon: str = "",
        icon_dir: str = "",
        aliases: Any = None,
    ) -> bool:
        if not plugin_name or not name or not isinstance(schema, dict):
            return False
        try:
            from ..toolkit.registry import ToolRegistry

            return bool(
                ToolRegistry.get_instance().register(
                    name=str(name),
                    schema=schema,
                    impl=impl,
                    danger=danger,
                    description=description,
                    group=group or plugin_name,
                    cn_name=cn_name,
                    icon=icon,
                    icon_dir=icon_dir,
                    source=f"plugin:{plugin_name}",
                    aliases=list(aliases) if aliases else None,
                )
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] tool.register 失败 {name}（{plugin_name}）: {e}")
            return False

    return register


def _tool_unregister(host: Any, ctx: Any):
    """注销本插件注册的工具（只认 source 为自己）。"""
    plugin_name = str(ctx.plugin or "")

    def unregister(name: str) -> bool:
        if not plugin_name or not name:
            return False
        try:
            from ..toolkit.registry import ToolRegistry

            reg = ToolRegistry.get_instance()
            entry = reg.get(name)
            if entry is None or entry.source != f"plugin:{plugin_name}":
                return False
            return bool(reg.unregister(name))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] tool.unregister 失败 {name}（{plugin_name}）: {e}")
            return False

    return unregister


def _team_read(host: Any):
    """团队只读面（成员表 / 模板 / 任务状态）。

    暴露方法清单声明在 ``drifox_zero.capabilities.facets``，两个 surface 共用。
    派任务、改状态等写操作不在白名单内，插件访问会得到 AttributeError。
    """
    from .facets import build_facet

    return build_facet("team.read")


def register(registry) -> None:
    registry.register("subagent.run", _subagent_manager, surface="ui", owner="tool_runtime")
    registry.register("workdir.read", _workdir_read, surface="ui", owner="tool_runtime")
    registry.register("workdir.write", _workdir_write, surface="ui", owner="tool_runtime")
    registry.register("project.workdir", _project_workdir, surface="ui", owner="tool_runtime")
    registry.register("branch.refresh", _branch_refresh, surface="ui", owner="tool_runtime")
    registry.register(
        "workdir.write",
        _sync_working_directory,
        surface="ui",
        owner="tool_runtime",
        legacy_key="sync_working_directory",
    )
    registry.register("tool.execute", _tool_execute, surface="ui", owner="tool_runtime")
    registry.register("tool.read", _tool_read, surface="ui", owner="tool_runtime")
    registry.register("tool.register", _tool_register, surface="ui", owner="tool_runtime")
    registry.register("tool.unregister", _tool_unregister, surface="ui", owner="tool_runtime")
    registry.register("tool.inject", tool_inject, surface="ui", owner="tool_runtime")
    registry.register("team.read", _team_read, surface="ui", owner="tool_runtime")
    registry.register("process.policy", process_core.process_policy, surface="ui", owner="tool_runtime")
    registry.register("process.start", process_core.process_start, surface="ui", owner="tool_runtime")
