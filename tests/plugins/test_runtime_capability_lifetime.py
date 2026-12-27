"""运行时组件从 SDK 取池时按真实入口分代，保留失败前的能力和用户选择。"""

import json

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry
from tools.eol_guard import write_text_keep_eol as write

ENTRY = """
from drifox_zero.sdk import pool_for, caps_for, tool_registry_api
class Policy:
    id = 'custom'
    def read(self):
        return caps_for('session.read', surface='tool')
    def reopen(self):
        return pool_for(surface='tool')

def register(registry):
    item = Policy()
    item.pool = item.reopen()
    item.saved = item.pool['process.start']
    item.command = tool_registry_api("inject")["run"]
    def bind(values):
        emit = values['session.read']
        return emit('start', VERSION)
    item.pool.inject(['session.read'], bind)
    registry.register(item)
"""


def test_runtime_entry_scope_retires_only_on_success_and_observes_revoke(plugin_reload_host, monkeypatch):
    pm, _ = plugin_reload_host
    plugin = "cap-life"
    root = pm._SYSTEM_PLUGIN_DIR / "different-folder"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    source = root / "loop_policies" / "entry.py"
    source.parent.mkdir()
    permissions = ["session.read", "process.start", "tool.inject"]
    write(manifest, json.dumps({"name": plugin, "capabilities": permissions}))
    write(source, "VERSION = 1\n" + ENTRY)
    pm.note_discovery_path("system", plugin, root)
    assert pm.rescan_plugin(plugin)
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    policies = LoopPolicyRegistry()
    loader = RuntimeComponentLoader("loop_policies", policies)
    events = []

    def emit(event, version):
        events.append((event, version, loader._scan_lock.locked()))
        # 已撤权的入口不能再用于清理。初始化时取得专属的释放动作。
        return lambda: events.append(("stop", version, loader._scan_lock.locked()))

    reg.register("session.read", lambda _: emit, surface="tool")
    reg.register("process.start", lambda _: lambda: "ok", surface="tool")
    reg.register("tool.inject", lambda _: lambda: {"run": lambda: "ok"}, surface="tool")
    reg.register("session.write", lambda _: "secret", surface="tool")
    sibling = reg.build_pool(surface="tool", host=None, plugin=plugin)
    try:
        assert loader.scan_roots([root.parent]) == {plugin}
        old = policies.policies()["custom"]
        assert old.pool.names() == ["process.start", "session.read", "tool.inject"]
        assert old.saved() == old.command() == "ok"
        saved_read = old.read()
        sibling_read = sibling["session.read"]
        assert callable(saved_read) and callable(sibling_read)
        write(source, "VERSION = 2\n" + ENTRY + "    raise ValueError('failed')\n")
        assert not loader.reload_plugin(plugin)
        assert events == [("start", 1, False)]
        assert callable(old.read()) and old.saved() == "ok"
        write(source, "VERSION = 3\n" + ENTRY)
        assert loader.reload_plugin(plugin)
        assert old.read() is None and old.reopen() is None
        assert old.pool.status("session.read") == "disposed"
        with pytest.raises(CapabilityDenied):
            old.saved()
        with pytest.raises(CapabilityDenied):
            old.command()
        with pytest.raises(CapabilityDenied):
            saved_read("stale", 1)
        assert sibling["session.read"] is sibling_read
        current = policies.policies()["custom"]
        current_read = current.read()
        assert callable(current_read) and current_read is not saved_read
        assert events == [("start", 1, False), ("stop", 1, False), ("start", 3, False)]
        write(manifest, json.dumps({"name": plugin, "capabilities": ["session.read"]}))
        assert pm.rescan_plugin(plugin)
        with pytest.raises(CapabilityDenied):
            current.saved()
        assert current.reopen().names() == ["session.read"]
        loader.unload_plugin(plugin)
        assert current.reopen() is None and sibling["session.read"] is sibling_read
        with pytest.raises(CapabilityDenied):
            current_read("stale", 3)
        assert events[-1] == ("stop", 3, False) and len(events) == 4
        assert not reg._effects
    finally:
        loader.unload_plugin(plugin)
        reg.clear()
