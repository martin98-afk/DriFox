"""在实际 Servo 外框上检查主题切换后的图标像素。"""

from pathlib import Path

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_browser_home_icons(ui_app, qtbot, ui_capture):
    registry = UIPluginRegistry.get_instance()
    root = Path(__file__).resolve().parents[2] / "plugins/system-browser"
    assert registry.ensure_plugin_loaded("system-browser", root)
    from ui_plugin_system_browser.browser_window import BrowserWindowCard
    from ui_plugin_system_browser.control_server import _run_js_sync

    card = BrowserWindowCard()
    qtbot.addWidget(card)
    card.resize(500, 620)
    card.show()
    shell = card._shell
    qtbot.waitUntil(lambda: shell.ready, timeout=10000)
    # 一次查询三个图标的位置。是否绘制成功以实际画面为准。
    centers = _run_js_sync(
        shell,
        """["menu", "go", "orbit"].map(id => {
        const r = document.getElementById(id).getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2];
    })""",
    )
    assert len(centers) == 3

    def painted(dark):
        image = shell.grab().toImage()
        scale = image.devicePixelRatio()
        if (image.pixelColor(2, 2).lightness() < 128) != dark:
            return False
        for center, radius in zip(centers, (7, 7, 20)):
            x, y = (round(v * scale) for v in center)
            r = round(radius * scale)
            values = [image.pixelColor(i, j).lightness() for i in range(x - r, x + r) for j in range(y - r, y + r)]
            if max(values) - min(values) < 70:
                return False
        return True

    for dark in (False, True, False):
        shell.send("theme", {"dark": dark})
        qtbot.waitUntil(lambda: painted(dark), timeout=6000)
        ui_capture(card, f"browser-home-{dark}", delay=0)
