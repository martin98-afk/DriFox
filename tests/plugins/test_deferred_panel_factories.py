"""验证入口不装入页面，工厂仍保留参数、模块归属和失败清理语义。"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.loaders.webview_imports import ui_package
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry, _create_floating_card


@pytest.mark.parametrize(
    "name,child,symbol",
    [
        ("capability-manager", "page", "CapabilityPage"),
        ("plugin-hub", "page", "PluginHubPage"),
        ("system-cleaner", "cards", "SystemCleanerCard"),
        ("worktree-manager", "worktree_page", "SystemWorktreePage"),
        ("share-history", "cards", "ShareHistoryCard"),
    ],
)
def test_panel_imported_on_demand(name, child, symbol, qapp, monkeypatch):
    registry = UIPluginRegistry()
    root = Path(__file__).resolve().parents[2] / "plugins" / name
    try:
        assert registry.load_plugin(name, root)
        package, modules = ui_package(name)
        key = f"{package}.{child}"
        assert key not in sys.modules and key not in modules
        kwargs = {"parent": object()}
        if name == "share-history":
            info = next(tab for tab in registry.get_workbench_tabs() if tab.page_id == name)
            kwargs["context"] = {"font_size": 14}
        else:
            info = registry.get_floating_cards()[name]
        # 只替换最终构造，导入仍走实际插件加载器。
        module = __import__(key, fromlist=[symbol])
        constructor = Mock()
        monkeypatch.setattr(module, symbol, constructor)
        assert info.widget_class(**kwargs) is constructor.return_value
        constructor.assert_called_once_with(**kwargs)
        assert ui_package(name)[1][key] is module
    finally:
        registry.unload_plugin(name)
    assert key not in sys.modules


def test_failed_factory_removes_only_the_interrupted_widget(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    old = QWidget(parent)
    created = []

    class Broken(QWidget):
        def __init__(self, parent):
            super().__init__(parent)
            created.append(QWidget(parent))
            raise RuntimeError("interrupted")

    def factory(parent):
        return Broken(parent)

    with pytest.raises(RuntimeError, match="interrupted"):
        _create_floating_card(factory, parent)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert parent.children() == [old, *created]
