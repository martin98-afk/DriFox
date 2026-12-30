# plugins/session_backend/core/conversation/core.py
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from .chat_session import SessionManager
from ...dependencies import builder_api
ContextBudgetAllocator = builder_api.ContextBudgetAllocator
from .config import PermissionCache


@dataclass
class ConversationCore:
    """共享对话基础设施包

    聚合对话依赖，供会话引擎统一使用。
    每个消费者拥有自己的 ConversationCore 实例，Session 互相隔离。

    历史压缩器已退役：上下文只走 ContextPipeline 的无损 tier 链，
    预算/用量查询是纯函数（plugins.context_pipeline.core.context.budget），不再需要持有实例。
    """

    session_manager: SessionManager
    permission_cache: PermissionCache
    context_builder: ContextBudgetAllocator

    @classmethod
    def create(
        cls,
        get_model_config: Callable[[], Dict[str, Any]],
        agent_manager: Any,
        backend: Any,
        session_manager: Optional[SessionManager] = None,
    ) -> "ConversationCore":
        """便捷工厂方法

        Args:
            get_model_config: 获取模型配置的回调
            agent_manager: AgentManager 实例
            backend: 后端实例
            session_manager: 外部传入的 SessionManager（如 ChatEngine 的共享管理器），
                            None 时内部创建新实例
        """
        if session_manager is None:
            session_manager = SessionManager()
        permission_cache = PermissionCache()
        context_builder = ContextBudgetAllocator(
            agent_manager=agent_manager,
            backend=backend,
        )
        return cls(
            session_manager=session_manager,
            permission_cache=permission_cache,
            context_builder=context_builder,
        )
