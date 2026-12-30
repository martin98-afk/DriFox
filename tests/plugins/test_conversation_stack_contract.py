# -*- coding: utf-8 -*-
"""ConversationStack 契约：声明 ConversationCore.create + SessionExecution 构建面"""


def test_contract_importable():
    from plugins.session_backend.contracts.conversation_stack import ConversationStackFactory

    assert ConversationStackFactory is not None


def test_real_conversation_core_satisfies_factory_signature():
    """真实 ConversationCore.create 的参数集 ⊆ 契约声明（签名漂移守卫）"""
    import inspect

    from plugins.session_backend.core.conversation.core import ConversationCore
    from plugins.session_backend.contracts.conversation_stack import ConversationStackFactory

    real_params = set(inspect.signature(ConversationCore.create).parameters)
    contract_params = set(inspect.signature(ConversationStackFactory.create_core).parameters)
    missing = real_params - contract_params
    assert not missing, f"ConversationCore.create 新增参数未入契约: {missing}"


def test_plugin_stack_runtime_isolated_and_policy_preserved(monkeypatch):
    import pytest
    from plugins.session_backend.core.conversation.stack_factory import ConversationStackImpl
    from plugins.runtime_bridge.connection import RuntimeConnection
    from plugins.foundation.utils.config import Settings

    stack = ConversationStackImpl()
    with pytest.raises(ValueError):
        stack.create_config(permission_strategy="unknown")
    tools = [{"function": {"name": name}} for name in ("question", "read")]
    assert stack.filter_tools(tools, permission_strategy="auto_allow") == tools[1:]
    config = stack.create_config(permission_strategy="auto_deny", hook_policy_id="taskboard_skip_stop")
    core = stack.create_core(lambda: {})
    session = core.session_manager.create_new_session()
    executor = stack.create_executor(core, config)
    monkeypatch.setattr(Settings.get_instance().llm_agent_runtime, "value", "fox-runtime")
    monkeypatch.setattr(RuntimeConnection, "start", lambda self: None)
    try:
        assert executor.execute(messages=[{"role": "user", "content": "hi"}], llm_config={}, tools=[])
        worker = executor.get_current_worker()
        assert worker is not None and worker.runtime_isolated and worker.runtime_temporary
        assert worker.agent_runtime.id == "fox-runtime"
        assert worker._hook_policy_id == "taskboard_skip_stop"
        assert worker.permission_check_callback("write", {}) == "deny"
        assert not session.metadata.get("agent_runtime")
    finally:
        executor.cleanup()


def test_stack_binds_resources_without_exposing_provider_override():
    import inspect

    from plugins.session_backend.contracts.conversation_stack import ConversationStackFactory
    from plugins.session_backend.core.conversation.stack_factory import ConversationStackImpl

    for factory in (ConversationStackImpl, ConversationStackFactory):
        params = inspect.signature(factory.create_executor).parameters
        assert set(params) == {"self", "core", "config", "agent_manager"}
