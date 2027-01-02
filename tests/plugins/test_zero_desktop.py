"""不用主窗口、模型和全局注册表验证装配、探测和资源归还。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from plugins.extension_host.component_probe import find_missing, make_probe
from plugins.extension_host.services import ui_startup
from plugins.zero_desktop.composition import start
from tools.eol_guard import write_text_keep_eol


@pytest.mark.parametrize(("preview", "instance"), [(True, "DrifoxZeroPreview"), (False, "Drifox")])
def test_composition_passes_the_live_runtime_to_the_declared_frontend(preview, instance):
    runtime = object()
    frontend = Mock(return_value=4)
    services = {"desktop.runtime": runtime, "frontend.desktop": frontend}
    assert start(preview=preview, resolve=services.get) == 4
    frontend.assert_called_once_with(runtime=runtime, instance=instance)


@pytest.mark.parametrize("role", ["frontend.desktop", "desktop.runtime"])
def test_missing_contract_stops_before_opening_a_window(role):
    frontend = Mock()
    services = {"desktop.runtime": object(), "frontend.desktop": frontend}
    del services[role]
    with pytest.raises(RuntimeError, match=role):
        start(preview=True, resolve=services.get)
    frontend.assert_not_called()


def plugin(name, **kwargs):
    return SimpleNamespace(
        name=name,
        components={"tools": True, "providers": True, "ui": True, "agents": True},
        load_blocked=kwargs.get("blocked", False),
        disabled_by_user=kwargs.get("disabled", False),
    )


def test_component_probe_batches_only_one_pass_and_respects_gates():
    sources = Mock(side_effect=[{"a"}, {"b"}, set(), {"a"}])
    single = Mock(return_value=True)
    plugins = [plugin("a"), plugin("b"), plugin("off", disabled=True), plugin("old", blocked=True)]
    disabled = {"a:ui", "b:providers"}

    def scan():
        return find_missing(plugins, disabled, make_probe(sources, single, pytest.fail))

    assert scan() == {"a": ["tools"]}
    assert sources.call_args_list == [call("providers"), call("tools")]
    single.assert_called_once_with("b", "ui")
    assert scan() == {"a": ["providers"], "b": ["tools"]}
    assert sources.call_count == 4


def test_unavailable_registry_does_not_trigger_bulk_reload():
    sources = Mock(side_effect=RuntimeError("尚未就绪"))
    errors = Mock()
    probe = make_probe(sources, lambda name, key: name != "bad", errors)
    assert find_missing([plugin("good"), plugin("bad")], set(), probe) == {"bad": ["ui"]}
    assert sources.call_count == errors.call_count == 2


def test_deferred_queue_needs_no_task_table_and_retries_only_on_failure():
    from plugins.extension_host.host import PluginHostService

    host = PluginHostService.__new__(PluginHostService)
    host._agent_manager = Mock()
    queue = Mock(spec_set=["register", "register_async", "add_order_constraint"])
    host._schedule_deferred(queue)
    assert "reload_agents" not in {c.args[0] for c in queue.register.call_args_list}
    assert call("runtime_components", "runtime_ready") in queue.add_order_constraint.call_args_list
    assert call("mcp_discover", "mcp_connect") in queue.add_order_constraint.call_args_list
    assert [c.kwargs["delay_ms"] for c in queue.register_async.call_args_list if c.args[0] == "net_preheat"] == [0]
    queue.reset_mock()
    host._retry_agents = True
    host._schedule_deferred(queue)
    [retry] = [c.args[1] for c in queue.register.call_args_list if c.args[0] == "reload_agents"]
    retry()
    host._agent_manager.reload_agents.assert_called_once_with()


def test_finish_and_destroy_release_load_once(monkeypatch):
    from plugins.extension_host.loaders import runtime_component_loader

    host = Mock()
    monkeypatch.setattr(ui_startup, "_host_service", lambda: host)
    warm = Mock()
    monkeypatch.setattr(runtime_component_loader, "warmup_component", warm)
    release = ui_startup.hold()
    assert [c.args[0] for c in warm.call_args_list] == ["context_tiers", "budget_resolvers"]
    release()
    release()
    host.resume_deferred.assert_called_once()


def test_preview_is_scoped_and_never_removes_a_replacement(monkeypatch, tmp_path):
    info = SimpleNamespace(
        name="demo", load_blocked=False, has_component=lambda c: c == "ui", manifest_warnings=[], manifest={}
    )
    state = {}
    manager = SimpleNamespace(_plugins=state, get_plugin=state.get, _scan_one_plugin_dir=lambda *a, **k: info)
    monkeypatch.setattr(ui_startup, "_manager", lambda: manager)
    with pytest.raises(ValueError):
        with ui_startup.preview(tmp_path, "wrong"):
            pytest.fail("不应接受其他插件的清单")
    with pytest.raises(RuntimeError):
        with ui_startup.preview(tmp_path, "demo"):
            assert state["demo"] is info
            raise RuntimeError("试载失败")
    assert not state
    replacement = object()
    with ui_startup.preview(tmp_path, "demo"):
        state["demo"] = replacement
    assert state["demo"] is replacement


def test_qualified_skill_only_resolves_enabled_owner(monkeypatch, tmp_path):
    from plugins.foundation import dependencies
    from plugins.foundation.utils import utils

    folder = tmp_path / "folder"
    folder.mkdir()
    write_text_keep_eol(folder / "SKILL.md", "---\nname: alias\n---\n来自指定插件")
    sources = [{"path": tmp_path, "plugin_name": "demo", "is_system": False}]
    manager = SimpleNamespace(is_initialized=lambda: True, get_skills_with_plugin=lambda: sources)
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: manager)
    monkeypatch.setattr(utils, "get_skill_by_name", lambda *args: pytest.fail("不能回退到其他插件"))
    assert (
        utils.load_skill("demo:folder")
        == utils.load_skill("demo:alias")
        == (True, "来自指定插件", str(folder.resolve()))
    )
    assert not utils.load_skill("other:alias")[0]
    sources.clear()
    assert not utils.load_skill("demo:folder")[0]


def test_composition_does_not_import_qt_or_initialize_a_model(tmp_path):
    source = """
import sys
from pathlib import Path
from drifox_zero import configure

configure(Path.cwd(), mode="zero-desktop")
from plugins.zero_desktop.composition import start
from plugins.extension_host.component_probe import find_missing
from drifox_zero.distribution import implementations

assert [owner for owner, _ in implementations("frontend.desktop")] == ["qt_frontend"]
assert [owner for owner, _ in implementations("desktop.runtime")] == ["extension_host"]
assert find_missing((), set(), None) == {}
assert "PyQt5" not in sys.modules
assert "plugins.session_backend.core.conversation.backend" not in sys.modules
assert "plugins.qt_frontend.main_widget" not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", source],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "DRIFOX_DATA_DIR": str(tmp_path)},
        check=True,
        timeout=30,
    )


def test_distribution_launches_without_the_original_application(tmp_path):
    """只装真实的产品入口，用两份最小实现验证 Zero 的角色装配。"""
    repo = Path(__file__).resolve().parents[2]
    plugins = tmp_path / "plugins"
    shutil.copytree(
        repo / "plugins/zero_desktop", plugins / "zero_desktop", ignore=shutil.ignore_patterns("__pycache__")
    )

    def provide(name, role, source):
        root = plugins / name
        (root / ".drifox-plugin").mkdir(parents=True)
        (root / "services").mkdir()
        manifest = {"name": name, "capabilities": [], "system_services": {"implements": {role: "run"}}}
        write_text_keep_eol(root / ".drifox-plugin/plugin.json", json.dumps(manifest))
        write_text_keep_eol(root / "services/__init__.py", source)

    provide(
        "test_runtime",
        "desktop.runtime",
        """
def register_system(services):
    services.provide("run", lambda key: {"steps": lambda: (1, 2, 3)}[key])
""",
    )
    provide(
        "test_display",
        "frontend.desktop",
        """
def register_system(services):
    services.provide("run", lambda runtime, instance: (tuple(runtime.steps()), instance))
""",
    )
    source = """
import sys
sys.path[:0] = sys.argv[1:3]
from drifox_zero import configure
configure(sys.argv[1], mode="zero-desktop")
from drifox_zero.application import launch
assert launch("zero-desktop", preview=True) == ((1, 2, 3), "DrifoxZeroPreview")
assert "PyQt5" not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-I", "-S", "-c", source, tmp_path, repo / "drifox-zero"],
        cwd=tmp_path,
        check=True,
        timeout=15,
    )


def test_theme_sources_follow_host_activation_and_safe_mode(tmp_path, monkeypatch):
    from plugins.extension_host import dependencies
    from plugins.extension_host.services import ui_sources

    system = tmp_path / "bundled"
    builtin = system / "system-themes/themes"
    extra = system / "addon/themes"
    user = tmp_path / "plugins/custom/themes"
    for folder in (builtin, extra, user):
        folder.mkdir(parents=True)
    pm = SimpleNamespace(
        _SYSTEM_PLUGIN_DIR=system,
        _USER_PLUGIN_DIR_NAME="plugins",
        is_initialized=lambda: False,
        get_theme_paths=lambda: [extra],
    )
    monkeypatch.setattr(ui_sources, "_manager", lambda: pm)
    monkeypatch.setattr(dependencies, "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    safe = False
    monkeypatch.setattr(dependencies, "safe_mode", SimpleNamespace(is_safe_mode=lambda: safe))
    assert ui_sources.theme_paths() == (builtin, extra, user)
    safe = True
    assert ui_sources.theme_paths() == (builtin, extra)
    pm.is_initialized = lambda: True
    assert ui_sources.theme_paths() == (extra,)


def test_marketplace_reads_snapshots_without_constructing_the_manager(monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.extension_host.services.api import _plugin_management

    monkeypatch.setattr(PluginManager, "_instance", None)
    lookup = _plugin_management()
    assert lookup("runtime_snapshots")() == {}
    names = lookup("core_plugin_names")()
    assert "system-core" in names and "plugin-marketplace" in names
    assert isinstance(names, frozenset)
    assert PluginManager._instance is None
    with pytest.raises(KeyError):
        lookup("PluginManager")
    manager = SimpleNamespace(
        list_plugins=lambda: [plugin("ok"), plugin("deleted")],
        runtime_snapshot=lambda name: {"state": "running"} if name == "ok" else None,
    )
    monkeypatch.setattr(PluginManager, "_instance", manager)
    assert lookup("runtime_snapshots")() == {"ok": {"state": "running"}}


def test_desktop_comparison_rejects_replaced_feature_and_rendering_drift(tmp_path):
    from tools.verify_zero_desktop import compare

    baseline, current = tmp_path / "before", tmp_path / "after"
    for folder in (baseline, current):
        folder.mkdir()
        for filename in ("stage-chat.png", "stage-compact.png"):
            (folder / filename).write_bytes(b"identical")
    original = {
        "layout": {"chat": (10, 10)},
        "inventory": {"tools": ["read"], "plugins": ["a"], "published": ["runtime/old"]},
        "probe": {"missing": {}},
    }
    inventory = {**original["inventory"], "plugins": ["a", "zero_desktop"]}
    after = {**original, "inventory": inventory}
    assert compare(original, after, baseline, current)["added"] == {"plugins": ["zero_desktop"]}
    for key in ("tools", "published"):
        with pytest.raises(AssertionError):
            compare(original, {**after, "inventory": {**inventory, key: ["other"]}}, baseline, current)
    (current / "stage-compact.png").write_bytes(b"changed")
    with pytest.raises(AssertionError):
        compare(original, after, baseline, current)


def test_timing_summary_only_reports_changes_larger_than_run_variation():
    from tools.perf.benchmark_zero_desktop import summarize

    def compare_runs(original, zero):
        rows = [
            {"mode": name, "ms": value}
            for name, samples in (("original", original), ("zero", zero))
            for value in samples
        ]
        return summarize(rows, "ms")

    steady = [99, 100, 100, 100, 101]
    quicker = compare_runs(steady, [48, 49, 50, 50, 50])
    assert quicker["delta_pct"] == -50
    assert quicker["original"] == {"n": 5, "median": 100, "min": 99, "max": 101}
    assert "delta_pct" not in compare_runs(steady, [98, 99, 99, 99, 100])
    # 即使两组中心明显分离，单组极差超过 30% 时也不能认定稳定提速。
    assert "delta_pct" not in compare_runs(steady, [30, 30, 30, 30, 45])


def test_qt_only_declares_scoped_desktop_queries_and_actions():
    manifest = Path(__file__).parents[2] / "plugins/qt_frontend/.drifox-plugin/plugin.json"
    grants = set(json.loads(manifest.read_text(encoding="utf-8"))["capabilities"])
    assert grants.isdisjoint(
        {
            "service.extension_host:ui_control",
            "service.extension_host:ui_catalog",
            "service.extension_host:manager",
            "service.extension_host:host",
            "service.extension_host:host_service",
            "service.extension_host:plugin_config_registry",
            "service.model_service:provider_registry",
            "service.model_service:provider_catalog",
            "service.context_service:context_policy_registry",
            "service.context_service:pipeline",
            "service.model_service:transport_registry",
            "service.runtime_service:subagent_executor_registry",
            "service.runtime_service:register_executor",
            "service.runtime_service:remove_executors",
            "service.tool_service:lsp_manager",
            "service.model_service:transport_choices",
            "service.model_service:model_catalog",
            "service.model_service:model_meta",
            "service.model_service:model_refresh",
            "service.extension_host:component_items",
            "service.extension_host:config_schemas",
            "service.extension_host:plugin_config_store",
            "service.extension_host:plugin_display",
            "service.extension_host:inspect",
            "service.session_storage:queries",
            "service.tool_service:schemas",
            "service.tool_service:tool_names",
            "service.tool_service:tool_metadata",
        }
    )
    assert {
        "service.extension_host:component_switches",
        "service.extension_host:ui_settings",
        "service.tool_service:mcp_settings",
        "service.context_service:context_editor",
        "service.model_service:editor_settings",
        "service.foundation:desktop_process",
        "service.tool_service:lsp_settings",
    } <= grants


def test_desktop_subscription_releases_only_its_original_connection(monkeypatch):
    from plugins.extension_host.services import desktop_plugins
    from plugins.foundation.infra.dispatch import Channel

    channel = Channel()
    monkeypatch.setattr(desktop_plugins, "_host_service", lambda: SimpleNamespace(plugin_changed=channel))
    calls = []

    def callback(name):
        calls.append(name)

    first = desktop_plugins.subscribe(callback)
    second = desktop_plugins.subscribe(callback)
    first()
    first()
    channel.emit("updated")
    assert calls == ["updated"]
    second()
    assert not channel.has_listeners()


def test_desktop_item_filter_uses_one_snapshot_until_next_refresh(monkeypatch):
    from plugins.extension_host.services import desktop_plugins

    disabled = ["b"]
    manager = Mock()
    manager.is_component_enabled.return_value = True
    manager.disabled_items.return_value = disabled
    monkeypatch.setattr(desktop_plugins, "_manager", lambda: manager)
    enabled = desktop_plugins.item_filter("sample", "tools")
    disabled.append("c")
    assert [enabled(item) for item in ("a", "b", "c")] == [True, False, True]
    manager.is_component_enabled.assert_called_once_with("sample", "tools")
    manager.disabled_items.assert_called_once_with("sample", "tools")
    assert not desktop_plugins.item_filter("sample", "tools")("c")
    manager.is_component_enabled.return_value = False
    assert not desktop_plugins.item_filter("sample", "tools")("a")


def test_registry_interfaces_follow_replacement_and_do_not_allow_writes(monkeypatch):
    from plugins.model_backend.registries.provider_registry import ProviderRegistry
    from plugins.model_backend.services.api import _provider_catalog
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.extension_host.services.api import _config_schemas

    for registry, interface in ((ProviderRegistry, _provider_catalog), (PluginConfigRegistry, _config_schemas)):
        lookup = interface()
        read = lookup("get")
        for version in (1, 2):
            current = SimpleNamespace(get=lambda name, n=version: (name, n))
            monkeypatch.setattr(registry, "get_instance", staticmethod(lambda instance=current: instance))
            assert read("sample") == ("sample", version)
        for name in ("register", "get_instance", "unregister_plugin"):
            with pytest.raises(KeyError):
                lookup(name)


def test_source_tracking_does_not_wait_for_ui_precompilation(monkeypatch):
    from threading import Event

    from drifox_zero.loaders import live_source
    from plugins.extension_host import dependencies
    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.loaders import tool_preflight

    host = PluginHostService.__new__(PluginHostService)
    host._schedule_deferred = Mock()
    queue = Mock()
    monkeypatch.setattr(dependencies, "deferred_task_queue", SimpleNamespace(DeferredTaskQueue=lambda: queue))
    tracked = Mock()
    monkeypatch.setattr(live_source, "track_sources", tracked)
    compiling = Event()
    release = Event()

    def prepare(roots):
        compiling.set()
        release.wait(5)

    monkeypatch.setattr(tool_preflight, "prepare_ui_startup", prepare)
    monkeypatch.setattr(tool_preflight, "close_compiler", Mock())
    host._defer_non_critical_plugin_init(SimpleNamespace(iter_load_order=lambda: []))
    worker = host._source_warmup
    assert worker is not None
    try:
        assert compiling.wait(3)
        tracked.assert_called_once_with(refresh_only=True)
        queue.start.assert_called_once()
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive()
