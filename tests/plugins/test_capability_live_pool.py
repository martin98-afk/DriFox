"""运行期 provider 更新、声明收紧、资源解绑及旧服务键的授权边界。"""

from types import SimpleNamespace

import pytest

from app.plugins.capabilities.pool import CapabilityDenied
from app.plugins.capabilities.registry import CapabilityRegistry
from app.plugins.contracts.manifest_schema import validate_manifest
from app.plugins.managers.plugin_manager import PluginManager


@pytest.mark.parametrize("host", [None, "window"])
def test_warm_pool_tracks_provider_replacement_and_removal(host):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "v1")
    args = dict(surface="ui", plugin="demo", host=host, declared={"session.read"})
    pool = reg.build_pool(**args)
    assert pool["session.read"] == "v1"
    reg.register("session.read", lambda _: "v2")
    assert reg.build_pool(**args)["session.read"] == "v2"
    assert pool["session.read"] == "v2"
    reg.unregister("session.read", surface="ui")
    assert "session.read" not in pool
    with pytest.raises(CapabilityDenied):
        pool["session.read"]


def test_legacy_requires_its_real_grant_even_when_warm():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "read")
    reg.register("session.write", lambda _: "write")
    reg.register("session.write", lambda _: "special", legacy_key="save")
    view = reg.build_pool(plugin="x", surface="ui", host=None, declared={"session.read"})
    with pytest.raises(CapabilityDenied):
        view.legacy("save", "session.read")
    full = reg.build_pool(plugin="x", surface="ui", host=None, declared=None)
    assert full.legacy("save", "session.write") == "special"
    with pytest.raises(CapabilityDenied):
        full.legacy("save", "session.read")
    reg.unregister("session.write", surface="ui")
    reg.register("session.write", lambda _: "new")
    assert full.legacy("save", "session.write") == "new"


def test_declared_revocation_and_release_are_local(monkeypatch):
    reg = CapabilityRegistry()
    info = SimpleNamespace(manifest={"capabilities": ["session.read"]})
    monkeypatch.setattr(PluginManager, "get_instance", lambda: SimpleNamespace(get_plugin=lambda _: info))
    reg.register("session.read", lambda _: object())
    first, other = (reg.build_pool(surface="ui", host="window", plugin=name) for name in ("a", "b"))
    a, b = first["session.read"], other["session.read"]
    info.manifest["capabilities"] = []
    reg.invalidate_declared("a")
    assert not first and other["session.read"] is b
    with pytest.raises(CapabilityDenied):
        first["session.read"]
    reg.release_plugin("b")
    assert not other and a is not b


def test_invalid_capability_list_does_not_restore_api_v1_full_access():
    for value in ("session.read", None, {}, 3):
        data, warnings = validate_manifest({"name": "a", "capabilities": value})
        assert data.get("capabilities") == [] and warnings


def test_ui_pool_error_does_not_expose_host_services(monkeypatch):
    from app.plugins.registries import ui_plugin_registry as ui

    host = SimpleNamespace(_build_ui_services=lambda: {"secret": 1})
    monkeypatch.setattr(ui, "_capabilities_for", lambda *_: None)
    ctx = ui.callback_context("demo", host, {"capabilities": "stale", "services": {"secret": 1}})
    assert "capabilities" not in ctx and ctx["services"] == {}
