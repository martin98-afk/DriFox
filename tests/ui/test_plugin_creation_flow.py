"""制作请求应在真实输入区保持为能修改、能撤回引用的草稿。"""

from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.ui


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 全尺寸标题栏")
def test_left_plugin_receives_clicks_through_occluded_window_controls(ui_app, qtbot):
    from PyQt5.QtCore import QPoint, Qt
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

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
        qtbot.waitUntil(lambda: page.isVisible() and page._ready and not tb.mask().isEmpty(), timeout=10000)
        page.run_js("document.querySelector('.hub-create').click()")
        qtbot.waitUntil(lambda: bool(page._studio_draft))
        qtbot.waitUntil(lambda: tm._left_card_anim is None or not tm._left_card_anim.state())
        # 窄栏开关和原先被开关挡住的插件左上角应分别命中各自的控件。
        button = tb._sidebar_btn
        assert tm.childAt(button.mapTo(tm, button.rect().center())) is button and button.isEnabled()
        for pos in (
            tb.mapTo(tm, QPoint(tb.MAC_TRAFFIC_LIGHT_PAD + button.width() // 2, 19)),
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
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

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
            "!!document.querySelector('.track.waiting') && studio.panel.hidden && document.querySelector('.hub-body').offsetHeight>0",
            status.append,
        )
        qtbot.waitUntil(lambda: bool(status))
        assert status[0] and page.isVisible()
        # 离屏切换会话后 Qt 可能没有活动窗口。始终校验窗口内的焦点，活动时也校验全局焦点。
        assert chat.input_area.window().focusWidget() is chat.input_area
        if ui_app["app"].activeWindow() is chat.input_area.window():
            assert chat.input_area.hasFocus()
        draft = chat.input_area.toPlainText()
        assert draft.startswith("保留我的草稿\n/ui-plugin-studio")
        assert "润色" in draft and "preview_ui.py" not in draft
        expanded = chat._build_user_text_with_attachments(draft)
        assert 'container="completion"' in expanded and "一起做" in expanded
        assert str(page._track.folder) in expanded and "request.json" in expanded and "API.md" in expanded
        assert chat._attach_container.isHidden()
        assert chat.input_area.inline_file_paths() == chat._attachments
        chat._remove_attachment(chat._attachments[0])
        plain = chat.input_area.toPlainText()
        assert not chat._attachments and "[[" not in plain
        assert chat._build_user_text_with_attachments(plain) == plain
        assert plain.startswith("保留我的草稿\n/ui-plugin-studio")
    finally:
        chat._clear_attachments()
        chat.input_area.clear()
        if loaded:
            registry.unload_plugin("plugin-hub")


def test_hidden_trial_loads_real_widget_without_installing(ui_app, qtbot):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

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
        page.run_js("document.querySelector('.track-banner').click()")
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
        assert chat.input_area.toPlainText().startswith("/ui-plugin-studio")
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


def test_studio_recovers_through_extension_reload(ui_app, qtbot, tmp_path, monkeypatch):
    import json
    import shutil

    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.ui_trial import UITrial
    from plugins.qt_frontend.widgets.servo_view import servo_host_path
    from tools.eol_guard import write_text_keep_eol as write

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    registry = UIPluginRegistry.get_instance()
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    deployed = tmp_path / "发布包/plugins"
    shutil.copytree(plugins / "system-skills", deployed / "system-skills", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(plugins / "plugin-hub", deployed / "plugin-hub", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(PluginManager.get_instance(), "_SYSTEM_PLUGIN_DIR", deployed)
    monkeypatch.chdir(tmp_path)
    name = "studio-restore-test"
    hub = "plugin-hub"
    loaded = hub in registry.get_floating_cards()

    def open_hub():
        if hub not in registry.get_floating_cards():
            assert registry.load_plugin(hub, deployed / hub)
        page = registry.get_floating_card_widget(hub)
        if page is None or not page.isVisible():
            registry.toggle_floating_card(hub)
        qtbot.waitUntil(lambda: registry.get_floating_card_widget(hub) is not None, timeout=5000)
        page = registry.get_floating_card_widget(hub)
        assert page is not None
        qtbot.waitUntil(lambda: page.isVisible() and page._ready, timeout=10000)
        return page

    try:
        page = open_hub()
        assert page.rpc_create("可以选择标题的便签", "right")["ok"]
        folder = page._track.folder
        work = folder / "work"
        root = work / name
        api_doc = (folder / "API.md").read_text(encoding="utf-8")
        assert "register_ui(registry)" in api_doc
        assert "registry['ui.slots']('register'" in api_doc
        assert "card:floating" in api_doc and "widget_class" in api_doc

        def send(number, action, **kw):
            path = work / "request.json"
            dest = path.with_suffix(".tmp") if number == 2 else path
            write(dest, json.dumps({"id": number, "action": action, **kw}))
            if dest != path:
                dest.replace(path)
            reply = folder / "reply.json"
            qtbot.waitUntil(lambda: reply.is_file() and json.loads(reply.read_bytes())["id"] == number, timeout=5000)
            assert json.loads(reply.read_bytes())["ok"], reply.read_bytes()

        send(1, "create", name=name, title="标题便签", position="right")
        # 生成器须使用刚对外公布的现代能力合约，后续真实预览会执行该入口。
        manifest = json.loads((root / ".drifox-plugin/plugin.json").read_bytes())
        assert "ui.slots" in manifest["capabilities"]
        entry = (root / "ui/__init__.py").read_text(encoding="utf-8")
        assert "ui.slots" in entry and "card:floating" in entry
        source = root / "ui/page.py"
        write(
            source,
            source.read_text(encoding="utf-8")
            + """
    def apply_studio_choice(self, value):
        self.chosen = value

    def export_studio_state(self):
        return {"score": getattr(self, "score", 0)}

    def restore_studio_state(self, state):
        self.score = state["score"]
""",
        )
        write(root / "ui/studio-choice.json", '{"question":"选个标题","options":["笔记","灵感"],"selected":"笔记"}')
        send(2, "progress", message="添加标题")
        qtbot.waitUntil(lambda: page._track.progress == "添加标题")
        send(3, "stage", hint="选一个标题")
        qtbot.waitUntil(lambda: page._track.signal == "3")
        assert page.rpc_trial(folder.name)["ok"]
        trial = page.trial
        assert trial.widget is not None, trial.error
        trial.options[1].click()
        trial.like.click()
        trial.widget.score = 17
        trial.retry.click()
        assert trial.widget.chosen == "灵感" and trial.widget.score == 17
        assert len(page._track.session.revisions) == 1
        trial.widget.score = 23
        registry.unload_plugin(hub)
        qtbot.wait(300)
        page = open_hub()
        track = page._track
        assert track and track.folder == folder and track.deferred and track.session.liked == 1
        assert page.trial.widget is None and track.selection["selected"] == "灵感"
        assert track.brief == "可以选择标题的便签"
        assert page.rpc_trial(folder.name)["ok"]
        assert page.trial.widget.chosen == "灵感" and page.trial.widget.score == 23
        assert len(track.session.revisions) == 1
        send(4, "progress", message="继续改进")
        qtbot.waitUntil(lambda: page._track.progress == "继续改进")
        assert not (track.session.base / "plugins" / name).exists()
        assert "score" not in (folder / "record.json").read_text(encoding="utf-8")
        # 无需再次提交或手点重载。原地写入和原子替换都要生效。
        trial = page.trial
        first = trial.widget
        good = source.read_text(encoding="utf-8")
        trial.install.click()
        assert trial.reviewing
        write(source, "def broken(")
        qtbot.wait(50)
        edited = good.replace("self.chosen = value", 'self.chosen = value + "!"')
        tmp = source.with_suffix(".tmp")
        write(tmp, edited)
        tmp.replace(source)
        qtbot.waitUntil(lambda: trial.widget is not first and trial.widget is not None, timeout=5000)
        assert not trial.reviewing and trial.widget.score == 23 and trial.widget.chosen == "灵感!"
        assert len(track.session.revisions) == 1 and trial.title.text() == "实时预览"
        assert "试试看" not in trial.notice.text() and "继续改进" in trial.notice.text()
        second = trial.widget
        write(source, edited)
        qtbot.wait(500)
        assert trial.widget is second
        write(source, 'raise ValueError("修复后自动恢复")\n' + edited)
        qtbot.waitUntil(lambda: bool(trial.error), timeout=5000)
        assert "修复后自动恢复" in trial.error, trial.error
        assert trial.install.isHidden() and not track.session.ready
        write(source, edited)
        qtbot.waitUntil(lambda: trial.widget is not None, timeout=5000)
        assert trial.widget.score == 23 and trial.widget.chosen == "灵感!"
        third = trial.widget
        send(5, "stage", hint="试试更新")
        qtbot.waitUntil(lambda: track.loaded_signal == "5")
        assert trial.widget is third and len(track.session.revisions) == 2
        assert "试试更新" in trial.notice.text()
        assert len(list((folder / "versions").iterdir())) == 2
        assert not track.live
        assert json.loads((folder / "result.json").read_bytes())["revision"] == "5"
        page.trial.back.click()
        asset = root / "ui/icons/button.txt"
        asset.parent.mkdir()
        write(asset, "1")
        qtbot.wait(500)
        assert trial.widget is third
        page.rpc_trial(folder.name)
        qtbot.waitUntil(lambda: trial.widget is not third)
        fourth = trial.widget
        write(asset, "2")
        qtbot.waitUntil(lambda: trial.widget is not fourth)
        assert trial.widget.score == 23 and trial.widget.chosen == "灵感!"
        assert len(track.session.revisions) == 2 and not (track.session.base / "plugins" / name).exists()
        page.trial.back.click()
        assert page.rpc_dismiss_track()["ok"]
        assert all(t.folder != folder for t in UITrial.restore_all())
        page.rpc_draft("未提交的想法", position="window", together=False)
        registry.unload_plugin(hub)
        qtbot.wait(300)
        page = open_hub()
        qtbot.waitUntil(lambda: bool(page._studio_draft))
        assert page._studio_draft["brief"] == "未提交的想法"
        assert page._studio_draft["position"] == "window" and not page._studio_draft["together"]
        page.rpc_draft(active=False)
    finally:
        chat._clear_attachments()
        chat.input_area.clear()
        registry.unload_plugin(hub)
        if loaded:
            assert registry.load_plugin(hub, plugins / hub)
