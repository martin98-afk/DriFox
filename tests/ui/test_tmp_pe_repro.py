"""已安装的提示词工坊在新会话首页应通过宿主的悬浮卡入口打开。"""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

_OWNER = "prompt-enhancer"
_CARD = "prompt-enhancer-workshop"


@pytest.fixture
def workshop(ui_app, monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    default = Path(__file__).resolve().parents[2] / ".drifox/plugins" / _OWNER
    source = Path(os.environ.get("DRIFOX_TEST_PROMPT_ENHANCER", default))
    if not (source / "ui/workshop.py").is_file():
        pytest.skip("需要本地 prompt-enhancer 插件或指定 DRIFOX_TEST_PROMPT_ENHANCER")
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")

    # 只复制插件代码和随包资源，配置由临时宿主的真实能力池提供。
    root = ui_app["data_dir"] / "plugins" / _OWNER
    assert not root.exists() and root.resolve() != source.resolve()
    registry = UIPluginRegistry.get_instance()
    manager = PluginManager.get_instance()
    # ui_app 只构造主窗口，不调用桌面进程的目录初始化。
    monkeypatch.setattr(manager, "_app_data_dir", ui_app["data_dir"])
    before = set(sys.modules)
    (root / ".drifox-plugin").mkdir(parents=True)
    try:
        shutil.copy2(source / ".drifox-plugin/plugin.json", root / ".drifox-plugin/plugin.json")
        shutil.copytree(source / "ui", root / "ui", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        assert manager.rescan_plugin(_OWNER)
        info = manager.get_plugin(_OWNER)
        assert info is not None and not info.load_blocked, (manager._safe_mode, root, info)
        assert registry.load_plugin(_OWNER, root)
        assert _CARD in registry.get_floating_cards()
        yield registry
    finally:
        registry.hide_floating_card_globally(_CARD)
        registry.unload_plugin(_OWNER)
        shutil.rmtree(root)
        manager.rescan_plugin(_OWNER)
    assert "app" not in set(sys.modules) - before


@pytest.mark.ui
def test_repro_home_card(ui_app, qtbot, monkeypatch, tmp_path, workshop):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_get_current_workdir", lambda: str(tmp_path))
    window._create_new_session()
    window._show_initial_welcome()
    footer = window._welcome_footer
    qtbot.waitUntil(lambda: footer.showing_home and footer.height() == footer.sizeHint().height())
    composer = window._bottom_input_container
    popup = window._completion_container
    home = composer.geometry()
    workshop.reveal_floating_card(_CARD, window)
    qtbot.waitUntil(lambda: popup.isVisible() and workshop.get_floating_card_widget(_CARD, window) is not None)
    card = workshop.get_floating_card_widget(_CARD, window)
    qtbot.waitUntil(lambda: card.isVisible() and card._web_view is not None, timeout=10000)
    view = card._web_view
    assert composer.geometry() == home
    assert popup.geometry().bottom() < home.top() and popup.y() >= 0
    assert view.isVisible() and not view.size().isEmpty()

    def loaded():
        values = []
        view.page().runJavaScript(
            """JSON.stringify([window.innerWidth,window.innerHeight,
            document.querySelector('#home, .outer')?.getBoundingClientRect().height || 0])""",
            values.append,
        )
        qtbot.waitUntil(lambda: bool(values), timeout=2000)
        return bool(values[0]) and all(v > 0 for v in json.loads(values[0]))

    qtbot.waitUntil(loaded, timeout=15000)
