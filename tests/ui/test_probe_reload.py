"""临时诊断：browser 热重载后卡片恢复。"""
from pathlib import Path
import pytest
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.widgets.servo_view import servo_host_path
from app.widgets.tab_panel import TabPanel

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_reload_restores_card(ui_app, qtbot):
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin("system-browser", PLUGIN)
    sidebar = ui_app["tm"].findChild(TabPanel)
    sidebar._on_ui_plugin_clicked("browser")
    from ui_plugin_system_browser.browser_window import _get_current_card
    card = _get_current_card()
    assert card is not None
    print("before: workbench_tabs=", registry._workbench_card_tabs)
    print("before: instances=", {k: list(v) for k, v in registry._card_widget_instances.items()})
    print("before: pending=", registry._pending_card_restore)
    registry.reload_plugin("system-browser", PLUGIN)
    print("after: workbench_tabs=", registry._workbench_card_tabs)
    print("after: instances=", {k: list(v) for k, v in registry._card_widget_instances.items()})
    print("after: pending=", registry._pending_card_restore)
    from ui_plugin_system_browser.browser_window import _get_current_card as get2
    print("after card:", get2())
    panel = registry._workbench_panel()
    print("panel card tabs:", getattr(panel, "_card_tabs", None))
