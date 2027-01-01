# -*- coding: utf-8 -*-
"""system-subagent UI 组件入口

三块载体 + 一份宿主运行时：

1. **窗口宿主**：``SubAgentHost`` 将每个窗口的子任务视图注册到 ``WindowServiceRegistry``
   （key = ``subagent``），任务管理器随父连接存活，工具直接消费服务。
2. **运行区**：``register_card_inline_panel`` 注册消息卡内嵌运行面板，由
   ``SubAgentRunBridge`` 把该窗口管理器的事件投影到最新 assistant 卡片上（迁卡语义同任务看板）。
3. **会话卡**：``card:floating (container="right")`` 注册子智能体会话面板，
   数据经 ``SubAgentSessionService`` 灌入（主程序只调服务，不持有卡片实例）。

模块级 ``_host`` / ``_bridge`` 必须活到插件卸载：它们持有视图订阅。
"""

from loguru import logger

from .history_loader import load_history_items
from .host import SubAgentHost
from .model_profiles_card import ModelProfilesCard
from .run_bridge import PANEL_ID, SubAgentRunBridge
from .run_panel import SubAgentRunPanel
from .session_card import SubAgentSessionCard
from .session_service import CARD_ID, SubAgentSessionService

_PLUGIN_NAME = "system-subagent"

__all__ = ["SubAgentHost", "SubAgentRunBridge", "SubAgentRunPanel", "SubAgentSessionCard", "register_ui", "unload_ui"]

_host = None
_bridge = None


def _load_in_background(*args, **kwargs):
    from drifox_zero.sdk import pool_for

    pool = pool_for(_PLUGIN_NAME, surface="ui")
    if pool is None:
        raise RuntimeError("后台能力池未就绪")
    return pool["task.background"](*args, **kwargs)


def register_ui(registry) -> None:
    """窗口宿主 + 内嵌运行面板 + 会话卡浮动卡 + 会话服务。"""
    global _host, _bridge
    try:
        registry["ui.slots"](
            "register",
            slot="message:inline",
            entry_id=PANEL_ID,
            widget_class=SubAgentRunPanel,
            order=110,
            metadata={"title": "子代理", "role": "assistant"},
            history_loader=lambda batch, host: load_history_items(batch, host, background=_load_in_background),
        )
    except Exception as e:  # noqa: BLE001 - 注册失败不拖垮宿主
        logger.warning(f"[system-subagent] 运行面板注册失败: {e}")
        return
    try:
        from .mail_quote import register_mail_quote_renderer

        register_mail_quote_renderer(registry)
        from .turn_divider import render_input, render_turn

        registry["ui.slots"](
            "register",
            slot="message:content",
            entry_id="subagent_turn",
            render_func=render_turn,
            priority=20,
            metadata={"description": "子代理任务轮次、说明和执行状态"},
        )
        registry["ui.slots"](
            "register",
            slot="message:content",
            entry_id="subagent_input",
            render_func=render_input,
            priority=20,
            metadata={"description": "子代理执行中补充的任务说明"},
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 子代理消息引用段渲染器注册失败: {e}")
    try:
        registry["ui.slots"](
            "register",
            slot="card:floating",
            entry_id=CARD_ID,
            widget_class=SubAgentSessionCard,
            container="right",
            title="子代理会话",
            default_visible=False,
            metadata={"hide_sidebar": True},
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 会话卡注册失败: {e}")
    try:
        from drifox_zero.sdk import pool_for

        registry.publish_service(
            "service.system-subagent:subagent_session",
            pool_for(surface="ui"),
            SubAgentSessionService(registry),
            methods=("show", "hide"),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 会话服务注册失败: {e}")
    try:
        _host = SubAgentHost(registry)
        _host.start()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 窗口宿主启动失败，子代理不可用: {e}")
        _host = None
    try:
        _bridge = SubAgentRunBridge(registry, _host)
        _bridge.start()
        logger.info("[system-subagent] 运行面板与会话卡已注册，窗口宿主已启动")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 运行面板桥接启动失败: {e}")
        _bridge = None
    try:
        from .profile_choices import register_profile_choices

        register_profile_choices()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 档案选项服务注册失败: {e}")
    try:
        registry["ui.slots"](
            "register",
            slot="settings:plugins",
            entry_id="model_profiles",
            title="模型档案",
            widget_class=ModelProfilesCard,
            priority=30,
            metadata={
                "description": "管理子代理和团队成员使用的模型档案",
                "search_items": ModelProfilesCard.search_items,
            },
        )
        if "ui.events" in registry:
            registry["ui.events"]()["subscribe"]("plugin.config.changed", ModelProfilesCard.sync_assistant_changes)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 模型档案设置卡注册失败: {e}")
    try:
        from .command_handler import register_commands

        register_commands()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] /subagents 命令注册失败: {e}")


def unload_ui(registry) -> None:
    """停心跳、解绑窗口视图、注销命令处理器、摘除面板。"""
    global _host, _bridge
    try:
        from .command_handler import unregister_commands

        unregister_commands()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[system-subagent] 命令注销失败: {e}")
    if _bridge is not None:
        try:
            _bridge.stop()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-subagent] 桥接停止失败: {e}")
        _bridge.deleteLater()
        _bridge = None
    if _host is not None:
        try:
            _host.stop()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-subagent] 窗口宿主停止失败: {e}")
        _host.deleteLater()
        _host = None
    logger.info("[system-subagent] 运行面板已卸载")
