"""宿主在每次装载和窗口注销时重新核对作用域。"""

from types import SimpleNamespace

import pytest

from plugins.extension_host.capabilities import resolve
from plugins.extension_host.services import ui_mount
from tools.eol_guard import write_text_keep_eol as write


def test_replacing_source_does_not_inherit_system_trust(monkeypatch, tmp_path):
    name = "sample"
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    write(entry, "def register_ui(registry): pass")
    registered = SimpleNamespace(path=tmp_path / "system", is_system=True, manifest={})
    monkeypatch.setattr(ui_mount, "_manager", lambda: SimpleNamespace(get_plugin=lambda _: registered))
    monkeypatch.setenv("DRIFOX_REQUIRE_ISOLATED_UI", "1")
    with pytest.raises(PermissionError, match="严格模式"):
        ui_mount.mount_plan(name, tmp_path, loaded=False, atomic=False, isolated=False, native=False)


def test_window_release_preserves_rebound_plugin(monkeypatch):
    old = SimpleNamespace(_window_id="old")
    newer = SimpleNamespace(_window_id="new")
    bindings = {"active": newer, "closed": old, "same-scope": SimpleNamespace(_window_id="old")}
    monkeypatch.setattr(resolve, "_plugin_hosts", bindings)
    resolve.release_window_bindings(old, ["old"])
    assert bindings == {"active": newer}
