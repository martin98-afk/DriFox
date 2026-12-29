"""服务重新预编译、历史占位替换和长摘录的边界。"""

import zlib
from importlib import import_module
from types import SimpleNamespace
from weakref import ref

from drifox_zero.loaders import _service_code, live_source
from tools.eol_guard import write_text_keep_eol


def test_recompile_moves_deadline_to_tail(monkeypatch, tmp_path):
    cache = {}
    monkeypatch.setattr(_service_code, "_cache", cache)
    now = 0
    monkeypatch.setattr(_service_code, "time", SimpleNamespace(monotonic=lambda: now))
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    source = "#" * 4096
    _service_code.prepare(a, source)
    _service_code.prepare(b, source)
    now = 1
    _service_code.prepare(a, source + "2")
    now = _service_code._TTL
    _service_code.expire()
    assert list(cache) == [a]
    now += 1
    _service_code.expire()
    assert not cache


def test_watcher_catchup_compares_whole_files(tmp_path, monkeypatch):
    entries = {}
    for name in ("empty", "deleted", "directory", "shorter", "longer", "equal"):
        path = tmp_path / name
        entries[path] = zlib.compress(b"" if name == "empty" else b"old")
        if name == "directory":
            path.mkdir()
        elif name != "deleted":
            write_text_keep_eol(path, {"shorter": "o", "longer": "older", "equal": "new"}.get(name, ""))
    monkeypatch.setattr(live_source, "_sources", entries)
    assert live_source.missed_changes() == set(entries) - {tmp_path / "empty"}


def test_old_slot_handle_cannot_evict_replacement():
    from plugins.qt_frontend.widgets.session_scene import SceneStore

    class Slot:
        pass

    slot = Slot()
    store = SceneStore()
    old = SimpleNamespace(cost=4, resources=lambda: ())
    new = SimpleNamespace(cost=6, resources=lambda: ())
    store.put(slot, old)
    store.put(slot, new)
    old.slot.__callback__(old.slot)
    assert store.used == 6 and store.items[id(slot)] is new
    owner = ref(store)
    del store
    assert owner() is None
    del slot
    assert old.slot() is None and new.slot() is None


def test_excerpt_respects_file_boundaries_and_last_free_line():
    excerpt = import_module("plugins.system-context.context_tiers.tool_excerpt").excerpt
    text = "匹配文件: a\n1:warning\n2:error\n匹配文件: b\n3:error\n4:tail"
    assert excerpt(text, "grep", 3) == "1 │ 匹配文件: a\n2 │ 1:warning\n3 │ 2:error"
    assert excerpt(text, "grep", 5).splitlines()[-2:] == ["4 │ 匹配文件: b", "5 │ 3:error"]
    text = "info\nerror\n匹配文件: b\nbody\nafter"
    assert excerpt(text, "grep", 4) == "1 │ info\n2 │ error\n3 │ 匹配文件: b"
    assert excerpt("ERROR\nother\nmore", "unknown", 2) == ""
    assert excerpt("ERROR\nother\nINFO", "unknown", 2) == "1 │ ERROR\n2 │ other"
