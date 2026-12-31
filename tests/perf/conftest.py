from pathlib import Path

import pytest


@pytest.fixture
def compact_output_plugin(monkeypatch, tmp_path, qapp, output_config_schema):
    """独立窗口回放不启动主窗口；走真实插件加载器补齐生产扩展点。"""
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, 'get_instance', lambda: reg)
    monkeypatch.setattr(PluginConfigStore, '_path', lambda self, name: tmp_path / name / 'config.json')
    name = 'system-message-output'
    assert PluginConfigStore().set_values(name, {'mode_id': 'compact'})
    assert reg.load_plugin(name, Path(__file__).resolve().parents[2] / 'plugins' / name)
    yield reg
    reg.unload_plugin(name)


@pytest.fixture(scope="module")
def _quota_bench_window(qapp):
    """每个模块使用一个完整的离屏窗口，在 Qt 应用退出前销毁。"""
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QWidget

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.qt import Theme, setTheme

    setTheme(Theme.DARK)

    class _FakePage(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = Settings.get_instance()

        def isActiveWindow(self):
            return True

        @property
        def workflow_name(self):
            return "recycle_bench"

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    home = _FakePage()
    manager = TabManagerWindow.create_instance()
    manager.complete_construction()
    win = OpenAIChatToolWindow(home)
    manager.add_window(win)
    manager.resize(1200, 900)
    manager.show()
    yield win
    manager.cleanup()
    manager.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture()
def recycle_window(_quota_bench_window, qtbot, monkeypatch):
    bench_window = _quota_bench_window
    monkeypatch.setenv("DRIFOX_QT_RENDERER", "1")
    qtbot.waitUntil(lambda: not bench_window._initialization_in_progress, timeout=30000)
    bench_window._clear_chat_area()
    bench_window._batch_cards = []
    bench_window._message_batch = []
    return bench_window
