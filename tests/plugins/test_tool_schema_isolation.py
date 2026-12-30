"""注册和首次会话快照均须隔离可变参数，保留插件自定义的复制协议。"""

from plugins.tool_backend import toolkit


def _register(schema):
    registry = toolkit.ToolRegistry()
    assert registry.register("probe", schema, source="plugin:test", danger="safe")
    return registry


def test_registration_copies_shared_and_custom_values():
    calls = []

    class Custom(dict):
        def __deepcopy__(self, memo):
            calls.append(self)
            return Custom(copied=True)

    labels = ["选择", 1, None, False, 2.5]
    params = {"type": "object", "enum": labels, "other": labels, "custom": Custom()}
    params["self"] = params
    registry = _register({"function": {"name": "probe", "parameters": params}})
    stored = registry.snapshot()["probe"].schema["function"]["parameters"]
    labels.clear()
    assert stored["self"] is stored
    assert stored["enum"] is stored["other"]
    assert stored["enum"] == ["选择", 1, None, False, 2.5]
    assert isinstance(stored["custom"], Custom)
    assert stored["custom"] == {"copied": True} and len(calls) == 1


def test_first_session_schema_copy_isolates_nested_values(monkeypatch):
    labels = ["abc"]
    params = {"type": "object", "properties": {"a": {"enum": labels}, "b": {"enum": labels}}}
    registry = _register({"function": {"name": "probe", "parameters": params}})
    monkeypatch.setattr(toolkit.ToolRegistry, "_instance", registry)
    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: None)
    for attr in ("_CACHE_RESULT", "_CACHE_TIMESTAMP", "_CACHE_REGISTRY_REF", "_CACHE_AGENT_REF", "_CACHE_VERSION"):
        monkeypatch.setattr(toolkit, attr, getattr(toolkit, attr))

    properties = toolkit.get_builtin_tools_schema()[0]["function"]["parameters"]["properties"]
    assert properties["a"]["enum"] is properties["b"]["enum"]
    properties["a"]["enum"].append("local")
    assert registry.schemas()[0]["function"]["parameters"] == params
    assert toolkit.get_builtin_tools_schema()[0]["function"]["parameters"] == params
