"""插件监控使用真实能力服务，离屏验证搜索、焦点、跳转和切走时停止取样。"""

import pytest
from PyQt5.QtCore import Qt

from drifox_zero.capabilities import bootstrap, metrics
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.extension_host.managers.plugin_manager import PluginInfo
from plugins.qt_frontend.widgets.cards.settings.plugin_settings_page import PluginSettingsPage


@pytest.fixture
def page(plugin_reload_host, monkeypatch, qtbot, tmp_path):
    pm, _ = plugin_reload_host
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(bootstrap, "_READY", {})
    monkeypatch.setattr(metrics, "_samples", metrics.OrderedDict())
    bootstrap.ensure_runtime()
    bootstrap.ensure_registered("tool")
    names = ["reader", "store", *(f"sample-{n:02}" for n in range(55))]
    for name in names:
        manifest = {"name": name, "components": {"tools": True}, "capabilities": ["service.store:read"]}
        pm._plugins[name] = PluginInfo(name, manifest, tmp_path / name)
    monkeypatch.setattr(pm, "_get_enabled_set", lambda: set(pm._plugins))
    reg.build_pool(plugin="reader", surface="tool", host=None).inject("service.store:read", lambda _: None)
    metrics.record("reader", "reload.tools", 11_000_000, "error")
    view = PluginSettingsPage()
    qtbot.addWidget(view)
    view.resize(980, 600)
    view.reload(force=True)
    view.show()
    yield view, reg
    view.close()
    reg.clear()


def test_monitor_live_inspection_and_navigation(page, qtbot):
    view, reg = page
    assert view._monitor is None
    view._monitor_button.click()
    monitor = view._monitor
    assert monitor.isVisible() and monitor._timer.isActive()
    assert "57" in monitor._summary.text() and "关注 1" in monitor._summary.text()
    assert monitor._table.item(0, 0).data(Qt.UserRole) == "reader"
    assert "service.store:read" in monitor._detail.toPlainText()
    assert "reload.tools" in monitor._detail.toPlainText()
    assert "11.00 ms" in monitor._detail.toPlainText()
    monitor._issues.click()
    assert monitor._table.rowCount() == 1
    view.hide()
    assert not monitor._timer.isActive()
    reg.build_pool(plugin="store", surface="tool", host=None).provide("service.store:read", lambda: 1)
    view.show()
    assert monitor._timer.isActive() and "关注 0" in monitor._summary.text()
    assert monitor._table.rowCount() == 0 and not monitor._open.isEnabled()
    monitor._issues.click()
    monitor._next.click()
    assert monitor._previous.isEnabled()
    monitor._search.setText("store")
    qtbot.keyClick(monitor._search, Qt.Key_Return)
    assert monitor._table.rowCount() == 1 and not monitor._previous.isEnabled()
    assert "reader" in monitor._detail.toPlainText()
    qtbot.keyClick(monitor._table, Qt.Key_Return)
    assert view.selected_plugin() == "store"
    assert not monitor.isVisible() and not monitor._timer.isActive()
    assert view._detail.current_scroll() is view._detail._pages["about"]


def test_reopen_and_hot_refresh_repair_stale_orientation(page, qapp):
    view, _ = page
    view._monitor_button.click()
    qapp.processEvents()
    monitor = view._monitor
    monitor._split.setOrientation(Qt.Vertical)
    monitor.back.emit()
    view._monitor_button.click()
    assert monitor._split.orientation() == Qt.Horizontal
    monitor._split.setOrientation(Qt.Vertical)
    monitor.refresh_live()
    assert monitor._split.orientation() == Qt.Horizontal


def test_monitor_failure_is_not_an_empty_healthy_list(page, monkeypatch):
    from plugins.qt_frontend import dependencies

    view, _ = page
    view._monitor_button.click()
    monitor = view._monitor

    def unavailable(*a, **kw):
        raise RuntimeError("private exception detail")

    monkeypatch.setattr(dependencies, "inspect_plugins", unavailable)
    monitor.refresh()
    assert "不可用" in monitor._summary.text()
    assert "private" not in monitor._summary.text()
    assert not monitor._open.isEnabled() and monitor._table.rowCount() == 0
    assert view.select_plugin("reader", "about")
    assert not monitor.isVisible() and not monitor._timer.isActive()


def test_monitor_keeps_form_and_selection_and_works_at_compact_width(page, qapp, qtbot):
    view, _ = page
    assert view.select_plugin("store")
    original = view._detail._pages["about"].widget()
    view._monitor_button.click()
    monitor = view._monitor
    assert monitor._table.rowCount() >= 5, monitor._summary.text()
    monitor._table.selectRow(4)
    selected = monitor._selected()
    for width, height in ((640, 390), (980, 620)):
        view.resize(width, height)
        view.refresh_style()
        view.reload()
        qapp.processEvents()
        assert monitor._selected() == selected
        assert monitor._split.orientation() == (Qt.Horizontal if width > 900 else Qt.Vertical)
        assert monitor._metrics.isVisible() == (height >= 460)
        assert monitor._summary.isVisible() == (height < 460)
        assert "57" in monitor._metrics.accessibleName()
        assert selected in monitor._detail.toPlainText()
        assert monitor._detail.isVisible() and monitor._split.sizes()[1] >= 60
        assert view.rect().contains(monitor.geometry())
        assert monitor._table.viewport().width() > 0 and monitor._detail.viewport().height() > 0
        assert not monitor.grab().isNull()
        assert monitor._table.horizontalScrollBar().maximum() == 0
        assert monitor._table.horizontalHeader().length() == monitor._table.viewport().width()
        assert monitor._table.columnWidth(0) >= 150
        assert monitor._table.item(1, 1).text() == "已发现"
        assert "回执" in monitor._table.item(1, 1).toolTip()
        assert monitor._table.item(1, 4).text() == "—"
    monitor.back.emit()
    assert view.selected_plugin() == "store" and view._detail._pages["about"].widget() is original
    assert not monitor._timer.isActive()
