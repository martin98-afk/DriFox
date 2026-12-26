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
    hub.js('''
        search.input.value = '卡片';
        search.input.dispatchEvent(new Event('input'));
        search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',isComposing:true,bubbles:true}));
    ''')
    assert hub.js("document.querySelector('.hub-count').textContent") == "1 / 3"
    hub.reg.toggle_floating_card.assert_not_called()
    qtbot.keyClick(view, Qt.Key.Key_Return)
    qtbot.waitUntil(hub.page.isHidden)
    hub.reg.toggle_floating_card.assert_called_once_with("same")
