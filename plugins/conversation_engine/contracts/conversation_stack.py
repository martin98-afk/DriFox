# -*- coding: utf-8 -*-
"""ConversationStack 契约 — 对话执行栈的构建面声明（EP2 前置）。

对话引擎插件通过能力池提供执行栈工厂。消费插件只依赖此契约，
由发布者负责选择具体核心和执行器。签名漂移测试对照真实 create 参数集。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Protocol, runtime_checkable


@runtime_checkable
class ConversationStackFactory(Protocol):
    """对话执行栈构建契约（语义 = ConversationCore.create + ConversationExecutor）"""

    def create_core(
        self,
        get_model_config: Callable[[], Dict[str, Any]],
        agent_manager: Any = None,
        backend: Any = None,
        session_manager: Any = None,
    ) -> Any:
        """创建 ConversationCore（聚合 Compactor + PermissionCache + ContextBudgetAllocator）

        参数集与 plugins.conversation_engine.core.conversation.core.ConversationCore.create 保持一致，
        漂移由 tests/plugins/test_conversation_stack_contract.py 守卫。
        """
        ...

    def create_config(
        self, *, permission_strategy: str, hook_policy_id: str | None = None, agent_runtime: str = ""
    ) -> Any:
        """构建插件专用的隔离配置，默认跟随当前运行时。"""
        ...

    def filter_tools(self, tools: list[dict], *, permission_strategy: str) -> list[dict]:
        """按宿主权限策略过滤交互工具。"""
        ...

    def create_executor(
        self,
        core: Any,
        config: Any = None,
        tool_executor: Any = None,
        agent_manager: Any = None,
    ) -> Any:
        """创建 ConversationExecutor（统一 Worker 执行）

        参数集与 plugins.conversation_engine.core.conversation.executor.ConversationExecutor 保持一致。
        """
        ...
