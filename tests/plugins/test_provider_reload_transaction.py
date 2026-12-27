"""服务商的定向试载、崩溃回退与来源边界。"""

import sys

import pytest

from plugins.conversation_engine.loaders import provider_loader as loader
from plugins.conversation_engine.registries.provider_registry import ProviderDef, ProviderRegistry
from tools.eol_guard import write_text_keep_eol


def _source(name, version):
    return (
        "from plugins.conversation_engine.registries.provider_registry import ProviderDef\n"
        f"def register(registry):\n    registry.register(ProviderDef(name={name!r}, default_model={version!r}))\n"
    )


@pytest.fixture
def providers(plugin_reload_host, monkeypatch):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "probe"
    (root / "providers").mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    write_text_keep_eol(root / ".drifox-plugin/plugin.json", '{"name":"probe","capabilities":[]}')
    reg = ProviderRegistry()
    reg._warmup_done = True
    watcher = loader.ProviderWatcher(reg, roots=[root.parent])
    monkeypatch.setattr(loader, "ensure_provider_watcher", lambda: watcher)
    for name in ("alpha", "beta"):
        write_text_keep_eol(root / f"providers/{name}.py", _source(name, "v1"))
    assert svc._do_single_reload("probe", "providers")["providers"]
    try:
        yield svc, root, reg, watcher
    finally:
        watcher.unload_plugin("probe")


@pytest.mark.parametrize(
    "broken",
    [
        "def register(",
        "raise ValueError()",
        "    raise ValueError()",
        "raise SystemExit(4)",
        "    raise SystemExit(4)",
        "    yield 1",
        "import sys\nsys.modules['sys'] = None",
        "    registry.register(object())",
    ],
)
def test_failed_registration_never_replaces_any_live_definition(providers, broken):
    svc, root, reg, _ = providers
    original = reg.all()
    modules = {name: sys.modules[f"_plugin_provider_probe_{name}"] for name in ("alpha", "beta")}
    write_text_keep_eol(root / "providers/alpha.py", _source("alpha", "v2"))
    write_text_keep_eol(root / "providers/beta.py", _source("beta", "v2") + broken)
    assert not svc._do_single_reload("probe", "providers")["providers"]
    assert all(reg.get(item.name) is item for item in original)
    assert all(sys.modules[f"_plugin_provider_probe_{name}"] is mod for name, mod in modules.items())
    (root / "providers/beta.py").unlink()
    assert svc._do_single_reload("probe", "providers")["providers"]
    assert reg.names() == ["alpha"] and reg.get("alpha").default_model == "v2"
    assert "_plugin_provider_probe_beta" not in sys.modules


def test_reload_never_scans_siblings_and_enforces_owner(providers, monkeypatch):
    svc, root, reg, _ = providers
    monkeypatch.setattr("plugins.extension_host.loaders._roots._ordered_plugin_dirs", lambda *args: pytest.fail("不应扫描同级目录"))
    code = _source("alpha", "v2").replace("))", "), source='builtin')")
    write_text_keep_eol(root / "providers/alpha.py", code)
    assert svc._do_single_reload("probe", "providers")["providers"]
    assert reg.get("alpha").source == "plugin:probe" and reg.get("alpha").default_model == "v2"


def test_readers_see_previous_generation_and_concurrent_write_wins(providers, monkeypatch):
    _, _, reg, watcher = providers
    original = reg.get("alpha")
    load = loader._load_module
    other = ProviderDef("alpha")

    def intercept(*args, **kwargs):
        assert reg.get("alpha") is original
        reg.clear_source("plugin:probe")
        assert reg.register(other, source="other")
        monkeypatch.setattr(loader, "_load_module", load)
        return load(*args, **kwargs)

    monkeypatch.setattr(loader, "_load_module", intercept)
    assert watcher.reload_plugin("probe") is False
    assert reg.get("alpha") is other and reg.names() == ["alpha"]


def test_independent_provider_edit_reuses_only_verified_entries(providers, monkeypatch):
    svc, root, reg, _ = providers
    manifest = root / ".drifox-plugin/plugin.json"
    write_text_keep_eol(manifest, '{"name":"probe","capabilities":[],"independent_providers":true}')
    helper = root / "providers/_common.py"
    write_text_keep_eol(helper, "value = 1")
    assert svc._do_single_reload("probe", "__manifest__")["providers"]
    beta = reg.get("beta")
    original_module = sys.modules["_plugin_provider_probe_beta"]
    seen = []
    load = loader._load_module

    def track(*args, **kwargs):
        seen.append(args[1].name)
        return load(*args, **kwargs)

    monkeypatch.setattr(loader, "_load_module", track)
    alpha = root / "providers/alpha.py"
    write_text_keep_eol(alpha, _source("alpha", "v2"))
    assert svc._do_single_reload("probe", "providers")["providers"]
    assert seen == ["alpha.py"]
    assert reg.get("alpha").default_model == "v2" and reg.get("beta") is beta
    assert sys.modules["_plugin_provider_probe_beta"] is original_module
    write_text_keep_eol(alpha, _source("alpha", "v3") + "    raise ValueError()")
    assert not svc._do_single_reload("probe", "providers")["providers"]
    assert reg.get("alpha").default_model == "v2" and reg.get("beta") is beta
    write_text_keep_eol(alpha, _source("alpha", "v4"))
    write_text_keep_eol(helper, "value = 2")
    seen.clear()
    assert svc._do_single_reload("probe", "providers")["providers"]
    assert seen == ["alpha.py", "beta.py"] and reg.get("beta") is not beta
    assert reg.get("alpha").default_model == "v4"


def test_reloading_unrelated_plugin_does_not_remove_similar_module_names(providers, monkeypatch):
    from types import ModuleType

    _, _, _, watcher = providers
    other = ModuleType("_plugin_provider_probe_more_alpha")
    other.__drifox_provider_owner__ = "probe_more"
    monkeypatch.setitem(sys.modules, other.__name__, other)
    watcher.unload_plugin("probe")
    assert sys.modules[other.__name__] is other


def test_conflicting_rename_retains_both_owners(providers):
    _, root, reg, watcher = providers
    original = reg.get("alpha")
    unrelated = ProviderDef("occupied")
    assert reg.register(unrelated, source="plugin:other")
    write_text_keep_eol(root / "providers/alpha.py", _source("occupied", "untrusted"))
    assert not watcher.reload_plugin("probe")
    assert reg.get("occupied") is unrelated and reg.get("alpha") is original


@pytest.mark.parametrize("adopt", [True, False])
def test_cross_root_override_changes_only_one_name(plugin_reload_host, monkeypatch, adopt):
    pm, svc = plugin_reload_host
    roots = [pm._SYSTEM_PLUGIN_DIR, pm._app_data_dir / "plugins"]
    reg = ProviderRegistry()
    reg._warmup_done = True
    watcher = loader.ProviderWatcher(reg, roots=roots)
    monkeypatch.setattr(loader, "ensure_provider_watcher", lambda: watcher)
    monkeypatch.setattr("plugins.extension_host.loaders._roots._root_kind", lambda root: "user" if root == roots[1] else "system")
    for root, name in zip(roots, ["lower", "upper"]):
        manifest = root / name / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        write_text_keep_eol(manifest, '{"name":"' + name + '"}')
        (root / name / "providers").mkdir()
        write_text_keep_eol(root / name / "providers/main.py", _source("shared", name))
    write_text_keep_eol(roots[0] / "lower/providers/other.py", _source("other", "lower"))
    try:
        assert svc._do_single_reload("lower", "providers")["providers"]
        other = reg.get("other")
        if adopt:
            watcher._root_tracker.clear()
            watcher.adopt_existing_state()
        assert svc._do_single_reload("upper", "providers")["providers"]
        assert reg.get("shared").default_model == "upper" and reg.get("other") is other
        write_text_keep_eol(roots[0] / "lower/providers/main.py", _source("shared", "new-lower"))
        calls = []
        load = loader._load_module

        def track(*args, **kwargs):
            calls.append(args[1].name)
            return load(*args, **kwargs)

        monkeypatch.setattr(loader, "_load_module", track)
        watcher.unload_plugin("upper")
        assert calls == ["main.py"]
        assert reg.get("shared").default_model == "new-lower" and reg.get("other") is other
    finally:
        watcher.unload_plugin("upper")
        watcher.unload_plugin("lower")


@pytest.mark.parametrize("fail", [False, True])
def test_reload_never_overwrites_a_concurrently_replaced_module(providers, monkeypatch, fail):
    _, _, reg, watcher = providers
    prior = reg.get("alpha")
    key = "_plugin_provider_probe_alpha"
    foreign = object()
    original = loader._ProviderRegistryProxy.register

    def replace_in_flight(proxy, provider, source=""):
        if provider.name == "beta":
            sys.modules[key] = foreign
            if fail:
                raise RuntimeError("concurrent change")
        return original(proxy, provider, source)

    monkeypatch.setattr(loader._ProviderRegistryProxy, "register", replace_in_flight)
    try:
        assert not watcher.reload_plugin("probe")
        assert reg.get("alpha") is prior and sys.modules.get(key) is foreign
    finally:
        if sys.modules.get(key) is foreign:
            del sys.modules[key]


@pytest.mark.parametrize("change", ["entry", "manifest", "disabled"])
def test_provider_changed_during_registration_retains_previous_generation(
    providers, plugin_reload_host, monkeypatch, change
):
    svc, root, reg, _ = providers
    pm, _ = plugin_reload_host
    previous = reg.get("alpha")
    module = sys.modules["_plugin_provider_probe_alpha"]
    entry = root / "providers/alpha.py"
    manifest = root / ".drifox-plugin/plugin.json"
    write_text_keep_eol(entry, _source("alpha", "v2"))
    register = loader._ProviderRegistryProxy.register

    def mutate(proxy, provider, source=""):
        if provider.name == "alpha":
            if change == "entry":
                write_text_keep_eol(entry, _source("alpha", "v3"))
            elif change == "manifest":
                write_text_keep_eol(manifest, '{"name":"probe","capabilities":["session.read"]}')
            else:
                monkeypatch.setattr(pm, "is_component_enabled", lambda *args: False)
        return register(proxy, provider, source)

    with monkeypatch.context() as patch:
        patch.setattr(loader._ProviderRegistryProxy, "register", mutate)
        assert not svc._do_single_reload("probe", "providers")["providers"]
        assert reg.get("alpha") is previous and sys.modules["_plugin_provider_probe_alpha"] is module
    if change != "disabled":
        assert svc._do_single_reload("probe", "providers")["providers"]
        assert reg.get("alpha").default_model == ("v3" if change == "entry" else "v2")


def test_provider_preflight_rechecks_policy_and_latest_bytes(providers, monkeypatch):
    from plugins.extension_host.loaders import tool_preflight

    svc, root, reg, _ = providers
    alpha = root / "providers/alpha.py"
    events = {"providers": [(2, str(alpha))]}
    monkeypatch.setattr(tool_preflight, "_pending", {})
    padding = "# filler\n" * 600
    write_text_keep_eol(alpha, _source("alpha", "v2") + padding)
    tool_preflight.prepare_runtime(root, {"providers"}, events)
    assert alpha in tool_preflight._pending
    write_text_keep_eol(alpha, _source("alpha", "v3") + padding)
    assert svc._do_single_reload("probe", "providers")["providers"]
    assert reg.get("alpha").default_model == "v3" and alpha not in tool_preflight._pending
    write_text_keep_eol(alpha, _source("alpha", "v4") + padding + "import sys\nsys.modules['bad_key'] = None\n")
    tool_preflight.prepare_runtime(root, {"providers"}, events)
    assert not svc._do_single_reload("probe", "providers")["providers"]
    assert reg.get("alpha").default_model == "v3" and "bad_key" not in sys.modules


def test_stale_manifest_prevents_provider_execution(providers, monkeypatch):
    _, root, reg, watcher = providers
    original = reg.get("alpha")
    write_text_keep_eol(root / ".drifox-plugin/plugin.json", '{"name":"probe","api_version":2}')
    monkeypatch.setattr(loader, "execute_entry", lambda *_: pytest.fail("清单过期后仍执行入口"))
    assert not watcher.reload_plugin("probe")
    assert reg.get("alpha") is original
