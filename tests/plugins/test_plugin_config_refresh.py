"""外部替换和重复保存时，配置始终反映实际文件。"""

import json
import os
from pathlib import Path

import pytest

from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def config(tmp_path, monkeypatch):
    store = PluginConfigStore()
    path = tmp_path / "config.json"
    monkeypatch.setattr(store, "_path", lambda name: path)
    return store, path


def test_atomic_replace_with_original_size_and_mtime_is_visible(config):
    store, path = config
    write(path, '{"color":"red"}')
    assert store.get("sample", "color") == "red"
    before = path.stat()
    replacement = path.with_suffix(".new")
    write(replacement, '{"color":"tan"}')
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(path)
    assert store.get("sample", "color") == "tan"
    assert store.set_values("sample", {"size": "24"})
    assert json.loads(path.read_bytes()) == {"color": "tan", "size": "24"}


def test_valid_utf8_bom_is_not_quarantined(config):
    store, path = config
    write(path, '\ufeff{"color":"red"}')
    assert store.get("sample", "color") == "red"
    assert path.is_file()


def test_io_error_never_quarantines_or_replaces_valid_settings(config, monkeypatch):
    store, path = config
    write(path, '{"color":"red"}')
    original = Path.open

    def inaccessible(self, *args, **kwargs):
        if self == path:
            raise PermissionError("busy")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", inaccessible)
        assert store.stored_values("sample") == {}
        assert not store.set_values("sample", {"size": "24"})
    assert json.loads(path.read_bytes()) == {"color": "red"}
    assert not path.with_suffix(".json.corrupt").exists()


def test_unchanged_set_does_not_replace_file_but_numeric_type_change_does(config, monkeypatch):
    store, path = config
    assert store.set_values("sample", {"flag": 1})
    saves = []
    save = store._write_raw
    monkeypatch.setattr(store, "_write_raw", lambda name, data: saves.append(data.copy()) or save(name, data))
    assert store.set_values("sample", {"flag": 1, "absent": None})
    assert saves == []
    assert store.set_values("sample", {"flag": True})
    assert len(saves) == 1
    assert json.loads(path.read_bytes())["flag"] is True


def test_failed_persistence_never_drops_legacy_settings(config, monkeypatch):
    from types import SimpleNamespace

    store, _ = config
    deleted = []
    previous = SimpleNamespace(available=True, get=lambda key: "previous", delete=deleted.append)
    field = SimpleNamespace(type="password", env=None, default="")
    monkeypatch.setattr(store, "_schema", lambda name: SimpleNamespace(get_field=lambda key: field))
    monkeypatch.setattr(store, "_secret_store", lambda: previous)
    monkeypatch.setattr(store, "_write_raw", lambda name, data: False)
    assert store.get("sample", "pref") == "previous"
    assert not store.set_values("sample", {"pref": "new"})
    assert deleted == []
