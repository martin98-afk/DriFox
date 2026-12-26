"""SDK 调用方身份与窗口销毁回调的生命周期。"""

from types import SimpleNamespace

from PyQt5.QtCore import QObject

from app.plugins.capabilities import resolve
from app.plugins.capabilities.registry import CapabilityRegistry
from app.plugins.managers.plugin_manager import PluginManager


def test_repeated_callback_binds_destroyed_once():
    first = QObject()
    second = QObject()
    resolve.note_host("binding-test", first)
    baseline = first.receivers(first.destroyed)
    assert baseline > 0
    try:
        for _ in range(50):
            for host in (second, first):
                resolve.note_host("binding-test", host)
                resolve.note_host("same-host", host)
        assert first.receivers(first.destroyed) == baseline
        assert second.receivers(second.destroyed) == baseline
        second.destroyed.emit()
        assert resolve._plugin_hosts["binding-test"] is first
        first.destroyed.emit()
        assert not {"binding-test", "same-host"}.intersection(resolve._plugin_hosts)
    finally:
        resolve.forget_host("binding-test")
        resolve.forget_host("same-host")


def test_explicit_name_cannot_borrow_a_second_plugins_manifest(tmp_path, monkeypatch):
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: "allowed", surface="tool")
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr("app.plugins.capabilities.bootstrap.ensure_registered", lambda _: None)
    pm = PluginManager()
    monkeypatch.setattr(PluginManager, "_instance", pm)
    roots = tmp_path / "plugins"
    pm._plugins = {
        "demo": SimpleNamespace(path=roots / "demo", manifest={"capabilities": []}),
        "other": SimpleNamespace(path=roots / "other", manifest={"capabilities": ["session.read"]}),
    }
    source = roots / "demo" / "tools" / "probe.py"
    ns = {"resolve": resolve}
    exec(compile(
        'def probe(name):\n'
        '    return resolve.caps_for("session.read", plugin=name, surface="tool"), '
        'resolve.pool_for(plugin=name, surface="tool")\n',
        str(source), "exec"
    ), ns)
    assert ns["probe"]("other") == (None, None)
    assert ns["probe"]("demo")[0] is None
    assert resolve.caps_for("session.read", plugin="other", surface="tool") == "allowed"
