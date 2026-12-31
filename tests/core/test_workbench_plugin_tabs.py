# -*- coding: utf-8 -*-
"""插件动态工作台页签（window.workbench.open_tab / close_tab / update_tab）回归测试。"""
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.workbench_panel import WorkbenchPanel


class _Host(QWidget):
    def __init__(self):
        super().__init__()
        self._window_id = "probe-win"
        self.workbench_panel = None

    def is_workbench_visible(self):
        return True

    def set_workbench_visible(self, visible):
        pass


def _setup(reg, panel):
    reg._resolve_global_host = lambda: panel.parent()
    reg._workbench_panel = lambda: panel
    reg._show_workbench_for_plugin_tab = lambda: panel
    reg._resolve_tab_scope = lambda: "scope-a"


def test_open_update_close_and_scope_projection(qapp):
    reg = UIPluginRegistry.get_instance()
    reg.reset()
    reg = UIPluginRegistry.get_instance()
    host = _Host()
    panel = WorkbenchPanel(host)
    host.workbench_panel = panel
    try:
        _setup(reg, panel)
        w1 = QWidget()
        assert reg.open_workbench_plugin_tab("demo", "t1", "标题A", w1) is True
        key = "plugin-tab:demo:t1"
        assert panel.has_card_tab(key)
        assert panel._card_tabs[key]["label"] == "标题A"
        assert panel._card_tabs[key]["plugin_name"] == "demo"
        assert key in reg._plugin_tabs
        assert key in reg._plugin_tab_owners["demo"]
        assert key in reg._plugin_tab_scopes["scope-a"]

        # 同名再次打开：只更新标题/激活，不替换已有 widget
        w2 = QWidget()
        assert reg.open_workbench_plugin_tab("demo", "t1", "标题B", w2) is True
        assert panel._card_tabs[key]["widget"] is w1
        assert panel._card_tabs[key]["label"] == "标题B"

        assert reg.update_workbench_plugin_tab("demo", "t1", title="标题C") is True
        assert panel._card_tabs[key]["label"] == "标题C"
        assert reg.update_workbench_plugin_tab("other", "t1", title="越权") is False
        assert panel._card_tabs[key]["label"] == "标题C"

        # 切到另一个对话标签页作用域：摘挂但保留 widget/定义
        reg._resolve_tab_scope = lambda: "scope-b"
        reg._sync_workbench_plugin_tabs_to("scope-b", panel)
        assert not panel.has_card_tab(key)
        assert key in reg._plugin_tabs
        # 切回：恢复挂载
        reg._sync_workbench_plugin_tabs_to("scope-a", panel)
        assert panel.has_card_tab(key)
        assert panel._card_tabs[key]["widget"] is w1

        # 用户点 ×：关闭并从账本移除
        assert panel._on_card_tab_close(key) is True
        assert not panel.has_card_tab(key)
        assert key not in reg._plugin_tabs
        assert not reg._plugin_tab_owners.get("demo")
        assert key not in reg._plugin_tab_scopes.get("scope-a", [])
    finally:
        host.deleteLater()
        panel.deleteLater()
        reg.reset()


def test_launcher_command_runs_instead_of_card_tab(qapp):
    """metadata.launcher_command：点击入口执行插件命令（每次新开独立页签），不建主卡片 tab。"""
    reg = UIPluginRegistry.get_instance()
    reg.reset()
    reg = UIPluginRegistry.get_instance()
    host = _Host()
    panel = WorkbenchPanel(host)
    host.workbench_panel = panel
    try:
        calls = []
        reg.register_ui_command("probe-launch", "探针启动器", lambda args="": calls.append(args), owner="demo")
        reg.register_floating_card(
            plugin_name="demo",
            card_id="probe-launcher",
            widget_class=QWidget,
            container="right",
            title="演示",
            metadata={"launcher_command": "probe-launch"},
        )
        reg._resolve_global_host = lambda: host
        reg._show_floating_card("probe-launcher")
        assert calls == [""]
        assert not panel.has_card_tab("probe-launcher")
        assert "probe-launcher" not in reg._workbench_card_tabs
    finally:
        host.deleteLater()
        panel.deleteLater()
        reg.reset()


def test_on_close_can_veto_and_plugin_close(qapp):
    reg = UIPluginRegistry.get_instance()
    reg.reset()
    reg = UIPluginRegistry.get_instance()
    host = _Host()
    panel = WorkbenchPanel(host)
    host.workbench_panel = panel
    try:
        _setup(reg, panel)
        w = QWidget()
        allowed = [False]
        assert reg.open_workbench_plugin_tab(
            "demo", "t2", "待确认", w, on_close=lambda: allowed[0]
        )
        key = "plugin-tab:demo:t2"
        # on_close 返回 False：取消关闭，页签与账本都保留
        assert panel._on_card_tab_close(key) is False
        assert panel.has_card_tab(key)
        assert key in reg._plugin_tabs
        # 允许关闭后 × 生效
        allowed[0] = True
        assert panel._on_card_tab_close(key) is True
        assert not panel.has_card_tab(key)
        assert key not in reg._plugin_tabs

        # 插件主动关闭（如预览页返回按钮）不需要再确认 on_close
        w2 = QWidget()
        called = []
        reg.open_workbench_plugin_tab(
            "demo", "t3", "主动关", w2, on_close=lambda: called.append(1) or False
        )
        assert reg.close_workbench_plugin_tab("demo", "t3") is True
        assert not panel.has_card_tab("plugin-tab:demo:t3")
        assert called == []

        # 插件卸载：名下动态页签统一清理
        w3 = QWidget()
        reg.open_workbench_plugin_tab("demo", "t4", "卸载清", w3)
        reg.close_plugin_tabs_for_plugin("demo")
        assert not panel.has_card_tab("plugin-tab:demo:t4")
        assert "demo" not in reg._plugin_tab_owners
    finally:
        host.deleteLater()
        panel.deleteLater()
        reg.reset()


def test_update_tab_icon_shows_in_panel(qapp):
    """update_tab(icon=QIcon) 替换页签图标并触发页签条刷新。"""
    from PyQt5.QtGui import QColor, QIcon, QPixmap

    reg = UIPluginRegistry.get_instance()
    reg.reset()
    reg = UIPluginRegistry.get_instance()
    host = _Host()
    panel = WorkbenchPanel(host)
    host.workbench_panel = panel
    try:
        _setup(reg, panel)
        w = QWidget()
        assert reg.open_workbench_plugin_tab("demo", "t9", "图标页", w) is True
        key = "plugin-tab:demo:t9"
        pix = QPixmap(8, 8)
        pix.fill(QColor("#ff0000"))
        icon = QIcon(pix)
        assert reg.update_workbench_plugin_tab("demo", "t9", icon=icon) is True
        assert panel._card_tabs[key]["icon"] is icon
        assert panel._tab_icon(key).cacheKey() == icon.cacheKey()
        # 清空为 null QIcon：回退插件图标（不再是自定义图标）
        if "demo" not in reg._floating_cards:
            assert reg.update_workbench_plugin_tab("demo", "t9", icon=QIcon()) is True
            assert panel._tab_icon(key).cacheKey() != icon.cacheKey()
    finally:
        host.deleteLater()
        panel.deleteLater()
        reg.reset()


def test_switch_and_unload_sync_tab_bar_once(qtbot, monkeypatch):
    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    host = _Host()
    qtbot.addWidget(host)
    panel = WorkbenchPanel(host)
    monkeypatch.setattr(host, "workbench_panel", panel)
    _setup(reg, panel)
    pages = [QWidget() for _ in range(8)]
    for i, page in enumerate(pages):
        assert reg.open_workbench_plugin_tab("demo", str(i), str(i), page)
    keep = QWidget()
    panel.open_card_tab("keep", "保留", keep)
    before = panel._tab_buttons[-1]
    scans, changes = [], []
    panel.current_tab_changed.connect(changes.append)
    specs = panel._tab_specs

    def counted():
        scans.append(1)
        return specs()

    monkeypatch.setattr(panel, "_tab_specs", counted)
    reg.sync_workbench_cards_to_tab("scope-b")
    assert panel._tab_ids == ["keep"] and panel._tab_buttons == [before]
    assert len(scans) == 1
    reg.sync_workbench_cards_to_tab("scope-a")
    assert len(scans) == 2 and panel.current_tab_id() == "keep"
    assert panel._stack.currentWidget() is keep
    for i, page in enumerate(pages):
        assert panel._card_tabs[f"plugin-tab:demo:{i}"]["widget"] is page
    reg.close_plugin_tabs_for_plugin("demo")
    assert len(scans) == 3 and panel._tab_ids == ["keep"]
    assert panel._tab_buttons == [before] and panel._stack.currentWidget() is keep
    assert not changes and not reg._plugin_tabs


def test_registered_pages_batch_load_rollback_and_unload(qtbot, monkeypatch, tmp_path):
    from tools.eol_guard import write_text_keep_eol

    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    host = _Host()
    qtbot.addWidget(host)
    panel = WorkbenchPanel(host)
    keep = QWidget()
    panel.open_card_tab("keep", "保留", keep)
    scans = []
    specs = panel._tab_specs

    def counted():
        scans.append(tuple(panel._plugin_infos))
        return specs()

    monkeypatch.setattr(panel, "_tab_specs", counted)
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    source = (
        "from PyQt5.QtWidgets import QWidget\n"
        "def register_ui(reg):\n"
        "    for i in range(8):\n"
        "        reg['ui.slots']('register', slot='workbench:page', entry_id=f'item-{i}', label=str(i), widget_class=QWidget)\n"
    )
    write_text_keep_eol(entry, source)
    pages = tuple(f"item-{i}" for i in range(8))
    try:
        assert reg.load_plugin("multi", tmp_path)
        assert scans == [pages]
        for page in pages:
            assert panel.open_plugin_page(page, activate=False)
        scans.clear()
        write_text_keep_eol(entry, source.replace("item-", "failed-") + "    raise RuntimeError('bad edit')\n")
        assert not reg.reload_plugin("multi", tmp_path)
        assert scans[0] == () and scans[-1] == pages
        assert len(scans) <= 3 and not any("failed-0" in snapshot for snapshot in scans)
        assert panel._stack.currentWidget() is keep
        assert panel._tab_ids == ["keep"]
        reg.register_workbench_tab("multi", "extra", "新页", QWidget)
        assert "extra" in panel._plugin_infos
        assert panel.open_plugin_page("extra")
        for page in pages:
            assert panel.open_plugin_page(page, activate=False)
        scans.clear()
        assert reg.unload_plugin("multi")
        assert scans == [()]
        assert panel.current_tab_id() == "keep" and panel._stack.currentWidget() is keep
    finally:
        reg.unload_plugin("multi")
