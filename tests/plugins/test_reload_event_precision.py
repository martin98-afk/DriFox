"""目录与链接的元数据无法证明插件源码版本相同。"""

import threading
import time
from types import SimpleNamespace

import pytest

from plugins.extension_host import reload_events
from tools.eol_guard import write_text_keep_eol


def test_directory_event_cannot_hide_changes_after_install(plugin_reload_host):
    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "directory-event"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"directory-event","version":"1"}')
    assert pm.rescan_plugin("directory-event")
    host._watcher_dedup_lock = threading.Lock()
    host._watcher_dedup_cache = {("directory-event", "__manifest__"): time.time()}
    seen = []
    host._hot_reload_requested.connect(lambda name, component: seen.append((name, component)))
    index = host._build_plugin_path_index()
    # 解压/移动时只报告新增目录。随后原地改写清单不会更新目录时间戳。
    for version in (2, 3):
        write_text_keep_eol(manifest, '{"name":"directory-event","version":"%d"}' % version)
        assert host._emit_precise_known_changes([(1, str(manifest.parent))], index)
    assert seen == [("directory-event", "__manifest__")] * 2


def test_link_target_cannot_supply_a_version_for_a_batch(tmp_path):
    source = tmp_path / "source.py"
    write_text_keep_eol(source, "value = 1")
    link = tmp_path / "link.py"
    try:
        link.symlink_to(source)
    except OSError:
        pytest.skip("当前环境不能创建符号链接")
    events = [(2, source)]
    recent = reload_events.RecentChanges()
    key = ("demo", "ui")

    def duplicate(batch):
        return recent.duplicate(key, reload_events.file_revision(batch), None)

    assert not duplicate(events)
    assert duplicate(events)
    mixed = [*events, (2, link)]
    assert not duplicate(mixed)
    assert not duplicate(mixed)
    assert not duplicate(events)


def test_equal_stat_rewrites_are_delivered_even_during_install_window(tmp_path, monkeypatch):
    path = tmp_path / "entry.py"
    write_text_keep_eol(path, "value = 1")
    stamp = path.stat()
    # Windows 的创建时间不会随写入变化，编辑器或同步软件也可能保留修改时间。
    monkeypatch.setattr(reload_events, "os", SimpleNamespace(lstat=lambda p: stamp))
    recent = reload_events.RecentChanges()
    installed = time.time() + 0.001
    monkeypatch.setattr(reload_events, "time", SimpleNamespace(time=lambda: installed + 1))

    def duplicate():
        return recent.duplicate(("demo", "ui"), reload_events.file_revision([(2, path)]), installed)

    assert duplicate() and duplicate()
    for value in (2, 1):
        write_text_keep_eol(path, f"value = {value}")
        assert not duplicate()
        assert duplicate()


def test_revision_budget_never_suppresses_unverified_content(tmp_path):
    path = tmp_path / "large.py"
    write_text_keep_eol(path, "#" * (2 * 1024 * 1024 + 1))
    assert reload_events.file_revision([(2, path)]) is None
