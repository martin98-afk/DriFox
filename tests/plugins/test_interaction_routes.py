"""通过 Zero 实际装配和调用交互能力，隔离宿主和桌面。"""

import json
import sys
import webbrowser
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from drifox_zero.capabilities.bootstrap import ensure_registered
from drifox_zero.capabilities.registry import CapabilityRegistry

from plugins.interaction_service import entries
from plugins.qt_frontend.loaders.webview_imports import ui_package


@pytest.fixture
def registry(monkeypatch):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    ensure_registered("ui")
    ensure_registered("tool")
    yield reg
    reg.clear()


def pool(reg, owner, *ids, side="ui"):
    return reg.build_pool(surface=side, host=None, plugin=owner, declared=set(ids))


def test_dynamic_entry_and_expiring_writer(registry, monkeypatch):
    assert entries.available()["desktop"] == "qt_frontend"
    assert entries.available()["cli"] == "cli"
    monkeypatch.setitem(registry._runtime_policies, "cli", frozenset())
    assert "cli" not in entries.available()
    writers = []

    def contribute(caps):
        submit = caps["interaction.entry.register"]
        writers.append(submit)
        submit("extra", lambda value: value + 1)

    from drifox_zero import application

    owners = ["first"]
    original = registry.build_pool
    grants = application._grants

    def build_pool(**kwargs):
        if kwargs["plugin"] == "interaction_service" and kwargs["declared"] == {"service.first:register_entries"}:
            return {"service.first:register_entries": contribute}
        return original(**kwargs)

    monkeypatch.setattr(registry, "build_pool", build_pool)
    monkeypatch.setattr(application, "implementations", lambda role: [(name, "service.first:register_entries") for name in owners])
    monkeypatch.setattr(application, "_grants", lambda name: {"interaction.entry.register"} if name in owners else grants(name))
    assert entries.launch("extra", 3) == 4
    with pytest.raises(PermissionError):
        writers[0]("stale", lambda: None)
    with pytest.raises(LookupError):
        entries.launch("missing")
    owners.append("second")
    with pytest.raises(ValueError, match="first"):
        entries.available()


def test_scoped_requests_do_not_delegate_registration(registry):
    target = "https://example.test/"
    client = pool(registry, "client", "browser.open", "browser.register", "document.preview", side="tool")
    assert "browser.register" not in client and "document.preview" not in client
    assert "browser.open" not in pool(registry, "untrusted")
    request = client["browser.open"]
    assert not request(target)
    provider = pool(registry, "provider", "browser.register")
    before, after = Mock(return_value=True), Mock(return_value=True)
    release = provider["browser.register"](before)
    assert request(target)
    before.assert_called_once_with(target, source="tool")
    provider["browser.register"](after)
    release()
    assert request(target)
    assert not request(target, source="ui")
    for invalid in ("javascript:void(0)", "https://", "file:///tmp/x.txt", "file://untrusted/test.html"):
        assert not request(invalid)
    after.assert_called_once_with(target, source="tool")
    registry.release_plugin("provider")
    assert not request(target)
    registry.release_plugin("client")
    with pytest.raises(PermissionError):
        request(target)


def test_revoking_provider_ends_route_without_restarting_consumer(registry, monkeypatch):
    request = pool(registry, "reader", "browser.open")["browser.open"]
    handler = Mock(return_value=True)
    provider = pool(registry, "provider", "browser.register")
    register = provider["browser.register"]
    register(handler)
    target = "https://example.test/"
    assert request(target)
    monkeypatch.setattr(registry, "resolve_declared", lambda name, **kwargs: frozenset())
    registry.invalidate_declared("provider")
    assert not request(target)
    handler.assert_called_once_with(target, source="ui")
    with pytest.raises(PermissionError):
        register(handler)
    pool(registry, "other", "browser.register")["browser.register"](handler)
    assert request(target)


def test_document_messages_are_serializable_and_bound_to_the_accepting_provider(registry):
    received = []

    def external_renderer(data):
        received.append(json.loads(json.dumps(data)))
        return True

    request = pool(registry, "reader", "document.preview")["document.preview"]
    register = pool(registry, "renderer", "document.preview.register")["document.preview.register"]
    register(external_renderer)
    data = {"op": "open", "id": "p", "title": "引用", "content": "读取中", "content_type": "text/plain"}
    done = {"op": "update", "id": "p", "content": "正文"}
    assert not request(done)
    assert not request({**data, "content": object()})
    assert not request({**data, "on_action": lambda: None})
    assert not request({**data, "content_type": "text/html"})
    assert not request("title", object())
    assert request(data) and request(done)
    assert not request(done)
    assert received == [data, done]
    assert request(data)
    other = Mock(return_value=True)
    register(other)
    assert not request(done)
    other.assert_not_called()
    assert request(data) and request(done)
    assert other.call_count == 2


def test_terminal_only_uses_injected_grant(registry, tmp_path):
    terminal = import_module("plugins.system-core.tools.terminal_tools")
    command = 'open "https://example.test/?a=1&b=2"'
    handler = Mock(return_value=True)
    provider = pool(registry, "provider", "browser.register")
    provider["browser.register"](handler)
    caps = pool(registry, "shell", "browser.open", side="tool")
    for cmd in ("open https://example.test && echo hi", "open $(echo x)", "open a.txt", "echo https://example.test"):
        assert not terminal._redirect_shell(cmd, tmp_path, caps)
    assert not terminal._redirect_shell(command, tmp_path, {})
    handler.assert_not_called()
    terminal._bash_impl({"workdir": tmp_path, "capabilities": caps}, command=command)
    handler.assert_called_once_with("https://example.test/?a=1&b=2", source="tool")


@pytest.mark.parametrize("name", ["system-browser", "file-tree"])
def test_real_ui_registration_and_unload(name, qapp, registry, fresh_registry, monkeypatch, tmp_path):
    original = webbrowser.open
    if name == "system-browser":
        def library(operation):
            assert operation == "data_dir"
            return str(tmp_path)

        registry.register("service.system-browser:library", lambda host, ctx: library, surface="ui", owner=name)
    assert fresh_registry.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
    try:
        package, modules = ui_package(name)
        assert webbrowser.open is original
        if name == "system-browser":
            from plugins.qt_frontend import links

            opened = Mock(return_value=True)
            monkeypatch.setattr(sys.modules[package + ".external_open"], "_open_in_browser_threadsafe", opened)
            monkeypatch.setattr(links.QDesktopServices, "openUrl", Mock(return_value=False))
            request = pool(registry, "tool", "browser.open", side="tool")["browser.open"]
            assert request("https://example.test/")
            assert links.open_link("https://example.test/ui")
            assert opened.call_args_list == [call("https://example.test/"), call("https://example.test/ui")]
            links.QDesktopServices.openUrl.assert_not_called()
        else:
            page = Mock()
            monkeypatch.setattr(modules[package], "_workbench_page", lambda: page)
            request = pool(registry, "viewer", "document.preview")["document.preview"]
            data = {"op": "open", "id": "test", "title": "preview", "content": "text", "content_type": "text/plain"}
            assert request(data)
            page.preview_readonly.assert_called_once_with(data)
    finally:
        assert fresh_registry.unload_plugin(name)
    if name == "system-browser":
        assert not request("https://example.test/")
    else:
        assert not request(data)


@pytest.mark.parametrize("side", ["tool", "ui"])
def test_tool_catalog_is_data_only(side, registry, monkeypatch):
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    tools = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: tools)
    schema = {"type": "function", "function": {"name": "sample", "parameters": {"type": "object"}}}
    assert tools.register("sample", schema, impl=lambda: None, group="test", danger="safe", source="plugin:sample")
    catalog = pool(registry, "reader", "tool.read", side=side)["tool.read"]()
    for entry in [catalog["get"]("sample"), *catalog["list"](), *next(iter(catalog["groups"]().values()))]:
        assert not hasattr(entry, "impl")
        entry.schema["function"]["parameters"].clear()
    catalog["schemas"]()[0]["function"]["parameters"].clear()
    assert tools.get("sample").schema["function"]["parameters"] == {"type": "object"}
    lookup = catalog["dispatch_info"]
    first = lookup("sample")
    assert not first.ptc_parallel and not hasattr(first, "impl") and not hasattr(first, "metadata")
    tools.get("sample").metadata["ptc_parallel"] = True
    assert lookup("sample").ptc_parallel and lookup("sample").registration is first.registration
    tools.get("sample").metadata["ordered_calls"] = True
    assert not lookup("sample").ptc_parallel
    tools.unregister("sample")
    assert lookup("sample") is None
    assert tools.register("sample", schema, impl=lambda: None, group="test", danger="safe", source="plugin:sample")
    assert lookup("sample").registration is not first.registration
