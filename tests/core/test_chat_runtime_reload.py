"""运行中的宿主可能分批收到配置、执行器和工作线程。中间版本也必须能启动对话。"""

import inspect
from types import SimpleNamespace
from unittest.mock import Mock

from plugins.conversation_engine.core.conversation import executor
from plugins.conversation_engine.core.conversation.chat_session import SessionManager
from plugins.conversation_engine.core.engines.ui import engine
from plugins.conversation_engine.registries import agent_runtime_registry as runtimes


def _engine():
    manager = SessionManager()
    manager.create_new_session()
    return engine.UIEngine(manager, lambda: {"模型名称": "local"}, tool_executor=Mock())


def test_new_engine_can_rebuild_with_previous_config(monkeypatch, qapp):
    class PreviousConfig:
        # 旧加载器只替换类属性，dataclass 已生成的构造函数仍然没有该参数。
        primary_runtime = False

        def __init__(self, permission_strategy, interactive_check_callback, hook_policy_id):
            self.permission_strategy = permission_strategy
            self.interactive_check_callback = interactive_check_callback
            self.hook_policy_id = hook_policy_id

    monkeypatch.setattr(engine, "ConversationConfig", PreviousConfig)
    assert _engine()._conversation_executor._config.primary_runtime


def test_new_executor_can_start_previous_worker(monkeypatch, qapp):
    class PreviousWorker(executor.OpenAIChatWorker):
        def __init__(self, **kwargs):
            assert "agent_runtime" not in kwargs
            super().__init__(**kwargs)
            del self.agent_runtime

        def start(self):
            self.started = True

    monkeypatch.setattr(executor, "OpenAIChatWorker", PreviousWorker)
    run = _engine()._conversation_executor
    assert run.execute([], {"模型名称": "local"}, [])
    worker = run.get_current_worker()
    assert isinstance(worker, PreviousWorker) and worker.started
    run.cleanup()


def test_runtime_is_optional_keyword_and_bound_before_start(monkeypatch, qapp):
    param = inspect.signature(executor.OpenAIChatWorker.__init__).parameters["agent_runtime"]
    assert param.kind == inspect.Parameter.KEYWORD_ONLY and param.default is None
    driver = object()
    seen = []
    monkeypatch.setattr(runtimes, "resolve_runtime", lambda session: driver)
    monkeypatch.setattr(executor.OpenAIChatWorker, "start", lambda self: seen.append(self.agent_runtime))
    run = _engine()._conversation_executor
    assert run.execute([], {"模型名称": "local"}, [])
    assert seen == [driver]
    run.cleanup()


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
