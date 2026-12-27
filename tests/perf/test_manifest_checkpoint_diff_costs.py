"""插件状态和列表、历史检查点及双栏差异。仅打印同机中位数，结果必须稳定。"""

import json
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run, prepare=None):
    expected = run()
    samples = []
    for _ in range(13):
        if prepare:
            prepare()
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert result == expected
    print(f"{label} median_ms={median(samples):.3f}")
    return expected


def test_runtime_states(tmp_path, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginInfo, PluginManager

    manager = PluginManager.__new__(PluginManager)
    manager._plugins = {
        f"plug-{i}": PluginInfo(f"plug-{i}", {"components": {"ui": True}}, tmp_path / str(i)) for i in range(512)
    }
    names = list(manager._plugins)
    monkeypatch.setattr(manager, "_get_enabled_set", lambda: set(names))
    monkeypatch.setattr(manager, "disabled_keys", frozenset)
    plugins = manager.list_plugins()

    def read():
        return {p.name: manager.runtime_snapshot(p.name) for p in plugins}

    expected = read()
    batch = getattr(manager, "runtime_snapshots", None)
    assert _measure("512 plugin states", (lambda: batch(plugins)) if batch else read) == expected


def test_plugin_list_refresh(qapp, qtbot, tmp_path, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginInfo
    from plugins.qt_frontend.widgets.cards.settings.plugin_settings_page import PluginEntry, PluginSettingsPage

    infos = [PluginInfo(f"item-{i}", {"name": f"item-{i}"}, tmp_path / str(i)) for i in range(80)]
    page = PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(980, 600)
    page._status_combo.setCurrentIndex(page._status_combo.findData("all"))
    enabled = True

    def entries():
        return [PluginEntry(info=info, enabled=enabled or i != 20) for i, info in enumerate(infos)]

    monkeypatch.setattr(page, "_collect_entries", entries)
    page.show()

    def refresh():
        nonlocal enabled
        enabled = not enabled
        page.reload()
        for _ in range(40):
            qapp.processEvents()
            if not page._row_timer.isActive():
                break
        qapp.processEvents()
        assert len(page._rows) == len(infos)
        assert page._rows[20]._dot.isHidden() == enabled
        return page.selected_plugin()

    assert _measure("80 rows, one changed", refresh) == infos[0].name


@pytest.mark.parametrize("tools", [False, True])
def test_checkpoint(tools):
    from plugins.conversation_engine.contracts.context_policy import prefix_digest

    history = []
    for i in range(800):
        history.append({"role": "user", "content": f"请查看文件 {i}。\n"})
        if tools:
            fn = {"name": "read", "arguments": json.dumps({"path": f"src/{i}.py"})}
            history.append({"role": "assistant", "tool_calls": [{"id": str(i), "function": fn}]})
            history.append({"role": "tool", "content": "value = 1\n" * 50, "tool_call_id": str(i)})
        history.append({"role": "assistant", "content": f"答复 {i}", "reasoning_content": "检查\n" * 4})
    print(_measure(f"{len(history)} messages", lambda: prefix_digest(history, len(history))))


def test_diff_previews(qapp):
    from plugins.qt_frontend.widgets.render_helpers import _render_diff_preview, invalidate_render_caches

    rows = ["diff --git a/file.py b/file.py", "--- a/file.py", "+++ b/file.py", "@@ -1,200 +1,200 @@"]
    rows.extend(f"-    total_{i} = cost({i}, mode='old')" for i in range(200))
    rows.extend(f"+    total_{i} = cost({i}, mode='new')" for i in range(200))
    patch = "\n".join(rows)

    def preview():
        return _render_diff_preview(patch)

    cold = _measure("200 pairs cold", preview, invalidate_render_caches)
    assert _measure("200 pairs warm", preview) == cold
    assert cold.count('class="word-del"') == cold.count('class="word-add"') == 400
