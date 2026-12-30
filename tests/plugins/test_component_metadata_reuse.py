"""细项枚举每次读最新文件，展示元数据可按文本复用。"""

import os
from types import SimpleNamespace

import pytest

from plugins.extension_host import component_items as items
from plugins.extension_host import dependencies
from tools.eol_guard import write_text_keep_eol


@pytest.mark.parametrize(
    ("component", "file", "source", "label"),
    [
        ("context_tiers", "a.py", "raise RuntimeError\nclass Tier:\n    order=0\n    label='甲'\n", "order 0 · 甲"),
        ("commands", "a.md", "---\nname: 甲\n---\n正文", "甲"),
        ("agents", "a.md", "---\nname: plan\ndisplay_name: 甲\n---\n正文", "甲"),
    ],
)
def test_equal_size_edit_with_preserved_mtime(tmp_path, component, file, source, label):
    path = tmp_path / component / file
    path.parent.mkdir()

    def labels():
        return [item.label for item in items.list_component_items("test", component, tmp_path)]

    write_text_keep_eol(path, source)
    stat = path.stat()
    assert labels() == labels() == [label]
    write_text_keep_eol(path, source.replace("甲", "乙"))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert labels() == [label.replace("甲", "乙")]
    path.unlink()
    assert labels() == []


def test_metadata_parse_skips_functions_and_large_sources_do_not_stay_cached(tmp_path):
    path = tmp_path / "plugin.py"
    items._py_labels.cache_clear()
    try:
        write_text_keep_eol(path, "def register(registry): pass\n")
        assert items._py_module_meta(path) == ("", "")
        assert items._py_labels.cache_info().misses == 0
        # Python 对标识符作规范化，不能仅按 ASCII 字段名跳过含类的模块。
        source = "class T:\n    ｌａｂｅｌ = '标题'\n    ｄｅｓｃｒｉｐｔｉｏｎ = '一句   说明'\n"
        write_text_keep_eol(path, source)
        assert items._py_module_meta(path) == items._py_module_meta(path) == ("标题", "一句 说明")
        assert items._py_labels.cache_info().hits == 1
        write_text_keep_eol(path, source + "#" + "x" * 100000)
        assert items._py_module_meta(path) == ("标题", "一句 说明")
        assert items._py_labels.cache_info().currsize == 1
        write_text_keep_eol(path, "class T:\n    label =")
        assert items._py_module_meta(path) == ("", "")
    finally:
        items._py_labels.cache_clear()


def test_index_groups_one_snapshot_and_refreshes_on_invalidation(monkeypatch, tmp_path):
    regs = [
        SimpleNamespace(source=f"plugin:{source}", name=name) for source, name in (("x", "z"), ("y", "b"), ("x", "a"))
    ]
    reads = []

    def snapshot():
        reads.append(1)
        return regs.copy()

    monkeypatch.setattr(items, "_item_index_cache", None)
    monkeypatch.setattr(dependencies, "schemas", SimpleNamespace(ensure_plugin_tools_loaded=lambda: None))
    monkeypatch.setattr(dependencies, "tools_registry", lambda: SimpleNamespace(list=snapshot))
    entries = [(p, tmp_path, ["tools"]) for p in ("x", "y", "empty")]
    index = items.build_item_index(entries)
    assert len(reads) == 1
    assert list(index) == ["x", "y"]
    assert [item.id for item in index["x"]["tools"]] == ["a", "z"]
    assert index["y"]["tools"] == items.list_component_items("y", "tools", tmp_path)
    regs.pop()
    items.invalidate_item_index()
    assert [item.id for item in items.build_item_index(entries)["x"]["tools"]] == ["z"]
