"""插件列表状态变更，测量从保存到顺序和布局重新稳定的时间。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.extension_host.managers.plugin_manager import PluginInfo
from plugins.qt_frontend.widgets.cards.settings.plugin_settings_page import PluginEntry, PluginSettingsPage

pytestmark = pytest.mark.perf


def test_plugin_state_reorder(qapp, qtbot, monkeypatch, tmp_path):
    entries = []
    for i in range(80):
        name = f"plugin-{i:03}"
        info = PluginInfo(
            name=name, manifest={"name": name, "version": "1.0"}, path=tmp_path / name, plugin_type="user"
        )
        entries.append(PluginEntry(info=info, enabled=True, state="ok"))
    candidate = entries[-1]
    page = PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(980, 600)
    monkeypatch.setattr(page, "_collect_entries", lambda: entries)
    page._status_combo.setCurrentIndex(page._status_combo.findData("all"))
    page.reload()
    page.show()

    def settle():
        for _ in range(30):
            qapp.processEvents()
            if not page._row_timer.isActive():
                break
        qapp.processEvents()
        assert len(page._rows) == len(entries)

    settle()
    samples = []
    for _ in range(6):
        for state in ("missing", "ok"):
            candidate.state = state
            start = perf_counter()
            page.refresh_entry_state(candidate)
            settle()
            samples.append(1000 * (perf_counter() - start))
            assert page._rows[0 if state == "missing" else -1]._entry is candidate
    print(f"插件状态更新并重排 中位 {median(samples[2:]):.3f} ms  最大 {max(samples[2:]):.3f} ms")
