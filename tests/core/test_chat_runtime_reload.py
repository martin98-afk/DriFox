"""运行中的宿主可能分批收到配置、执行器和工作线程。中间版本也必须能启动对话。"""

from types import SimpleNamespace
from unittest.mock import Mock

from plugins.conversation_engine.core.conversation.chat_session import SessionManager
from plugins.conversation_engine.core.engines.ui import engine
from plugins.conversation_engine.registries import agent_runtime_registry as runtimes


def _engine():
    manager = SessionManager()
    manager.create_new_session()
    return engine.UIEngine(manager, lambda: {"模型名称": "local"}, tool_executor=SimpleNamespace(get_workdir=lambda: ""))


def test_new_engine_can_rebuild_with_previous_config(monkeypatch, qapp):
    class PreviousConfig:
        # 旧加载器只替换类属性，dataclass 已生成的构造函数仍然没有该参数。

        def __init__(self, permission_strategy, interactive_check_callback, hook_policy_id):
            self.permission_strategy = permission_strategy
            self.interactive_check_callback = interactive_check_callback
            self.hook_policy_id = hook_policy_id

    monkeypatch.setattr(engine, "ConversationConfig", PreviousConfig)
    assert isinstance(_engine()._conversation_executor._config, PreviousConfig)


def test_only_provider_creates_session(monkeypatch, qapp):
    seen = []
    session = SimpleNamespace(start=lambda: seen.append("started"), interrupt=Mock(), dispose=Mock())

    def create(config, services):
        seen.append((config["session_id"], services))
        return session

    driver = SimpleNamespace(id="probe", create_session=create)
    monkeypatch.setattr(runtimes, "resolve_runtime", lambda session: driver)
    run = _engine()._conversation_executor
    assert run.execute([], {"模型名称": "local"}, [])
    assert seen[-1] == "started"
    assert run.get_current_worker()._session is session
    seen[0][1].close("")
    run.cleanup()


def test_runtime_requires_session():
    import pytest
    with pytest.raises(ValueError, match="create_session"):
        runtimes.AgentRuntimeRegistry().register(SimpleNamespace(id="old", label="old", run=Mock()))


def test_previous_settings_and_component_loader_use_registered_fox(monkeypatch):
    def previous_loader(*args, **kwargs):
        raise KeyError("未知运行时组件: agent_runtimes")

    runtimes.runtime_options()
    monkeypatch.setattr(runtimes, "base_settings", SimpleNamespace)
    monkeypatch.setattr(runtimes, "extensions_components", SimpleNamespace(warmup_component=previous_loader))
    session = SimpleNamespace(metadata={})
    assert runtimes.resolve_runtime(session).id == "fox-runtime"
    session.metadata["agent_runtime"] = "fox-runtime"
    assert runtimes.resolve_runtime(session).id == "fox-runtime"
    assert session.metadata["agent_runtime"] == "fox-runtime"
