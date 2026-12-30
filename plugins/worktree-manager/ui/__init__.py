# -*- coding: utf-8 -*-
"""worktree-manager 插件 UI 注册入口

职责：
- 注册左侧边栏「工作树」卡片
- 注册 WorktreeService（主程序门面查询：会话联动 + 分支标签）
- 注册标题栏分支标签 widget 工厂（slot="branch"）
"""
from loguru import logger

from .service import WorktreeService

_PLUGIN_NAME = "worktree-manager"

__all__ = ["WorktreeService", "register_ui"]


def _create_page(parent=None):
    from .worktree_page import SystemWorktreePage

    return SystemWorktreePage(parent=parent)


def register_ui(registry) -> None:
    slots = registry["ui.slots"]
    available = {row["id"] for row in slots("list")} if slots else set()
    try:
        slots(
            "register",
            slot="card:floating",
            entry_id=_PLUGIN_NAME,
            title="工作树",
            widget_class=_create_page,
            container="left",
            metadata={"sidebar_group": "custom"},
        )
        logger.info("[worktree-manager] 已注册左侧工作树卡片")
    except Exception as e:
        logger.warning(f"[worktree-manager] 注册工作树卡片失败: {e}")
    try:
        # 服务：主程序 5 个门面方法的实现体
        service = WorktreeService()
        from drifox_zero.sdk import pool_for

        registry.publish_service(
            "service.worktree-manager:worktree",
            pool_for(surface="ui"),
            service,
            methods=(
                "get_current_worktree_path", "get_session_worktree_kwargs", "on_session_loaded",
                "switch_to_worktree", "restore_main_repo", "invalidate_branch_cache",
                "refresh_composer_entries", "update_branch", "on_branch_detected", "copy_branch_state",
            ),
        )
        # 工具侧切换请求通道：manage_worktree(switch) 经 bridge 投递到主线程执行
        from .service import _install_switch_receiver

        _install_switch_receiver(service)
        # 标题栏分支标签：窗口 build 时经 get_titlebar_widget("branch") 装配
        from .branch_chip import BranchChip

        if "titlebar:widget" in available:
            slots(
                "register",
                slot="titlebar:widget",
                entry_id="branch",
                widget_factory=lambda host: BranchChip(text="main", parent=host, service=service),
                priority=20,
            )
            logger.info("[worktree-manager] 已注册 WorktreeService + 标题栏分支标签")
    except Exception as e:
        logger.warning(f"[worktree-manager] 注册服务/分支标签失败（降级为无分支标签）: {e}")
    try:
        # 欢迎页托盘条目：勾选后由 UserPromptSubmit hook 驱动模型建树/合并
        from .independent_worktree_chip import IndependentWorktreeChip

        if "toolbar:composer_tray" not in available:
            return
        slots(
            "register",
            slot="toolbar:composer_tray",
            entry_id="independent_worktree",
            priority=10,
            payload=lambda host: IndependentWorktreeChip(host),
        )
        logger.info("[worktree-manager] 已注册欢迎页独立工作树复选框")
    except Exception as e:
        logger.warning(f"[worktree-manager] 注册独立工作树复选框失败: {e}")
