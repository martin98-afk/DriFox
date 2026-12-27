"""运行期 provider 更新、声明收紧、资源解绑及旧服务键的授权边界。"""

from types import SimpleNamespace

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.contracts.manifest_schema import validate_manifest
from plugins.extension_host.managers.plugin_manager import PluginManager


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
    from plugins.qt_frontend import ui_plugin_registry as ui

    host = SimpleNamespace(_build_ui_services=lambda: {"secret": 1})
    monkeypatch.setattr(ui, "_capabilities_for", lambda *_: None)
    ctx = ui.callback_context("demo", host, {"capabilities": "stale", "services": {"secret": 1}})
    assert "capabilities" not in ctx and ctx["services"] == {}


def test_only_the_reloaded_surface_releases_resources():
    reg = CapabilityRegistry()
    calls = []
    for surface in ("ui", "tool"):
        reg.register("session.read", lambda _: object(), surface=surface)
    ui, tool = (
        reg.build_pool(surface=surface, host=None, plugin="demo", declared={"session.read"})
        for surface in ("ui", "tool")
    )
    ui.on_dispose(lambda: calls.append("ui"))
    tool.on_dispose(lambda: calls.append("tool"))
    original = tool["session.read"]
    reg.release_plugin("demo", surface="ui")
    assert calls == ["ui"] and not ui
    assert reg.build_pool(surface="tool", host=None, plugin="demo", declared={"session.read"}) is tool
    assert tool["session.read"] is original
    reg.release_plugin("demo")
    assert calls == ["ui", "tool"] and not tool


def test_unrelated_registration_keeps_lazy_values():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: object())
    reg.register("session.read", lambda _: object(), legacy_key="read")
    pool = reg.build_pool(surface="ui", plugin="demo", host=object(), declared={"session.read"})
    original, legacy = pool["session.read"], pool.legacy("read", "session.read")
    reg.register("session.write", lambda _: object())
    assert pool["session.read"] is original
    assert pool.legacy("read", "session.read") is legacy


def test_late_provider_result_cannot_escape_after_release():
    reg = CapabilityRegistry()

    def revoked_during_resolution(_):
        reg.release_plugin("demo")
        return "stale"

    reg.register("session.read", revoked_during_resolution)
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared={"session.read"})
    with pytest.raises(CapabilityDenied):
        pool["session.read"]
    assert not pool and pool.declared() == set()


def test_requirement_preflight_is_lazy():
    reg = CapabilityRegistry()
    calls = []
    reg.register("session.read", lambda _: calls.append(1) or "read")
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared={"session.read"})
    with pytest.raises(CapabilityDenied):
        pool.require("session.read", "session.write")
    assert not calls
    assert pool.require("session.read") == {"session.read": "read"}
    assert calls == [1]


def test_delayed_watch_event_does_not_reload_disabled_code(plugin_reload_host, monkeypatch):
    from drifox_zero.kernel import get_reloader_registry
    from tools.eol_guard import write_text_keep_eol

    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "disabled"
    (root / ".drifox-plugin").mkdir(parents=True)
    (root / "skills").mkdir()
    write_text_keep_eol(root / ".drifox-plugin/plugin.json", '{"name":"disabled","capabilities":["session.read"]}')
    calls = []
    get_reloader_registry().register("skills", lambda ctx: calls.append(ctx.plugin_name) or True)
    monkeypatch.setattr(pm, "_get_disabled_set", lambda: {"disabled"})
    pm.rescan_plugin("disabled")
    assert not svc._do_single_reload("disabled", "skills")["skills"]
    assert not svc._do_single_reload("__NEW__", "disabled")["skills"]
    assert not calls
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "read")
    assert "session.read" not in reg.build_pool(surface="ui", host=None, plugin="disabled")


def test_status_explains_block_without_constructing_a_provider():
    reg = CapabilityRegistry()
    calls = []
    reg.register("session.read", lambda _: calls.append(1), surface="tool")
    pool = reg.build_pool(surface="tool", plugin="demo", host=None, declared={"session.read", "ui.notify"})
    assert pool.status("ui.notify") == "unsupported_surface"
    assert pool.status("session.read") == "available"
    assert pool.status("session.write") == "undeclared"
    assert pool.status("typo") == "unknown"
    reg.unregister("session.read")
    assert pool.status("session.read") == "unavailable"
    with pytest.raises(CapabilityDenied) as error:
        pool.require("session.read")
    assert error.value.reason == "unavailable"
    reg.release_plugin("demo")
    assert pool.status("session.read") == "disposed"
    assert not calls


@pytest.mark.parametrize("legacy", [False, True])
def test_unrelated_update_during_provider_resolution_does_not_revoke_value(legacy):
    reg = CapabilityRegistry()

    def register_other(_):
        reg.register("session.write", lambda _: None)
        return object()

    reg.register("session.read", register_other)
    if legacy:
        reg.register("session.read", register_other, legacy_key="read")
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared={"session.read"})

    def read():
        return pool.legacy("read", "session.read") if legacy else pool["session.read"]

    assert read() is read()


@pytest.mark.parametrize("legacy", [False, True])
def test_replaced_provider_cannot_publish_its_result(legacy):
    reg = CapabilityRegistry()
    alias = "read" if legacy else ""

    def replace_self(_):
        reg.register("session.read", lambda _: "fresh", legacy_key=alias)
        return "stale"

    reg.register("session.read", replace_self)
    if legacy:
        reg.register("session.read", replace_self, legacy_key=alias)
    pool = reg.build_pool(surface="ui", plugin="demo", host=None, declared={"session.read"})

    def read():
        return pool.legacy("read", "session.read") if legacy else pool["session.read"]

    with pytest.raises(CapabilityDenied):
        read()
    assert read() == "fresh"
