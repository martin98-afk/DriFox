"""运行时跨插件的行为约束。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_new_connection_after_broker_reload(monkeypatch):
    from drifox_zero.capabilities import bootstrap
    from plugins.approval_backend.interaction import broker
    from plugins.runtime_bridge.dependencies import broker_api
    from plugins.session_backend.dependencies import connection

    def open_connection():
        return connection.RuntimeConnection(
            None,
            messages=[],
            session_messages=[],
            llm_config={},
            tools=[],
            session_id="probe",
            permission_cache=None,
            permission_check_callback=None,
            tool_resources=None,
            tool_start_callback=None,
        )

    previous = open_connection()
    original = broker_api.ApprovalBroker

    class Replacement(original):
        pass

    try:
        with monkeypatch.context() as patch:
            patch.setattr(broker, "ApprovalBroker", Replacement)
            assert bootstrap.reload_system("approval_backend")
            assert broker_api.ApprovalBroker is Replacement
            assert type(open_connection()._approval_broker) is Replacement
            assert type(previous._approval_broker) is original
    finally:
        bootstrap.reload_system("approval_backend")


@pytest.mark.parametrize("with_policy", [False, True])
def test_shared_round_budget(with_policy):
    from plugins.runtime_bridge.execution.inference import complete
    from plugins.runtime_bridge.execution.rounds import RuntimeRounds

    owner = RuntimeRounds()
    owner._loop_policy_obj = SimpleNamespace(id="one", max_rounds=lambda cfg: 1)
    client = Mock()
    client.complete.return_value = {"text": "ok", "calls": []}
    client._session_events = SimpleNamespace(review=None, evidence=None, allowed_tools=None, closed=False)
    client.llm_config = {}
    client.session_messages = []
    owner._progress = SimpleNamespace(rounds=0)
    owner._runtime_audit = lambda: None
    policy = Mock() if with_policy else None
    if policy:
        policy.finish.return_value = ("ok", [], {})
        policy.prepare.return_value = False
    complete(owner, client, [], [], policy)
    with pytest.raises(RuntimeError, match="会话运行预算"):
        complete(owner, client, [], [], policy)
    client.complete.assert_called_once()


def test_qt_only_receives_tool_catalog():
    from plugins.qt_frontend.dependencies import tools_registry

    catalog = tools_registry()
    assert callable(catalog.get)
    for name in ("register", "clear", "unregister", "unregister_by_source", "register_schema_filter"):
        assert not hasattr(catalog, name)
    assert all(not hasattr(entry, "impl") for entry in catalog.list())


def test_settings_action_is_scoped_and_stops_on_replacement(monkeypatch):
    from threading import Event

    from plugins.extension_host.contracts.plugin_config import ToolActionPoll, ToolActionSpec
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.dependencies import settings_action
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.tool_backend.toolkit.result import ToolResult

    schemas, tools = PluginConfigRegistry(), ToolRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: schemas))
    monkeypatch.setattr(ToolRegistry, "get_instance", staticmethod(lambda: tools))
    poll = ToolActionPoll(args={"code": "{data.code}"}, interval_ms=0, max_rounds=1, stop_when={"data.state": ("ok",)})
    spec = ToolActionSpec("login", poll=poll)
    schemas.register(SimpleNamespace(plugin_name="test", fields=[SimpleNamespace(type="action", action=spec)]))
    calls = []

    def login(code=None):
        calls.append(code)
        return ToolResult(True, data={"code": "ticket", "state": "ok"})

    def register(owner):
        tools.register("login", {}, login, danger="safe", source="plugin:" + owner)

    register("other")
    assert settings_action("test", spec, Event(), Mock())[0] == "error"
    register("test")
    assert settings_action("test", ToolActionSpec("login", args={"skip": True}), Event(), Mock())[0] == "error"
    assert not calls
    assert settings_action("test", spec, Event(), Mock())[0] == "done"
    assert calls == [None, "ticket"]
    with pytest.raises(RuntimeError, match="插件已更新"):
        settings_action("test", spec, Event(), lambda _: register("other"))
    assert calls == [None, "ticket", None]


def test_scoped_runtime_selects_driver_and_consumes_each_call_once(monkeypatch):
    from plugins.runtime_bridge.execution.scoped import run_scoped
    from plugins.runtime_service.registries import agent_runtime_registry

    driver = Mock()
    monkeypatch.setattr(agent_runtime_registry, "_available", lambda: {"test-runtime": driver})
    invoke = Mock(return_value={"ok": True, "content": "ok"})
    call = dict(id="one", name="read", arguments={"path": "a"})
    complete = Mock(side_effect=[dict(calls=[call]), dict(calls=[])])
    session = Mock()

    def create(config, services):
        assert config["native"] == [] and config["temporary"]

        def start():
            services.complete([], [])
            assert not services.authorize("one", "read", {"path": "a"})["ok"]
            assert not services.invoke("one", "read", {"path": "b"})["ok"]
            assert services.invoke("one", "read", {"path": "a"})["ok"]
            assert not services.invoke("one", "read", {"path": "a"})["ok"]
            services.complete([], [])
            services.close("")

        session.start.side_effect = start
        return session

    driver.create_session.side_effect = create
    run_scoped(
        "isolated",
        [],
        [{"name": "read"}],
        config={},
        complete=complete,
        invoke=invoke,
        cancelled=lambda: False,
        max_requests=2,
        agent_runtime="test-runtime",
    )
    invoke.assert_called_once_with("one", "read", {"path": "a"})
    session.dispose.assert_called_once()


def test_model_service_preserves_signature_for_next_request():
    from plugins.model_backend.contracts.stream_sink import StreamEvent
    from plugins.runtime_bridge.dependencies import tool_requests

    stream = tool_requests.ToolStream()
    event = StreamEvent("tool_call_done", tool_call_id="first", name="read", arguments="{}", thought_signature="abc")
    reply = stream.complete([], lambda _: [event], Mock(), Mock())
    assert reply["calls"] == [{"id": "first", "name": "read", "arguments": {}}]
    messages = [dict(role="assistant", tool_calls=[dict(id="first"), dict(id="other")])]
    opened = Mock(return_value=[])
    stream.complete(messages, opened, Mock(), Mock())
    assert opened.call_args.args[0][0]["tool_calls"] == [{"id": "first", "thought_signature": "abc"}, {"id": "other"}]
