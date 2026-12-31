"""用独立的网页资源副本验证 Bot 面板的脚本加载与热重载。"""

import shutil
import sys

import pytest
from PyQt5 import sip

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_system_bot import ROOT, evaluate, wait_web
from tools.eol_guard import write_text_keep_eol


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_bot_reload_updates_panel_scripts_and_preserves_chat(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    # Bot 的运行时权限只授予内置插件。单独替换网页资源，保持实际入口和权限校验。
    web = shutil.copytree(ROOT / "web", tmp_path / "插件资源" / "web")
    component = web / "panel-settings.js"
    original = component.read_text(encoding="utf-8")
    registry = UIPluginRegistry.get_instance()
    previous = None
    try:
        for version in ("first", "second"):
            write_text_keep_eol(component, original + f'\ndocument.documentElement.dataset.revision = "{version}";\n')
            load = registry.load_plugin if previous is None else registry.reload_plugin
            assert load("system-bot", ROOT)
            ui = sys.modules["ui_plugin_system_bot"]
            monkeypatch.setattr(ui.webview, "WEB", web)
            monkeypatch.setattr(ui.model, "resolve", lambda bot: {"模型名称": bot["name"]})
            controller = ui.controller()
            if previous is None:
                controller.current["avatar"] = {"shape": "whale"}
                controller.current["chat"].append(ui.store.line("User", "重载前的记录"))
                assert controller.save()
            else:
                assert previous.closed and controller is not previous
            previous = controller
            chat, side = ui.webview.Chat(), ui.webview.Sidebar()
            try:
                assert chat.c is side.c is controller
                for pane, width in ((chat, 760), (side, 280)):
                    pane.resize(width, 600)
                    pane.show()
                    wait_web(qtbot, pane)
                    assert evaluate(qtbot, pane, "return document.documentElement.dataset.revision") == version
                    assert evaluate(
                        qtbot,
                        pane,
                        """
                        return [...document.querySelectorAll("script[src]")]
                            .map(s => s.getAttribute("src")).filter(src => src.startsWith("panel"));
                        """,
                    ) == ["panel-controls.js", "panel-settings.js", "panel-conversation.js", "panel.js"]
                assert evaluate(qtbot, chat, 'return root.textContent.includes("重载前的记录")')
                qtbot.waitUntil(
                    lambda: bool(
                        evaluate(
                            qtbot,
                            side,
                            """
                            return [...root.querySelectorAll("img.bt-raster")].some(
                                image => image.src.endsWith("/assets/avatars/19.png") && image.naturalWidth === 256
                            );
                            """,
                        )
                    )
                )
            finally:
                for pane in (chat, side):
                    pane.close()
                    pane.deleteLater()
                qtbot.waitUntil(lambda: sip.isdeleted(chat) and sip.isdeleted(side))
    finally:
        registry.unload_plugin("system-bot")
