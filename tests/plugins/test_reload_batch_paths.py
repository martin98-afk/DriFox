"""批量安装、嵌套插件及同目录异类文件不能相互吞掉事件。"""

import json

from plugins.extension_host import reload_events
from tools.eol_guard import write_text_keep_eol


def test_discovery_rechecks_sibling_plugins_and_manifest_changes(plugin_reload_host):
    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    changes = []
    for name in ("alpha", "beta"):
        manifest = root / name / ".drifox-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        write_text_keep_eol(manifest, json.dumps({"name": name, "api_version": 2, "capabilities": []}))
        changes.extend((1, str(root / name / "ui" / "assets" / file)) for file in ("a.svg", "b.svg"))
        changes.append((1, str(root / name / "tools" / "entry.py")))
    assert svc._identify_new_plugin_names(changes) == {"alpha", "beta"}
    write_text_keep_eol(manifest, '{"name":"replacement","api_version":2,"capabilities":[]}')
    assert svc._identify_new_plugin_names(reversed(changes)) == {"alpha", "replacement"}


def test_folder_route_keeps_roots_manifest_and_unknown_paths_separate(tmp_path):
    root = tmp_path / "outer"
    nested = root / "ui" / "inner"
    prefixes = {str(root): "outer", str(nested): "inner"}
    events = [
        (2, str(tmp_path / "unknown")),
        (1, str(root)),
        (1, str(root / "ui" / "first.py")),
        (3, str(nested)),
        (2, str(nested / "commands" / "test.md")),
        (3, str(root / "ui" / "first.py")),
        (2, str(root / ".drifox-plugin" / "plugin.json")),
        (1, str(root / ".drifox-plugin" / "note.txt")),
        (3, str(tmp_path / "other")),
    ]
    groups, unknown = reload_events.partition(events, prefixes)
    assert unknown == [events[0], events[8]]
    assert groups == {
        "outer": {"": [events[1]], "ui": [events[2], events[5]], "__manifest__": [events[6]]},
        "inner": {"": [events[3]], "commands": [events[4]]},
    }
    # 下一批可能已切换插件来源，相同文件应重新归属。
    assert reload_events.partition(events, {}) == ({}, events)
