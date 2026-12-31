"""真实能力注册表、分片启动与工具热更新的交界。"""

import gc
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from drifox_zero import turns
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from plugins.tool_backend.execution.python_provider import _entry_pool
from plugins.tool_backend.loaders import plugin_tool_loader as loader
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def caps(monkeypatch):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    policy = {"model.config", "lsp.query"}
    monkeypatch.setattr(reg, "resolve_declared", lambda plugin, **kwargs: policy)
    reg.register("model.config", lambda host: lambda: host, surface="tool")
    reg.register("lsp.query", lambda host: lambda: "lsp", surface="tool")
    reg.register("state.kv", lambda host: {"get": lambda: host}, surface="tool")
    yield reg, policy
    reg.clear()


def test_entry_limit_survives_rebind_revocation_branch_and_alias(caps):
    reg, policy = caps
    scope = PluginScope("sample", "tool")
    limit = frozenset({"model.config", "file.history"})
    reg.register("file.history", lambda host: 7, surface="tool")
    pool = reg.entry_pool(scope, "sample", "one", limit)
    assert set(pool) == {"model.config"} and pool.declared() == {"model.config"}
    op = pool["model.config"]
    assert op() == "one"
    assert reg.entry_pool(scope, "sample", "two", limit)["model.config"]() == "two"
    assert "state.kv" not in pool and "lsp.query" not in pool
    with pytest.raises(PermissionError):
        pool.branch("state.kv")
    assert pool.legacy("window_state", "state.kv") is None
    with pytest.raises(PermissionError):
        reg.entry_pool(scope, "other", None, limit)
    policy.clear()
    reg.invalidate_declared("sample")
    policy.add("model.config")
    reg.invalidate_declared("sample")
    with pytest.raises(PermissionError):
        op()
    current = reg.entry_pool(scope, "sample", "new", limit)
    assert current["model.config"]() == "new"
    reg.register("model.config", lambda host: lambda: "replaced", surface="tool")
    assert set(current) == {"model.config"}
    assert current["model.config"]() == "replaced"
    reg.release_plugin("sample", surface="tool")
    assert not current and scope.closed
    with pytest.raises(PermissionError):
        reg.entry_pool(scope, "sample", "new", limit)


def test_entry_uses_startup_snapshot_pins_old_turn_and_rechecks_helpers(plugin_reload_host, caps):
    pm, _ = plugin_reload_host
    reg, _ = caps
    root = pm._SYSTEM_PLUGIN_DIR / "mapped-demo"
    tool_dir = root / "tools"
    tool_dir.mkdir(parents=True)
    spec = root / ".drifox-plugin/plugin.json"
    spec.parent.mkdir()
    rules = {"alpha": ["model.config"], "beta": ["state.kv"]}
    manifest = dict(
        name=root.name, capabilities=["model.config"], tool_reload="independent", tool_entry_capabilities=rules
    )
    write(spec, json.dumps(manifest))
    helper = tool_dir / "_common.py"
    write(helper, "a = 1")

    def save(name, value):
        write(
            tool_dir / f"{name}.py",
            "def register(registry):\n"
            f"    registry.register('{name}', {{'description':'probe','parameters':"
            "{'type':'object','properties':{}}}, "
            f"impl=lambda: {value}, danger='safe')\n",
        )

    save("alpha", 1)
    save("beta", 2)
    assert pm.rescan_plugin(root.name)
    watcher = loader.PluginToolWatcher(loader.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    table = watcher._registry

    def pool(name):
        return _entry_pool(reg, table.get(name), "host", root.name)

    try:
        watcher.scan_now()
        first, second = pool("alpha"), pool("beta")
        assert set(first) == {"model.config"} and set(second) == {"state.kv"}

        def active():
            return sorted(s["tool_entry"] for s in reg.runtime_snapshot(root.name)["scopes"] if "tool_entry" in s)

        assert active() == ["alpha", "beta"]
        retired = []
        first.on_dispose(lambda: retired.append("alpha"))
        second.on_dispose(lambda: retired.append("beta"))
        old = table.get("beta")
        version = turns.Version()
        save("alpha", 3)
        assert watcher.reload_plugin(root.name, incremental=True)
        assert table.get("beta") is old and not retired
        assert version.run(table.get, "alpha").impl() == 1
        assert first["model.config"]() == "host" and second["state.kv"]["get"]() == "host"
        del version
        gc.collect()
        assert not first and retired == ["alpha"] and second
        assert active() == ["beta"]
        write(tool_dir / "alpha.py", "def register(registry): raise RuntimeError()")
        assert not watcher.reload_plugin(root.name, incremental=True)
        assert table.get("beta") is old and second
        save("alpha", 4)
        write(helper, "a = 2")
        assert watcher.reload_plugin(root.name, incremental=True)
        assert table.get("beta") is not old and not second and retired == ["alpha", "beta"]
        rules.pop("beta")
        write(spec, json.dumps(manifest))
        assert pm.rescan_plugin(root.name)
        assert not watcher.reload_plugin(root.name, incremental=True)
        assert set(pool("beta")) == {"state.kv"}
    finally:
        watcher.unload_plugin(root.name)


def test_lsp_lazy_activation_preserves_dynamic_dispatch_and_owner(tmp_path):
    from plugins.tool_backend.toolkit import BuiltinTools

    tools = BuiltinTools(workdir=str(tmp_path))
    assert not hasattr(tools, "missing_optional_hook") and "lsp" not in tools._tools
    with ThreadPoolExecutor(4) as executor:
        bridges = list(executor.map(lambda _: tools._lsp_tools, range(16)))
    assert all(bridge is bridges[0] for bridge in bridges)
    assert tools.lsp.__self__ is bridges[0] and bridges[0].workdir == tmp_path
    tools.set_workdir(str(tmp_path / "next"))
    assert bridges[0].workdir == tmp_path / "next"


def test_file_engine_first_use_keeps_old_source_across_failed_and_successful_reload(plugin_reload_host, caps):
    pm, _ = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "mapped-files"
    tools = root / "tools"
    tools.mkdir(parents=True)
    spec = root / ".drifox-plugin/plugin.json"
    spec.parent.mkdir()
    original = Path(__file__).resolve().parents[2] / "plugins/system-core"
    manifest = json.loads((original / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
    manifest["name"] = root.name
    write(spec, json.dumps(manifest))
    for name in ("file_tools.py", "task_tools.py", "_file_edit_v2.py"):
        write(tools / name, (original / "tools" / name).read_text(encoding="utf-8"))
    helper = tools / "_file_read_v2.py"
    source = (original / "tools" / helper.name).read_text(encoding="utf-8")
    write(helper, source + "\nprobe_version = 1\n")
    stamp = helper.stat().st_mtime_ns
    assert pm.rescan_plugin(root.name)
    watcher = loader.PluginToolWatcher(loader.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    table = watcher._registry
    try:
        watcher.scan_now()
        old = table.get("read")
        assert old is not None and old.impl is not None
        version = turns.Version()
        assert not old.impl.__globals__["_V2_CACHE"]
        write(helper, source + "\nraise RuntimeError('invalid helper')\n")
        assert not watcher.reload_plugin(root.name, incremental=True)
        assert table.get("read") is old and not old.impl.__globals__["_V2_CACHE"]
        write(helper, source + "\nprobe_version = 2\n")
        os.utime(helper, ns=(stamp, stamp))
        assert watcher.reload_plugin(root.name, incremental=True)
        new = table.get("read")
        assert new is not None and new is not old and new.impl is not None
        assert new.impl.__globals__["_read_engine"].probe_version == 2
        pinned = version.run(table.get, "read")
        assert pinned is old and pinned.impl.__globals__["_read_engine"].probe_version == 1
        del version
    finally:
        watcher.unload_plugin(root.name)
