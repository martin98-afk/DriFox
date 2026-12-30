"""engine.stack 提供与当前宿主绑定的会话工厂。插件只传会话配置。"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from .config import ConversationConfig, PermissionStrategy, filter_interactive_tools
from .core import ConversationCore
from .execution import SessionExecution


class ConversationStackImpl:
    """对话执行栈工厂薄壳（实现 ConversationStackFactory 契约）"""

    def __init__(self, resources=None):
        self._resources = resources

    def create_core(
        self,
        get_model_config: Callable[[], Dict[str, Any]],
        agent_manager: Any = None,
        backend: Any = None,
        session_manager: Optional[Any] = None,
    ) -> ConversationCore:
        return ConversationCore.create(
            get_model_config=get_model_config,
            agent_manager=agent_manager,
            backend=backend,
            session_manager=session_manager,
        )

    def create_config(
        self, *, permission_strategy: str, hook_policy_id: str | None = None, agent_runtime: str = ""
    ) -> ConversationConfig:
        """插件执行栈使用独立审计。无效的权限策略在执行前报错。"""
        return ConversationConfig(
            permission_strategy=PermissionStrategy(permission_strategy),
            hook_policy_id=hook_policy_id,
            isolated_runtime=True,
            agent_runtime=agent_runtime,
        )

    def filter_tools(self, tools: list[dict], *, permission_strategy: str) -> list[dict]:
        return filter_interactive_tools(tools, PermissionStrategy(permission_strategy))

    def create_executor(
        self,
        core: ConversationCore,
        config: Optional[ConversationConfig] = None,
        agent_manager: Any = None,
    ) -> SessionExecution:
        return SessionExecution(
            core=core,
            config=config if config is not None else self.create_config(permission_strategy="auto_deny"),
            tool_resources=self._resources,
            agent_manager=agent_manager,
        )
