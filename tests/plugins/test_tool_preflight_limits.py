"""监听线程的资源上限、模块所有权和失败回滚。"""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from app.plugins.loaders import plugin_tool_loader as loader
from app.plugins.loaders import tool_preflight as prep
from tools.eol_guard import write_text_keep_eol as write

ENTRY = "def register(registry): pass\n" + "# padding\n" * 500


@pytest.fixture
def entries(tmp_path, monkeypatch):
    folder = tmp_path / "tools"
    folder.mkdir()
    monkeypatch.setattr(prep, "_pending", {})
    paths = [folder / f"entry_{i}.py" for i in range(10)]
    for path in paths:
        write(path, ENTRY)
    return paths


def test_preparation_is_bounded_one_shot_and_expires_while_idle(entries, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(prep, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for path in entries:
        prep.prepare_changes([(2, str(path))])
    assert list(prep._pending) == entries[-8:]
    assert prep.take_code(entries[-1], ENTRY)
    assert prep.take_code(entries[-1], ENTRY) is None
    now[0] = 11.0
    assert prep.take_code(entries[-2], ENTRY) is None
    prep.expire_pending()
    assert not prep._pending


def test_batch_delete_and_size_limits_bypass_preparation(entries):
    prep.prepare_changes([(2, str(entries[0]))] * 17)
    assert not prep._pending
    write(entries[0], "def register(r): pass\n")
    write(entries[1], ENTRY + "#" * (256 * 1024))
    prep.prepare_changes([(2, str(entries[0])), (2, str(entries[1])), (3, str(entries[2]))])
    assert not prep._pending


def test_module_key_collision_and_foreign_replacement(entries):
    left, right = "prepare-owner", "prepare-owner_entry"
    peer = entries[0].parent / "0.py"
    write(peer, ENTRY)
    try:
        first = loader._load_module(left, entries[0], strict=True)
        second = loader._load_module(right, peer, strict=True)
        assert first.__name__ != second.__name__
        assert sys.modules[first.__name__] is first
        external = ModuleType(second.__name__)
        sys.modules[second.__name__] = external
        try:
            assert loader._purge_tool_modules(right) == 0
            assert sys.modules[second.__name__] is external
        finally:
            sys.modules.pop(second.__name__, None)
        assert loader._purge_tool_modules(left) == 1
    finally:
        loader._purge_tool_modules(left)
        loader._purge_tool_modules(right)


def test_failed_module_exec_restores_previous_object(entries):
    plugin = "prepare-rollback"
    path = entries[0]
    try:
        original = loader._load_module(plugin, path, strict=True)
        write(path, ENTRY + "raise RuntimeError('failed')\n")
        with pytest.raises(RuntimeError):
            loader._load_module(plugin, path, strict=True)
        assert sys.modules.get(original.__name__) is original
    finally:
        loader._purge_tool_modules(plugin)
