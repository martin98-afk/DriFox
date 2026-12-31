"""插件配置合并写入、迁移和读取隔离。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from plugins.extension_host.managers.plugin_config_store import PluginConfigStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    return PluginConfigStore()


@pytest.mark.parametrize("reader", ["stored", "get"])
def test_nested_edit_never_mutates_cached_config(store, reader):
    assert store.set_values("demo", {"options": {"items": ["original"]}})
    options = store.stored_values("demo")["options"] if reader == "stored" else store.get("demo", "options")
    options["items"].append("temporary")
    assert store.get("demo", "options") == {"items": ["original"]}
    assert store.set_values("demo", {"title": "new"})
    assert store.get("demo", "options") == {"items": ["original"]}


def test_migration_preserves_false_zero_and_collections(store, tmp_path):
    old = tmp_path / "old.json"
    values = {"on": False, "limit": 0, "pins": [], "mapping": {}, "ignored": ""}
    old.write_bytes(json.dumps(values).encode())
    assert store.migrate("demo", old, {k: k for k in values})
    del values["ignored"]
    assert store.stored_values("demo") == values


def test_failed_default_migration_does_not_shadow_previous_settings(store, tmp_path, monkeypatch):
    legacy = tmp_path / "plugins/demo/config.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b'{"keep": 1}')
    rename = Path.rename

    def busy(self, target):
        if self == legacy:
            raise OSError("busy")
        return rename(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", busy)
        assert not store.set_values("demo", {"new": 2})
    assert store.get("demo", "keep") == 1


def test_corrupt_file_does_not_replace_previous_backup(store, tmp_path):
    assert store.set_values("demo", {"n": 1})
    path = tmp_path / "plugin_data/demo/config.json"
    for payload in (b"{broken1", b"{broken2"):
        path.write_bytes(payload)
        assert store.stored_values("demo") == {}
    assert {p.read_bytes() for p in path.parent.glob("config.json.corrupt*")} == {b"{broken1", b"{broken2"}


def test_two_processes_merge_distinct_fields(store, tmp_path):
    # 子进程在读到旧值后让出执行权。父进程应在锁外等待，拿锁后合并子进程的新值。
    code = """
import sys,time
from pathlib import Path
from drifox_zero import configure
configure(Path.cwd(),mode="cli")
from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
root=Path(sys.argv[1])
class SlowStore(PluginConfigStore):
    def _write_raw(self, name, data):
        (root / "ready").touch()
        until=time.monotonic()+1
        while not (root/"finished").exists() and time.monotonic()<until:
            time.sleep(.01)
        return super()._write_raw(name,data)
store=SlowStore()
assert store._path("demo").resolve().is_relative_to(root.resolve())
assert store.set_values("demo",{"child":1})
"""
    assert store.set_values("demo", {"original": 0})
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path)],
        env=dict(os.environ, DRIFOX_DATA_DIR=str(tmp_path), HOME=str(tmp_path)),
    )
    try:
        until = time.monotonic() + 10
        while not (tmp_path / "ready").exists():
            assert time.monotonic() < until and proc.poll() is None
            time.sleep(0.01)
        assert store.set_values("demo", {"parent": 2})
        (tmp_path / "finished").touch()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert store.stored_values("demo") == {"original": 0, "child": 1, "parent": 2}


def test_failed_replace_keeps_old_config_and_removes_temporary_file(store, tmp_path, monkeypatch):
    assert store.set_values("demo", {"old": 1})
    path = tmp_path / "plugin_data/demo/config.json"
    original = os.replace

    def fail(src, dst):
        if Path(dst) == path:
            raise OSError("busy")
        return original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        assert not store.set_values("demo", {"new": 2})
    assert store.stored_values("demo") == {"old": 1}
    assert not list(path.parent.glob(".config.json-*"))
    assert not (path.parent / "config.json.tmp").exists()
    assert store.set_values("demo", {"new": 2})


def test_migration_keeps_older_backup(store, tmp_path):
    source = tmp_path / "old.json"
    old = tmp_path / "old.json.bak"
    source.write_bytes(b'{"limit": 1}')
    old.write_bytes(b'{"limit": 2}')
    assert store.migrate("demo", source, {"limit": "limit"})
    assert old.read_bytes() == b'{"limit": 2}'
    assert not source.exists()
    assert store.get("demo", "limit") == 1
