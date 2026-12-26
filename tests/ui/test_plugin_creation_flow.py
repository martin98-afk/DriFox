"""制作请求应在真实输入区保持为能修改、能撤回引用的草稿。"""

from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.ui


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 全尺寸标题栏")
def test_left_plugin_receives_clicks_through_occluded_window_controls(ui_app, qtbot):
    from PyQt5.QtCore import QPoint, Qt
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    loaded = "plugin-hub" not in registry.get_floating_cards()
    if loaded:
        assert registry.load_plugin("plugin-hub", Path(__file__).resolve().parents[2] / "plugins/plugin-hub")
    tb = tm.titleBar
    try:
        registry.toggle_floating_card("plugin-hub")
        page = registry.get_floating_card_widget("plugin-hub")
        assert page is not None
        qtbot.waitUntil(lambda: page.isVisible() and page._ready and tb._sidebar_toggle_occluded, timeout=10000)
        page.run_js("document.querySelector('.hub-create').click()")
        qtbot.waitUntil(lambda: bool(page._studio_draft))
        # 同时覆盖透明按钮中心和按钮外侧的标题栏边缘。必须通过父窗口做真正的命中测试。
        for pos in (
            tb._sidebar_btn.mapTo(tm, tb._sidebar_btn.rect().center()),
            tb.mapTo(tm, QPoint(tb.width() - 3, 20)),
        ):
            assert page.isAncestorOf(tm.childAt(pos))
        pos = page.mapTo(tm, QPoint(25, 24))
        receiver = tm.childAt(pos)
        assert receiver is not None and page.isAncestorOf(receiver)
        qtbot.mouseClick(receiver, Qt.MouseButton.LeftButton, pos=receiver.mapFrom(tm, pos))
        qtbot.waitUntil(lambda: not page._studio_draft["active"])
        registry.toggle_floating_card("plugin-hub")
        qtbot.waitUntil(lambda: tb.mask().isEmpty() and tb._sidebar_btn.isEnabled())
        qtbot.waitUntil(
            lambda: tm.childAt(tb._sidebar_btn.mapTo(tm, tb._sidebar_btn.rect().center())) is tb._sidebar_btn
        )
    finally:
        if loaded:
            registry.unload_plugin("plugin-hub")


@pytest.mark.parametrize("dock", ["left", "full"])
def test_plugin_creation_keeps_draft_and_removable_reference(ui_app, qtbot, dock):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    chat = ui_app["chat_window"]
    registry = UIPluginRegistry.get_instance()
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    loaded = "plugin-hub" not in registry.get_floating_cards()
    if loaded:
        assert registry.load_plugin("plugin-hub", Path(__file__).resolve().parents[2] / "plugins/plugin-hub")
    if dock == "full":
        assert registry.move_floating_card("plugin-hub", dock)
    registry.toggle_floating_card("plugin-hub")
    page = registry.get_floating_card_widget("plugin-hub")
    assert page is not None
    qtbot.waitUntil(lambda: page.isVisible() and page._ready, timeout=10000)
    chat._clear_attachments()
    chat.input_area.setPlainText("保留我的草稿")
    try:
        page.run_js("document.querySelector('.hub-create').click()")
        qtbot.waitUntil(lambda: bool(page._studio_draft))
        page.run_js("""
            document.querySelector('#studio-brief').value = '帮我润色草稿';
            document.querySelector('#studio-brief').dispatchEvent(new Event('input'));
            document.querySelector('.studio-where').click();
            document.querySelector('.studio-choices [data-dock=completion]').click();
        """)
        qtbot.waitUntil(lambda: page._studio_draft["position"] == "completion")
        page.run_js("document.querySelector('.studio-footer button').click()")
        qtbot.waitUntil(lambda: len(chat._attachments) == 1)
        status = []
        page.view.page().runJavaScript(
            "!!document.querySelector('.track.open.waiting') && studio.panel.hidden", status.append
        )
        qtbot.waitUntil(lambda: bool(status))
        assert status[0] and page.isVisible()
        assert chat.input_area.hasFocus()
        draft = chat.input_area.toPlainText()
        assert draft.startswith("保留我的草稿\n/plugin-creator")
        assert "润色" in draft and "preview_ui.py" not in draft
        expanded = chat._build_user_text_with_attachments(draft)
        assert 'container="completion"' in expanded and "一起做" in expanded
        assert str(page._track.folder) in expanded and "preview_ui.py" in expanded
        chat._attach_layout.itemAt(0).widget()._close_btn.click()
        assert chat._build_user_text_with_attachments(draft) == draft
        assert chat.input_area.toPlainText() == draft
    finally:
        chat._clear_attachments()
        chat.input_area.clear()
        if loaded:
            registry.unload_plugin("plugin-hub")


def test_hidden_trial_loads_real_widget_without_installing(ui_app, qtbot):
    from app.plugins.managers.plugin_manager import PluginManager
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    registry = UIPluginRegistry.get_instance()
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    loaded = "plugin-hub" not in registry.get_floating_cards()
    if loaded:
        assert registry.load_plugin("plugin-hub", plugins / "plugin-hub")
    scripts = plugins / "system-skills/skills/ui-plugin-creator/scripts"
    name = "studio-test-note"
    registry.toggle_floating_card("plugin-hub")
    page = registry.get_floating_card_widget("plugin-hub")
    assert page is not None
    qtbot.waitUntil(lambda: page.isVisible() and page._ready, timeout=10000)
    try:
        assert page.rpc_create("可以编辑的便签", "completion", together=False)["ok"]
        qtbot.waitUntil(lambda: not page.isVisible())
        root = page._track.session.work / name
        for script, args in (
            ("scaffold_ui.py", ["--title", "我的便签", "--position", "completion"]),
            ("preview_ui.py", ["--stage"]),
        ):
            subprocess.run([sys.executable, str(scripts / script), str(root), *args], check=True, timeout=30)
        qtbot.waitUntil(lambda: bool(page._track.signal), timeout=5000)
        assert not page._track.session.revisions
        registry.toggle_floating_card("plugin-hub")
        qtbot.waitUntil(lambda: page.isVisible() and page._ready)
        page.run_js("""(function enter() {
            if (document.querySelector('.track').hidden) return setTimeout(enter, 20);
            document.querySelector('.track-banner').click();
        })()""")
        qtbot.waitUntil(page.trial.isVisible)
        assert not page.trial.error, page.trial.error
        widget = page.trial.widget
        assert widget.isVisible() and not page.view.isVisible()
        widget.editor.setPlainText("灵感")
        assert widget.count.text() == "2 字"
        page.trial.back.click()
        page.run_js("document.querySelector('.track-detail .btn').click()")
        qtbot.waitUntil(page.trial.isVisible)
        assert page.trial.widget is widget
        registry.toggle_floating_card("plugin-hub")
        qtbot.waitUntil(lambda: not page.isVisible())
        registry.toggle_floating_card("plugin-hub")
        qtbot.waitUntil(page.trial.isVisible)
        assert page.trial.widget is widget and widget.editor.toPlainText() == "灵感"
        widget.clear.click()
        assert widget.editor.toPlainText() == ""

        # 后台交付只记下新版，回到正在试用的页面时加载一次。
        first = page._track.signal
        registry.toggle_floating_card("plugin-hub")
        qtbot.waitUntil(lambda: not page.isVisible())
        subprocess.run([sys.executable, str(scripts / "preview_ui.py"), str(root), "--stage"], check=True, timeout=30)
        qtbot.waitUntil(lambda: page._track.signal != first, timeout=5000)
        assert page.trial.widget is widget
        registry.toggle_floating_card("plugin-hub")
        qtbot.waitUntil(lambda: page.trial.isVisible() and page.trial.widget is not widget)
        assert page.trial.widget is not None and not page.trial.error
        assert page.rpc_trial(page._track.folder.name, announced=True)["ok"]
        assert len(page._track.session.revisions) == 2
        assert chat.input_area.toPlainText().startswith("/plugin-creator")
        page.trial.install.click()
        assert page.trial.reviewing
        page.trial.edit.click()
        assert not page.trial.reviewing
        assert name not in registry.get_floating_cards()
        assert PluginManager.get_instance().get_plugin(name) is None
        assert not (page._track.session.base / "plugins" / name).exists()
    finally:
        chat._clear_attachments()
        chat.input_area.clear()
        if loaded:
            registry.unload_plugin("plugin-hub")
