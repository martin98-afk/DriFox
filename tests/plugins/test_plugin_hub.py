"""插件扩展的真实离屏 Servo 交互，覆盖 Qt / Web 边界和宿主分派。"""

from importlib import import_module
import json
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget
import pytest

from app.plugins.capabilities.providers import ui_core
from app.plugins.registries import sidebar_entries
from app.widgets.servo_view import servo_host_path


pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def hub(qtbot, monkeypatch, fresh_registry):
    web = import_module("plugins.plugin-hub.ui.page")
    reg = fresh_registry
    reg.register_floating_card(
        "test-card", "same", QWidget, container="left", title="A 卡片", metadata={"sidebar_group": "custom"}
    )
    reg.register_window("test-window", "same", QWidget, title="B 窗口", group="custom")
    reg.register_sidebar_item("test-action", "action", "C 回调", group="custom", on_click=lambda ctx: None)
    monkeypatch.setattr(sidebar_entries, "get_pinned_plugins", set)
    monkeypatch.setattr(reg, "toggle_floating_card", Mock())
    host = Mock(_window_id="global")
    host._card_manager.is_card_visible.return_value = False
    host.workbench_panel.has_card_tab.return_value = False
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: host)
    api = ui_core._plugin_entries(host)()
    monkeypatch.setattr(web, "caps_for", lambda name, **_: (lambda: api) if name == "plugin.entries" else None)

    window = QWidget()
    qtbot.addWidget(window)
    layout = QHBoxLayout(window)
    page = web.PluginHubPage()
    page.setFixedWidth(300)
    layout.addWidget(page)
    outside = QPushButton("外部")
    outside.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    layout.addWidget(outside)
    window.resize(480, 480)
    window.show()

    def js(source):
        results = []
        page.view.page().runJavaScript(source, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=2000)
        return results[0]

    def point(selector, button=None):
        # 只向离屏控件投递 Qt 事件，实际命中测试和 contextmenu 由 Servo 完成。
        view = page.view.focusProxy()
        x, y = js(
            f"(() => {{const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
            "return [r.left + r.width / 2, r.top + r.height / 2]})()"
        )
        pos = QPoint(round(x), round(y))
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(pos),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(view, move)
        if button:
            qtbot.mouseClick(view, button, pos=pos)

    try:
        qtbot.waitUntil(lambda: page._ready, timeout=10000)
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.hub-open').length") == 3)
        yield SimpleNamespace(page=page, outside=outside, js=js, point=point, api=api, reg=reg, host=host)
    finally:
        reg.destroy_all_windows()


def test_context_menu_and_search_blur_outside_without_swallowing_click(hub, qtbot):
    js = hub.js
    hub.point(".hub-open .hub-title", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.menu')") is True)
    assert js("Array.from(document.querySelectorAll('.menu li'), el => el.textContent)") == [
        "移到下方",
        "移到左侧",
        "移到右侧",
        "替换聊天区",
        "弹出",
        "固定到常驻区",
    ]
    assert js("document.querySelector('.menu [aria-selected=true]').textContent") == "移到左侧"
    hub.reg.toggle_floating_card.assert_not_called()
    with qtbot.waitSignal(hub.outside.clicked):
        qtbot.mouseClick(hub.outside, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!document.querySelector('.menu') && document.activeElement === document.body") is True)
    assert not hub.page.view.hasFocus()
    hub.point(".search input", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("document.activeElement === search.input") is True)
    js("search.input.value = 'test'; search.input.dispatchEvent(new Event('input'))")
    qtbot.mouseClick(hub.outside, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("document.activeElement !== search.input") is True)
    assert js("search.input.value") == "test"
    assert not hub.page._watching


def test_hover_move_then_left_click_opens_once(hub, qtbot):
    hub.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: hub.js("document.querySelector('.hub-position').offsetWidth") > 0)
    hub.point('.hub-position[title="移到右侧"]', Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    hub.reg.toggle_floating_card.assert_called_once_with("same")
    assert hub.reg.get_floating_cards()["same"].container == "right"
    hub.page.show_card()
    qtbot.waitUntil(lambda: hub.js("document.querySelector('.hub-place').textContent") == "右侧")
    hub.reg.toggle_floating_card.reset_mock()
    hub.host.workbench_panel.has_card_tab.return_value = True
    hub.host.workbench_panel.current_tab_id.return_value = "same"
    hub.host.is_workbench_shown.return_value = True
    assert hub.api["move"]("card", "same", "right")
    hub.reg.toggle_floating_card.assert_not_called()
    hub.point(".hub-open .hub-title", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    hub.reg.toggle_floating_card.assert_called_once_with("same")


def test_quick_popout_opens_real_window_and_only_offers_valid_actions(hub, qtbot):
    js = hub.js
    assert js("document.querySelectorAll('.hub-more').length") == 0
    hub.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-popout').offsetWidth") > 0)
    hub.point(".hub-popout", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    assert hub.reg.get_open_windows()["popout:same"].isVisible()
    hub.reg.toggle_floating_card.assert_not_called()
    hub.page.show_card()
    qtbot.waitUntil(lambda: js("window.innerWidth") == 300)
    hub.point(".hub-row:nth-child(3) .hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: js("document.querySelector('.menu')?.textContent") == "弹出固定到常驻区")
    hub.point(".menu li", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    assert set(hub.reg.get_open_windows()) == {"popout:same", "same"}
    hub.page.show_card()
    qtbot.waitUntil(lambda: js("window.innerWidth") == 300)
    hub.point(".hub-row:nth-child(4) .hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: js("document.querySelector('.menu')?.textContent") == "固定到常驻区")
    assert not hub.page.rpc_popout("action", "sidebar")["ok"]
    assert not hub.page.rpc_popout("missing", "card")["ok"]
    assert not hub.page.rpc_move("action", "left")["ok"]
    assert not hub.page.isHidden()


def test_menu_keyboard_and_hide_resume(hub, qtbot):
    page = hub.page
    hub.point(".search input", Qt.MouseButton.LeftButton)
    qtbot.keyClick(page.view.focusProxy(), Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: hub.js("document.activeElement.matches('.hub-open')") is True)
    qtbot.keyClick(page.view.focusProxy(), Qt.Key.Key_Right)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    qtbot.keyClick(page.view.focusProxy(), Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: hub.js("document.activeElement.textContent") == "移到下方")
    qtbot.keyClick(page.view.focusProxy(), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: hub.js("document.activeElement.matches('.hub-open')") is True)
    hub.reg.toggle_floating_card.assert_not_called()
    hub.point(".hub-icon", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    page.hide()
    assert not page._watching
    page._suspend_view()
    page.show_card()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.hub-open')") is True)
    hub.point(".hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    qtbot.mouseClick(hub.outside, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: hub.js("!document.querySelector('.menu')") is True)


def test_menu_move_rejects_stale_entries_and_keeps_failures_visible(hub, qtbot):
    hub.point(".hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    hub.api["popout"] = Mock(return_value=False)
    hub.point(".menu li:nth-of-type(5)", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: hub.api["popout"].called)
    assert hub.page.isVisible()
    hub.api["popout"].assert_called_once_with("card", "same")
    hub.point(".hub-icon", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    hub.point(".menu li", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    assert hub.reg.get_floating_cards()["same"].container == "bottom"
    hub.reg.toggle_floating_card.assert_called_once_with("same")
    hub.api["grouped"] = lambda: {"custom": []}
    assert not hub.page.rpc_popout("same", "card")["ok"]
    assert not hub.page.rpc_move("same", "right")["ok"]
    hub.api["popout"].assert_called_once()


def test_long_list_recycles_rows_and_keeps_actions_on_their_card(hub, qtbot):
    items = [
        {"kind": "card", "key": str(i), "plugin_name": "demo", "title": f"工具 {i}", "container": "right"}
        for i in range(210)
    ]
    hub.api.update(grouped=lambda: {"custom": items}, icon_path=None, popout=Mock(return_value=True))
    hub.page.setFixedWidth(224)
    hub.page.refresh()
    js = hub.js
    qtbot.waitUntil(lambda: js("list.isVirtual() && window.innerWidth === 224") is True)
    js("grid.scrollTop = grid.scrollHeight")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-row:last-child .hub-open')?.title") == "工具 209")
    assert js("document.querySelectorAll('.hub-open').length") < 40
    assert js("document.querySelector('.hub-row:last-child').getBoundingClientRect().bottom") <= 480
    hub.page.setFixedWidth(430)
    qtbot.waitUntil(lambda: js("list.items.length") == 106)
    js("grid.scrollTop = grid.scrollHeight")
    last = ".hub-row:last-child .hub-card:last-child"
    qtbot.waitUntil(lambda: js(f"document.querySelector('{last} .hub-open')?.title") == "工具 209")
    hub.point(f"{last} .hub-icon")
    qtbot.waitUntil(lambda: js(f"document.querySelector('{last} .hub-popout').offsetWidth") > 0)
    hub.point(f"{last} .hub-popout", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    hub.api["popout"].assert_called_once_with("card", "209")


def test_focus_transfer_dismisses_menu_and_pin_does_not_open(hub, qtbot):
    hub.point(".hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    hub.outside.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    hub.outside.setFocus()
    qtbot.waitUntil(lambda: hub.js("!document.querySelector('.menu')") is True)
    assert hub.outside.hasFocus()
    assert not hub.page._watching

    hub.api["set_pinned"] = Mock(return_value=["test-card"])
    hub.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: hub.js("document.querySelector('.hub-pin-action').offsetWidth") > 0)
    hub.point(".hub-pin-action", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: hub.api["set_pinned"].called)
    hub.api["set_pinned"].assert_called_once_with("test-card", True)
    hub.reg.toggle_floating_card.assert_not_called()
    assert hub.page.isVisible()


def test_position_preview_has_no_side_effect_and_center_click_still_activates(hub, qtbot):
    js = hub.js
    hub.api["move"] = Mock(return_value=True)
    hub.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-position').offsetWidth") > 0)
    hub.point('.hub-position[title="移到右侧"]')
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-intent').textContent") == "移到右侧")
    assert js("document.querySelector('.previewing').dataset.dock") == "right"
    assert js("document.querySelector('.hub-position.current').title") == "移到左侧"
    assert hub.reg.get_floating_cards()["same"].container == "left"
    hub.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-open').parentElement.dataset.dock") == "left")
    hub.point(".hub-open", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    hub.api["move"].assert_not_called()
    hub.reg.toggle_floating_card.assert_called_once_with("same")


def test_search_shortcut_and_enter_skip_composition(hub, qtbot):
    view = hub.page.view.focusProxy()
    view.setFocus()
    qtbot.keyClick(view, Qt.Key.Key_Slash)
    qtbot.waitUntil(lambda: hub.js("document.activeElement === search.input") is True)
    hub.js("""
        search.input.value = '卡片';
        search.input.dispatchEvent(new Event('input'));
        search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',isComposing:true,bubbles:true}));
    """)
    assert hub.js("document.querySelector('.hub-count').textContent") == "1 / 3"
    hub.reg.toggle_floating_card.assert_not_called()
    qtbot.keyClick(view, Qt.Key.Key_Return)
    qtbot.waitUntil(hub.page.isHidden)
    hub.reg.toggle_floating_card.assert_called_once_with("same")


@pytest.fixture
def studio(hub, monkeypatch, tmp_path, qtbot):
    page_module = import_module("plugins.plugin-hub.ui.page")
    from app.plugins import ui_trial as preview
    from app.plugins.managers.plugin_manager import PluginManager
    from tools.eol_guard import write_text_keep_eol

    root = tmp_path / "plugins/test-card"
    (root / "ui").mkdir(parents=True)
    write_text_keep_eol(root / "ui/__init__.py", "# 原插件")
    info = SimpleNamespace(plugin_type="user", path=root, overridden_by="")
    monkeypatch.setitem(PluginManager.get_instance()._plugins, "test-card", info)
    monkeypatch.setattr(preview, "get_app_data_dir", lambda: tmp_path)
    hub.writer = Mock()
    hub.user_plugins = {"test-card"}

    def capability(name, **_):
        if name == "plugin.entries":
            return lambda: hub.api
        if name == "plugin.read":
            return lambda: {"get": lambda s: SimpleNamespace(is_system=s not in hub.user_plugins)}
        if name == "plugin.trial":
            return preview.UITrial
        if name == "input.write":
            return hub.writer
        return None

    monkeypatch.setattr(page_module, "caps_for", capability)
    hub.page.window().resize(485, 710)
    hub.page.refresh()
    qtbot.waitUntil(lambda: hub.js("entries.some(t => t.editable)") is True)
    return hub


def test_studio_sample_preserves_position_and_mode_across_suspension(studio, qtbot):
    page, js = studio.page, studio.js
    studio.point(".hub-create", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    assert js("document.querySelector('.studio-footer button').disabled")
    studio.point(".studio-examples button:last-child", Qt.MouseButton.LeftButton)
    studio.point(".studio-mode button:last-child", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: page._studio_draft.get("together") is False)
    assert page._studio_draft["position"] == "completion"
    assert js("document.querySelectorAll('.studio-choices button').length") == 6
    assert js("document.querySelector('.studio-diagram').dataset.dock") == "completion"
    studio.writer.assert_not_called()
    page.hide()
    page._suspend_view()
    page.show_card()
    qtbot.waitUntil(lambda: page._ready)
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    assert "润色" in js("document.getElementById('studio-brief').value")
    assert js("document.querySelector('.studio-mode button:last-child').getAttribute('aria-pressed')") == "true"
    studio.point(".studio-footer button", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(page.isHidden)
    studio.writer.assert_called_once()
    request = studio.writer.call_args
    assert request.args[0].startswith("/plugin-creator") and "润色" in request.args[0]
    assert "直接制作" in request.kwargs["context_text"]
    assert 'container="completion"' in request.kwargs["context_text"]
    assert str(page._track.folder) in request.kwargs["context_text"]
    assert page._studio_draft is None
    page.show_card()
    qtbot.waitUntil(lambda: js("studio.panel.hidden && !document.querySelector('.track').hidden"))
    assert js("document.querySelectorAll('.track-stars .lit').length") == 1


def test_studio_edit_menu_and_revalidation(studio, qtbot):
    page, js = studio.page, studio.js
    assert page.rpc_entries()["targets"] == [{"plugin": "test-card", "title": "A 卡片"}]
    studio.point(".hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: js("document.querySelector('.menu li:last-child')?.textContent") == "让 AI 修改")
    studio.point(".menu li:last-child", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    assert js("document.querySelector('.studio-diagram').hidden")
    js("document.querySelector('#studio-brief').value = '保留筛选'; studio.open(''); studio.open('test-card')")
    assert js("document.querySelector('#studio-brief').value") == "保留筛选"
    studio.user_plugins.clear()
    assert not page.rpc_create("重新设计", "keep", "test-card")["ok"]
    assert not page.rpc_create("新插件", "keep")["ok"]
    assert not page.rpc_create("  ", "left")["ok"]
    assert not page.rpc_create("新插件", "not-a-position")["ok"]
    assert page.isVisible()
    studio.writer.assert_not_called()
    studio.user_plugins.add("test-card")
    studio.writer.side_effect = RuntimeError("未打开聊天")
    assert not page.rpc_create("保留筛选", "keep", "test-card")["ok"]
    assert page.isVisible()
    studio.writer.side_effect = None
    assert page.rpc_create("保留筛选", "keep", "test-card")["ok"]
    request = studio.writer.call_args
    assert "/ui-plugin-creator 修改 test-card 的试制副本" in request.args[0]
    assert "保留当前入口" in request.kwargs["context_text"]
    assert "question" in request.kwargs["context_text"]


def test_inline_trial_failure_retry_and_edit_in_place(studio, qtbot):
    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    result = page.rpc_create("做一个便签", "left")
    assert result["ok"]
    track = page._track
    root = track.session.work / "draft-ui"
    (root / ".drifox-plugin").mkdir(parents=True)
    (root / "ui").mkdir()
    manifest = {"name": root.name, "version": "0.1.0", "components": {"ui": True}, "api_version": 2, "capabilities": []}
    write(root / ".drifox-plugin/plugin.json", json.dumps(manifest))
    path = root / "ui/__init__.py"
    write(path, "def register_ui(registry):\n    raise ValueError('登记失败')\n")
    assert page.rpc_trial(track.folder.name)["ok"]
    assert page.trial.isVisible() and not page.trial.install.isVisible()
    assert "登记失败" in page.trial.error and "第 2 行" in page.trial.error
    assert "ui/__init__.py" in page.trial.content.toPlainText()
    write(
        path,
        """from PyQt5.QtWidgets import QLineEdit

def register_ui(registry):
    registry.register_floating_card("draft-ui", "quick", QLineEdit, "left")
""",
    )
    page.trial.retry.click()
    assert not page.trial.error, page.trial.error
    widget = page.trial.widget
    widget.setText("试用输入")
    assert widget.text() == "试用输入"
    assert studio.reg.get_floating_cards().get("quick") is None
    page.trial.like.click()
    page.trial.edit.click()
    qtbot.waitUntil(lambda: studio.js("!studio.panel.hidden"))
    assert page.rpc_create("改一下", "keep", revising=True)["ok"]
    assert "我喜欢第 1 版" in studio.writer.call_args.kwargs["context_text"]
    assert str(track.session.work) in studio.writer.call_args.kwargs["context_text"]
    assert page._track is track
    assert page.rpc_dismiss_track()["ok"] and not page._watcher.directories()


def test_studio_generic_creation_still_works(studio):
    assert studio.page.rpc_create()["ok"]
    assert studio.writer.call_args.args[0].startswith("/plugin-creator")
    assert studio.writer.call_args.kwargs == {"append": True, "focus": True}
    assert studio.page._track is None


def test_studio_keeps_inspiration_open_and_large_text_subtitles_on_one_line(studio, qtbot):
    items = [
        {
            "plugin_name": f"test-{i}",
            "key": str(i),
            "kind": "card",
            "title": f"宽栏测试 {i}",
            "container": "full" if i % 2 else "completion",
        }
        for i in range(18)
    ]
    studio.api.update(grouped=lambda: {"custom": items}, icon_path=None)
    studio.page.setFixedWidth(428)
    studio.page.refresh()
    js = studio.js
    js("document.body.style.fontSize = '20px'")
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.hub-open').length") == 18)
    studio.point(".hub-create", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    js("document.querySelector('.studio-examples button').click()")
    studio.point(".studio-footer button", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.track.waiting.open')"))
    assert studio.page.isVisible()
    assert "随手记" in js("document.querySelector('.track-idea').textContent")
    assert js("document.querySelector('.hub-body').offsetHeight") == 0
    studio.point(".track-banner", Qt.MouseButton.LeftButton)
    for width in (428, 401, 552, 300):
        studio.page.setFixedWidth(width)
        qtbot.waitUntil(lambda: js("window.innerWidth") == width)
        qtbot.waitUntil(lambda: js("document.querySelector('.hub-place').offsetWidth") > 0)
        assert js("""Array.from(document.querySelectorAll('.hub-place')).every(node => {
            const rect = node.getBoundingClientRect();
            const parent = node.closest('.hub-card').getBoundingClientRect();
            const title = node.previousElementSibling.getBoundingClientRect();
            return rect.bottom <= parent.bottom && title.bottom <= rect.top &&
                node.scrollHeight <= node.clientHeight && node.scrollWidth <= node.clientWidth;
        })""")


def test_web_studio_on_stage_renders_live_editor_and_reports_script_failure(studio, qtbot):
    import subprocess
    import sys
    from pathlib import Path

    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    scripts = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator/scripts"
    studio.js("document.querySelector('.hub-create').click()")
    studio.js("document.querySelector('.studio-examples button').click()")
    studio.js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: studio.js("!!document.querySelector('.track.open')"))
    root = page._track.session.work / "draft-web"

    def run(script, *args):
        subprocess.run([sys.executable, str(scripts / script), str(root), *args], check=True, timeout=30)

    run("scaffold_ui.py", "--title", "真实界面", "--ui", "web", "--position", "right")
    run("preview_ui.py", "--stage")
    trial = page.trial
    qtbot.waitUntil(lambda: trial.isVisible() and (trial.install.isEnabled() or bool(trial.error)), timeout=10000)
    assert not trial.error, trial.error
    widget = trial.widget
    widget.run_js("""(() => {
        const node = document.querySelector('textarea');
        node.value = '我在试用';
        node.dispatchEvent(new Event('input'));
    })()""")
    qtbot.waitUntil(lambda: widget._draft == "我在试用")
    widget.run_js("document.querySelector('button').click()")
    qtbot.waitUntil(lambda: widget._draft == "")
    assert "draft-web" not in studio.reg.get_floating_cards()
    jsfile = root / "ui/view.js"
    original = jsfile.read_text()
    write(jsfile, "\n\nthrow new Error('稿件载入失败');\n")
    run("preview_ui.py", "--stage")
    qtbot.waitUntil(lambda: bool(trial.error), timeout=10000)
    assert "view.js · 第 3 行" in trial.error and "稿件载入失败" in trial.error
    assert not trial.install.isVisible()
    assert len(page._track.session.revisions) == 1 and page._track.session.ready is None
    write(jsfile, original)
    source = root / "ui/page.py"
    original_page = source.read_text()
    write(source, original_page.replace('self.emit("state",', 'raise ValueError("初始化失败")  # '))
    trial.retry.click()
    qtbot.waitUntil(lambda: bool(trial.error), timeout=10000)
    assert "ui/page.py" in trial.error and "初始化失败" in trial.error
    assert not trial.install.isVisible() and page._track.session.ready is None
    write(source, original_page)
    trial.retry.click()
    qtbot.waitUntil(lambda: trial.install.isEnabled(), timeout=10000)
    assert trial.widget and not trial.error
    assert len(page._track.session.revisions) == 2


def test_quick_templates_retain_widgets_feedback_and_draft(studio, qtbot):
    page, js = studio.page, studio.js
    js("document.querySelector('.hub-create').click()")
    js("document.querySelector('.studio-routes button:last-child').click()")
    js("document.querySelector('.studio-title').value = '收工清单'")
    js("document.querySelector('.studio-palette button:nth-of-type(2)').click()")
    qtbot.waitUntil(lambda: page._studio_draft.get("tint") == "#087864")
    js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: page.trial.isVisible())
    first = page._track
    card = page.trial.widget
    assert card.heading.text() == "收工清单" and card.accent == "#087864"
    assert card.path is None and not page.trial.error
    card.input.setText("工作记录")
    qtbot.keyClick(card.input, Qt.Key.Key_Return)
    card.tasks.item(0).setCheckState(Qt.CheckState.Checked)
    assert "全部完成" in card.status.text()
    card.tasks.setCurrentRow(0)
    card.remove.click()
    assert card.undo.isVisible() and not card.tasks.count()
    card.undo.click()
    assert card.tasks.item(0).text() == "工作记录" and "全部完成" in card.status.text()
    assert first.session.plugin not in studio.reg.get_floating_cards()
    studio.writer.assert_not_called()
    page.trial.back.click()
    assert page.rpc_start_template("focus", "window", "", "#285ecb")["ok"]
    focus = page.trial.widget
    focus.lengths[0].click()
    focus.action.click()
    assert focus.timer.isActive()
    focus.action.click()
    assert focus.action.text() == "继续"
    focus.action.click()
    focus.end = 0
    focus._tick()
    assert focus.rounds == 1 and not focus.timer.isActive()
    page.trial.back.click()
    assert page.rpc_start_template("lines", "left", "", "#8042b6")["ok"]
    lines = page.trial.widget
    lines.example.click()
    assert lines.result.toPlainText().splitlines() == ["苹果", "梨", "橙子"]
    lines.unique.click()
    assert len(lines.result.toPlainText().splitlines()) == 4
    page.trial.back.click()
    assert page.rpc_switch_project(first.folder.name)["ok"]
    assert page.rpc_trial(first.folder.name)["ok"]
    assert page.trial.widget is card and "全部完成" in card.status.text()
    assert len(first.session.revisions) == 1
    page.trial.edit.click()
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    js("document.querySelector('.studio-feedback button').click()")
    qtbot.waitUntil(lambda: js("document.querySelector('#studio-brief').value.includes('常用操作')"))
    js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: studio.writer.called)
    assert "常用操作" in studio.writer.call_args.args[0]
    assert "--result" in studio.writer.call_args.kwargs["context_text"]
    assert first.waiting
    assert page.rpc_trial(first.folder.name)["ok"]
    assert page.trial.widget is card and card.tasks.count() == 1


def test_template_input_is_bounded_and_project_cache_releases_oldest(studio):
    page = studio.page
    for args in (
        ("../ui", "left", "", "#285ecb"),
        ("lines", "none", "", "#285ecb"),
        ("focus", "left", "bad\nname", "#285ecb"),
        ("lines", "right", "", "unsupported"),
    ):
        assert not page.rpc_start_template(*args)["ok"]
    assert not page._track
    projects = []
    for i in range(4):
        assert page.rpc_start_template("lines", "right", f"工具 {i}", "#285ecb")["ok"]
        projects.append(page._track)
        page.trial.back.click()
    assert len(page._panels) == 3 and projects[0].session.ready is None
    assert not page.rpc_switch_project("../")["ok"]
    for _ in range(4):
        assert page.rpc_dismiss_track()["ok"]
    assert not page._projects and not page._track and not page._panels
    assert not page._watcher.directories()


def test_stage_reports_current_render_result_and_hides_premature_trial(studio, qtbot):
    import subprocess
    import sys
    from pathlib import Path
    from tools.eol_guard import write_text_keep_eol as write

    page, js = studio.page, studio.js
    js("document.querySelector('.hub-create').click()")
    js("document.querySelector('.studio-examples button').click()")
    js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.track.waiting.open')"))
    assert js("document.querySelector('.track-detail .btn').hidden")
    track = page._track
    root = track.session.work / "stage-check"
    (root / "ui").mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    manifest = {"name": root.name, "version": "0.1.0", "components": {"ui": True}, "api_version": 2, "capabilities": []}
    write(root / ".drifox-plugin/plugin.json", json.dumps(manifest))
    path = root / "ui/__init__.py"
    write(path, "def register_ui(registry):\n    raise ValueError('无法读取便签')\n")
    script = (
        Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator/scripts/preview_ui.py"
    )

    def run(*args):
        return subprocess.run(
            [sys.executable, str(script), str(root), *args], capture_output=True, text=True, timeout=20
        )

    assert run("--stage").returncode == 0
    qtbot.waitUntil(lambda: bool(page.trial.error))
    result = run("--result")
    assert result.returncode and "无法读取便签" in result.stderr
    write(
        path,
        """from PyQt5.QtWidgets import QLineEdit

def register_ui(registry):
    registry.register_floating_card("stage-check", "notes", QLineEdit, "right", title="工作便签")
""",
    )
    assert run("--stage", "--try", "输入一个词", "--changes", "修复启动问题").returncode == 0
    assert "尚未收到" in run("--result").stdout
    qtbot.waitUntil(lambda: page.trial.widget is not None)
    assert page.trial.widget.isVisible()
    assert "输入一个词" in page.trial.notice.text() and "修复启动问题" in page.trial.notice.text()
    page.trial.widget.setText("仅保留在试用控件")
    assert "已显示" in run("--result").stdout
    assert "仅保留在试用控件" not in (track.folder / "result.json").read_text()
