"""隐藏工作台只记最新目录，首次建文档之前恢复图标。"""

from types import SimpleNamespace

from plugins.qt_frontend.widgets import workbench_panel as panel_module


def test_hidden_workbench_coalesces_plugin_changes(qapp, qtbot, monkeypatch):
    calls = []
    shown = []

    def icons(name):
        calls.append(name)
        return True, f"light-{name}", f"dark-{name}", False

    def before_document(page):
        shown.append([entry.copy() for entry in page._entries])

    monkeypatch.setattr(panel_module, "_plugin_icon_uris", icons)
    monkeypatch.setattr(panel_module.WorkbenchStartPage, "_ensure_view", before_document)
    panel = panel_module.WorkbenchPanel()
    qtbot.addWidget(panel)
    tabs = [SimpleNamespace(page_id=f"t{i}", label=f"条目{i}", plugin_name=f"p{i}", metadata={}) for i in range(32)]
    for index in range(len(tabs)):
        panel.sync_plugin_pages(tabs[: index + 1])
    panel.sync_plugin_pages(tabs[2:])
    panel.refresh_current_page_data()
    assert not calls
    panel.show()
    assert shown and shown[0] == panel._start_page_entries()
    assert "p0" not in calls
    assert calls.count("p2") == 2  # 首次建页和上面直接读取的对照
    panel.sync_plugin_pages(tabs)
    page = panel._start_tabs["start-1"]
    assert page._entries == panel._start_page_entries()
