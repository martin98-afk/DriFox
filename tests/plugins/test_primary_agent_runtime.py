"""运行时选择与真实主工作线程行为。仅替换网络请求，审批、收尾和消息组装走宿主。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
from plugins.conversation_engine.registries import agent_runtime_registry as runtimes
from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
from plugins.foundation.utils.config import Settings
from tools.eol_guard import write_text_keep_eol


@pytest.fixture
def drivers():
    assert "fox-runtime" in {row["value"] for row in runtimes.runtime_options()}
    return runtimes.AgentRuntimeRegistry.get_instance().drivers()


def test_session_overrides_global_and_missing_runtime_keeps_history(drivers, monkeypatch):
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg.llm_agent_runtime, "value", "fox-runtime")
    a = SimpleNamespace(metadata={})
    b = SimpleNamespace(metadata={"agent_runtime": "builtin"})
    assert runtimes.resolve_runtime(a) is drivers["fox-runtime"]
    assert runtimes.resolve_runtime(b) is drivers["fox-runtime"]
    a.metadata["agent_runtime"] = "missing"
    assert runtimes.resolve_runtime(a) is drivers["fox-runtime"]
    assert a.metadata["agent_runtime"] == "missing"
    with pytest.raises(ValueError):
        runtimes.AgentRuntimeRegistry().register(SimpleNamespace(id="builtin"))


def test_runtime_refresh_rollback_and_unload(tmp_path, plugin_enabled):
    restore = plugin_enabled("probe-runtime")
    registry = runtimes.AgentRuntimeRegistry()
    loader = RuntimeComponentLoader("agent_runtimes", registry)
    entry = tmp_path / "probe-runtime" / "agent_runtimes" / "driver.py"
    entry.parent.mkdir(parents=True)
    source = (
        "class Driver:\n    id='probe'\n    label='first'\n    def create_session(self, config, services): pass\n"
        "def register(registry): registry.register(Driver())\n"
    )
    try:
        write_text_keep_eol(entry, source)
        assert loader.scan_roots([tmp_path]) == {"probe-runtime"}
        pinned = registry.drivers()["probe"]
        write_text_keep_eol(entry, source.replace("first", "second"))
        assert loader.reload_plugin("probe-runtime")
        assert pinned.label == "first" and registry.drivers()["probe"].label == "second"
        write_text_keep_eol(entry, source.replace("id='probe'", "id='builtin'"))
        assert not loader.reload_plugin("probe-runtime")
        assert registry.drivers()["probe"].label == "second"
        loader.unload_plugin("probe-runtime")
        assert registry.drivers() == {}
    finally:
        restore()


def test_duplicate_call_and_argument_change_rejected(monkeypatch):
    from plugins.conversation_engine.core.conversation import runtime_connection as port

    entry = object()
    monkeypatch.setattr(port, "tools_registry", lambda: {"test": entry})
    conn = port.RuntimeConnection(
        None,
        messages=[],
        session_messages=[],
        llm_config={},
        tools=[],
        session_id="test",
        permission_cache=None,
        permission_check_callback=None,
        tool_executor=None,
        tool_start_callback=Mock(),
    )
    conn._entries["test"] = entry
    conn._session_events = SimpleNamespace(allowed_tools=None, turn_id="round")
    conn._calls["id"] = ("test", {"a": 1})
    conn._host_permission = Mock(return_value=True)
    conn._execute_tool = Mock(return_value=(None, "ok", True))
    assert not conn._invoke("id", "test", {"a": 2})["ok"]
    assert conn._invoke("id", "test", {"a": 1})["ok"]
    assert not conn._invoke("id", "test", {"a": 1})["ok"]
    conn._execute_tool.assert_called_once()


def test_default_and_plugin_absence_preserve_user_choice(drivers, monkeypatch):
    setting = Settings.get_instance().llm_agent_runtime
    assert setting.defaultValue == "fox-runtime"
    monkeypatch.setattr(setting, "value", "")
    session = SimpleNamespace(metadata={})
    assert runtimes.resolve_runtime(session) is drivers["fox-runtime"]
    monkeypatch.setattr(setting, "value", "builtin")
    assert runtimes.resolve_runtime(session) is drivers["fox-runtime"]
    assert runtimes.resolve_runtime(session, override="fox-runtime") is drivers["fox-runtime"]
    monkeypatch.setattr(setting, "value", "fox-runtime")
    assert "builtin" not in drivers
    monkeypatch.setattr(runtimes, "_available", lambda: {})
    with pytest.raises(RuntimeError, match="Fox Runtime"):
        runtimes.resolve_runtime(session)
    assert setting.value == "fox-runtime" and session.metadata == {}


@pytest.mark.parametrize(
    "global_id,override,expected",
    [
        ("fox-runtime", "", "fox-runtime"),
        ("fox-runtime", "builtin", "fox-runtime"),
        ("builtin", "", "fox-runtime"),
        ("builtin", "fox-runtime", "fox-runtime"),
    ],
)
def test_isolated_plugin_session_respects_policy(drivers, monkeypatch, global_id, override, expected):
    from plugins.conversation_engine.core.conversation.engine_session import EngineSessionImpl

    monkeypatch.setattr(Settings.get_instance().llm_agent_runtime, "value", global_id)
    session = EngineSessionImpl(
        "example", lambda: {"模型名称": "local-test"}, permission_strategy="auto_deny", agent_runtime=override
    )
    seen = []

    def reply(worker, messages, use_cache):
        seen.append(
            (
                worker._owner.agent_runtime.id,
                worker.runtime_temporary,
                worker.runtime_isolated,
                worker._hook_policy_id,
                worker.permission_check_callback("write", {}),
            )
        )
        worker._response_chunks.append("完成")
        worker._response_content_blocks.append({"type": "text", "text": "完成"})
        return False, False

    from plugins.conversation_engine.core.conversation.model_service import SessionModel

    monkeypatch.setattr(SessionModel, "_make_api_call", reply)
    try:
        result = session.turn(user="开始", timeout=2)
        assert result.ok and result.text == "完成"
        assert seen == [(expected, True, True, "none", "deny")]
    finally:
        session.cleanup()


def test_missing_default_reports_error_without_inference(monkeypatch):
    from plugins.conversation_engine.core.conversation.engine_session import EngineSessionImpl

    monkeypatch.setattr(runtimes, "_available", lambda: {})
    infer = Mock()
    monkeypatch.setattr(ModelExchange, "_make_api_call", infer)
    session = EngineSessionImpl("example", lambda: {"模型名称": "local-test"}, permission_strategy="auto_deny")
    try:
        result = session.turn(user="开始", timeout=2)
        assert result.error and "Fox Runtime" in result.error
        infer.assert_not_called()
    finally:
        session.cleanup()


def test_selection_and_unloaded_plugin_share_resolution(monkeypatch):
    from plugins.qt_frontend.dependencies import agent_runtimes as service

    drivers = {"fox-runtime": SimpleNamespace(label="Fox Runtime", id="fox-runtime")}
    monkeypatch.setattr(runtimes, "_available", lambda: drivers)
    session = SimpleNamespace(session_id="a", metadata={"agent_runtime": "builtin"})
    assert service.selection("builtin", session.metadata)["value"] == "fox-runtime"
    assert not service.set_session_choice(session, "b", "")
    with pytest.raises(ValueError):
        service.set_session_choice(session, "a", "removed")
    drivers["third"] = SimpleNamespace(label="Third", id="third")
    assert service.set_session_choice(session, "a", "third")
    assert runtimes.resolve_runtime(session) is drivers.pop("third")
    assert "Fox Runtime" in service.selection("builtin", session.metadata)["labels"]["third"]
    assert session.metadata["agent_runtime"] == "third"
    assert service.set_session_choice(session, "a", "")
    assert not session.metadata


@pytest.mark.parametrize("blocked", [True, False])
def test_fox_native_hook_and_approval_order(tmp_path, drivers, blocked):
    from threading import Event
    from plugins.conversation_engine.contracts.agent_runtime import RuntimeServices

    (tmp_path / "proof.txt").write_bytes(b"native-result")
    calls = []
    events = []
    closed = Event()
    errors = []

    def hook(event, data):
        calls.append(event)
        if event == "PreToolUse" and blocked:
            return dict(blocked="blocked-by-hook")
        if event == "PostToolUse":
            assert "native-result" in data["content"]
            return dict(content="hooked-result")
        return {}

    def authorize(cid, name, args):
        calls.append("authorize")
        assert (cid, name, args) == ("t", "read", {"path": "proof.txt"})
        return dict(ok=True)

    def complete(messages, tools):
        if len(messages) == 1:
            return dict(text="", usage={}, calls=[dict(id="t", name="read", arguments={"path": "proof.txt"})])
        assert ("blocked-by-hook" if blocked else "hooked-result") in messages[-1]["content"]
        return dict(text="finished", usage={}, calls=[])

    def close(error=""):
        errors.append(error)
        closed.set()

    external = Mock(side_effect=AssertionError("native tool forwarded to host"))
    port = RuntimeServices(events.append, external, authorize, lambda: False, None, complete, list, close, hook)
    cfg = dict(
        session_id="test",
        turn_id="1",
        temporary=True,
        state={},
        cwd=str(tmp_path),
        messages=[dict(role="user", content="read")],
        tools=[dict(name="read")],
        native=["read"],
    )
    session = drivers["fox-runtime"].create_session(cfg, port)
    session.start()
    try:
        assert closed.wait(5)
        assert errors == [""]
        external.assert_not_called()
        assert calls == [
            "PreAssistantMessage",
            "PostAssistantMessage",
            "PreToolUse",
            *(() if blocked else ("authorize", "PostToolUse")),
            "PreAssistantMessage",
            "PostAssistantMessage",
            "Stop",
        ]
        results = [e for e in events if e["type"] == "result"]
        assert len(results) == 1 and results[0]["ok"] is not blocked
    finally:
        session.dispose()
