"""插件扩展的真实离屏 Servo 交互，覆盖 Qt / Web 边界和宿主分派。"""

from importlib import import_module
import json
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget
import pytest

from plugins.qt_frontend.capabilities import ui_core
from plugins.qt_frontend import sidebar_entries
from plugins.qt_frontend.widgets.servo_view import servo_host_path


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
        return pos

    try:
        qtbot.waitUntil(lambda: page._ready, timeout=10000)
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.hub-open').length") == 3)
        yield SimpleNamespace(page=page, outside=outside, js=js, point=point, api=api, reg=reg, host=host)
    finally:
        reg.destroy_all_windows()


def test_servo_hub_long_press_drags_unopened_card_to_bottom(hub, qtbot, monkeypatch):
    window = hub.page.window()
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: window)
    reveal = Mock()
    monkeypatch.setattr(hub.reg, "reveal_floating_card", reveal)
    pos = hub.point('.hub-card[data-dock="left"] .hub-open')
    surface = hub.page.view.focusProxy()
    qtbot.mousePress(surface, Qt.MouseButton.LeftButton, pos=pos)
    try:
        moved = pos + QPoint(24, 0)
        QApplication.sendEvent(surface, QMouseEvent(
            QEvent.MouseMove, QPointF(moved), QPointF(surface.mapToGlobal(moved)),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        ))
        qtbot.waitUntil(lambda: getattr(window, "_plugin_entry_drag", None) is not None, timeout=2200)
        assert hub.reg.get_floating_card_widget("same") is None
        point = QPoint(window.width() // 2, window.height() - 70)
        for kind, button, buttons in (
            (QEvent.Type.MouseMove, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton),
        ):
            event = QMouseEvent(
                kind,
                QPointF(point),
                QPointF(window.mapToGlobal(point)),
                button,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(window, event)
        qtbot.waitUntil(lambda: reveal.called)
        assert hub.reg.get_floating_cards()["same"].container == "bottom"
        hub.reg.toggle_floating_card.assert_not_called()
    finally:
        qtbot.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=pos)


def test_installed_entries_and_theme_refresh_via_ui_event_bus(hub, monkeypatch):
    from plugins.foundation.infra.ui_event_bus import EV_PLUGIN_ENTRIES_CHANGED, EV_THEME_CHANGED, UIEventBus

    bus = UIEventBus()
    entries, theme = Mock(), Mock()
    monkeypatch.setattr(hub.page, "refresh", entries)
    monkeypatch.setattr(hub.page, "refresh_style", theme)
    bus.subscribe(EV_PLUGIN_ENTRIES_CHANGED, hub.page._on_entries_changed)
    bus.subscribe(EV_THEME_CHANGED, hub.page._on_theme_changed)
    bus.publish(EV_PLUGIN_ENTRIES_CHANGED, plugin="firefly-jar")
    bus.publish(EV_THEME_CHANGED, theme="dark")
    entries.assert_called_once_with()
    theme.assert_called_once_with()


def test_hidden_entry_changes_refresh_once_on_reopen(hub, monkeypatch):
    page = hub.page
    payload = Mock(wraps=page._payload)
    monkeypatch.setattr(page, "_payload", payload)
    page.hide()
    for _ in range(10):
        page._on_entries_changed({})
    payload.assert_not_called()
    page.show_card()
    payload.assert_called_once_with()


def test_context_menu_and_search_blur_outside_without_swallowing_click(hub, qtbot):
    js = hub.js
    hub.point(".hub-open .hub-title", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.menu')") is True)
    assert js("Array.from(document.querySelectorAll('.menu li'), el => el.textContent)") == [
        "移到下方",
        "移到左侧",
        "移到右侧",
        "替换聊天区",
        "移到输入框上方",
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


def _open_positions(hub, qtbot, row="", *, hover=False):
    selector = (row + " .hub-dock").strip()
    qtbot.waitUntil(lambda: hub.js(f"document.querySelector('{selector}').offsetWidth") > 0)
    hub.point(selector, None if hover else Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.hub-picker')"))


def test_compact_action_gaps_are_inert(studio, qtbot):
    js = studio.js
    studio.page.setFixedWidth(401)
    # Servo 先更新视口，随后才会触发 resize 并重排卡片。等实际双列布局再取悬停坐标。
    qtbot.waitUntil(
        lambda: js("window.innerWidth === 401 && document.querySelectorAll('.hub-row')[1]?.children.length === 2")
    )
    studio.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-actions').offsetWidth") > 0)
    buttons = js("""Array.from(document.querySelector('.hub-actions').children, b=>{
        const r=b.getBoundingClientRect();return [r.left,r.right,r.top+r.height/2,b.textContent]
    })""")
    assert [b[3] for b in buttons] == ["位置", "固定", "标注"]
    assert all(b[1] - b[0] >= 34 for b in buttons)
    studio.api.update(set_pinned=Mock(), move=Mock(), activate=Mock(), begin_drag=Mock())
    for left, right in zip(buttons, buttons[1:]):
        assert right[0] - left[1] >= 4
        point = QPoint(round((left[1] + right[0]) / 2), round(left[2]))
        assert js(f"document.elementFromPoint({point.x()},{point.y()}).classList.contains('hub-actions')")
        qtbot.mouseClick(studio.page.view.focusProxy(), Qt.MouseButton.LeftButton, pos=point)
    studio.point(".hub-dock")
    studio.point(".hub-pin-action")
    qtbot.wait(310)
    assert js("!document.querySelector('.menu')") and studio.page.view.isVisible()
    for key in ("set_pinned", "move", "activate", "begin_drag"):
        studio.api[key].assert_not_called()
    studio.reg.toggle_floating_card.assert_not_called()


def test_hover_move_then_left_click_opens_once(hub, qtbot, monkeypatch):
    show = Mock()
    monkeypatch.setattr(hub.reg, "_resolve_global_host", lambda: hub.host)
    monkeypatch.setattr(hub.reg, "_show_floating_card", show)
    hub.point(".hub-open .hub-title")
    _open_positions(hub, qtbot, hover=True)
    hub.point('.hub-position[title="移到右侧"]', Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    show.assert_called_once_with("same", main_widget=hub.host)
    hub.reg.toggle_floating_card.assert_not_called()
    assert hub.reg.get_floating_cards()["same"].container == "right"
    hub.page.show_card()
    qtbot.waitUntil(lambda: hub.js("document.querySelector('.hub-place').textContent") == "右侧")
    show.reset_mock()
    hub.reg._workbench_card_tabs["same"] = "global"
    hub.host.workbench_panel.has_card_tab.return_value = True
    hub.host.workbench_panel.current_tab_id.return_value = "same"
    hub.host.is_workbench_shown.return_value = True
    assert hub.api["move"]("card", "same", "right")
    show.assert_not_called()
    hub.reg.toggle_floating_card.assert_not_called()
    hub.point(".hub-open .hub-title", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    hub.reg.toggle_floating_card.assert_called_once_with("same")


def test_quick_popout_opens_real_window_and_only_offers_valid_actions(hub, qtbot):
    js = hub.js
    assert js("document.querySelectorAll('.hub-more').length") == 0
    hub.point(".hub-open .hub-title")
    _open_positions(hub, qtbot)
    hub.point(".hub-popout", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    assert hub.reg.get_open_windows()["popout:same"].isVisible()
    hub.reg.toggle_floating_card.assert_not_called()
    hub.page.show_card()
    qtbot.waitUntil(lambda: js("window.innerWidth") == 300)
    hub.point(".hub-row:nth-child(3) .hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: js("document.querySelector('.menu li:nth-of-type(6)')?.textContent") == "弹出")
    assert js("document.querySelector('.menu li:nth-of-type(5)').textContent") == "移到输入框上方"
    hub.point(".menu li:nth-of-type(6)", Qt.MouseButton.LeftButton)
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


def test_window_hover_uses_window_not_card_with_same_id(hub, qtbot, monkeypatch):
    move = Mock(return_value=True)
    monkeypatch.setattr(hub.reg, "move_window_to", move)
    row = ".hub-row:nth-child(3)"
    hub.point(row + " .hub-title")
    _open_positions(hub, qtbot, row)
    hub.point(' .hub-position[title="移到右侧"]', Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    move.assert_called_once_with("same", "right")
    assert hub.reg.get_floating_cards()["same"].container == "left"


def test_sidebar_bound_entry_menu_moves_its_card_without_invoking_click(hub, qtbot, monkeypatch):
    click = Mock()
    hub.reg.register_floating_card("test-bind", "editor", QWidget, container="right", title="草稿")
    hub.reg.register_sidebar_item("test-bind", "shortcut", "草稿", card_id="editor", on_click=click)
    move = Mock(return_value=True)
    monkeypatch.setattr(hub.reg, "move_and_reveal_card", move)
    hub.page.refresh()
    selector = '.hub-open[aria-label="草稿"]'
    qtbot.waitUntil(lambda: hub.js(f"""document.querySelector('{selector} .hub-place')?.textContent""") == "右侧")
    hub.point(selector, Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("document.querySelector('.menu li:nth-of-type(5)')?.textContent") == "移到输入框上方")
    hub.point(".menu li:nth-of-type(5)", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    move.assert_called_once_with("editor", "completion")
    click.assert_not_called()


def test_hub_tiles_tint_by_place_label(hub, qtbot):
    """副标题与颜色严格一一对应：副标题文本相同颜色必相同，9 类位置文本互相区分。"""
    js = hub.js
    original = js("entries.map(e => ({...e}))")
    specs = [
        ("card", "left", False, "甲左侧", "k1", "p-card"),
        ("window", "left", False, "乙左侧", "k2", "p-win"),
        ("sidebar", "left", False, "戌左侧", "k13", "p-side-docked"),
        ("card", "right", False, "丙右侧", "k3", "p3"),
        ("sidebar", "right", False, "丁右侧", "k4", "p4"),
        ("card", "top", False, "戊上方", "k5", "p5"),
        ("window", "bottom", False, "己下方", "k6", "p6"),
        ("card", "full", False, "庚聊天区", "k7", "p7"),
        ("sidebar", "completion", False, "辛输入框上方", "k8", "p8"),
        ("window", "", False, "壬独立窗口", "k9", "p9"),
        ("sidebar", "", False, "癸点击执行", "k10", "p10"),
        ("card", "left", True, "子新标签页", "k11", "p11"),
        ("window", "left", True, "丑新标签页", "k12", "p12"),
    ]
    payload = [
        {"id": f"{k}:{key}", "key": key, "kind": k, "container": cont, "launcher": launcher,
         "plugin": plugin, "title": title, "badge": "", "icon": "", "pinned": False}
        for k, cont, launcher, title, key, plugin in specs
    ]
    js("entries = " + json.dumps(payload) + "; render();")
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.hub-card:not(.hub-create)').length") == len(specs))
    try:
        rows = js("""Array.from(document.querySelectorAll('.hub-card:not(.hub-create)'), card => {
            const place = card.querySelector('.hub-place')?.textContent || '';
            const icon = card.querySelector('.hub-icon');
            const sub = card.querySelector('.hub-place');
            return {
                title: card.querySelector('.hub-title').textContent,
                place,
                tint: card.style.getPropertyValue('--tint'),
                iconBorderColor: getComputedStyle(icon).borderTopColor,
                placeColor: sub ? getComputedStyle(sub).color : '',
            };
        })""")
        by_title = {row["title"]: row for row in rows}
        assert sorted(r["place"] for r in rows) == sorted([
            "左侧", "左侧", "左侧", "右侧", "右侧", "上方", "下方", "聊天区",
            "输入框上方", "独立窗口", "点击执行", "新标签页", "新标签页",
        ])

        # 副标题同为“左侧”/“右侧”/“新标签页”，即便 kind、container(对 launcher 而言)、plugin 都不同，颜色也完全一致。
        for group in (("甲左侧", "乙左侧", "戌左侧"), ("丙右侧", "丁右侧"), ("子新标签页", "丑新标签页")):
            for m in group[1:]:
                for field in ("tint", "iconBorderColor", "placeColor"):
                    assert by_title[group[0]][field] == by_title[m][field], (group, field)

        # 副标题不同的 9 个类别，底色标量（--tint）、图标边框颜色、副标题文字颜色 9 款各不相同。
        unique_places = set(expected for r in rows for expected in (r["place"],))
        assert len(unique_places) == 9
        assert len({r["tint"] for r in rows}) == 9
        assert len({r["iconBorderColor"] for r in rows}) == 9
        assert len({r["placeColor"] for r in rows}) == 9
    finally:
        js("entries = " + json.dumps(original) + "; render();")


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


def test_menu_move_rejects_stale_entries_and_keeps_failures_visible(hub, qtbot, monkeypatch):
    reveal = Mock()
    monkeypatch.setattr(hub.reg, "reveal_floating_card", reveal)
    hub.point(".hub-open", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    hub.api["popout"] = Mock(return_value=False)
    hub.point(".menu li:nth-of-type(6)", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: hub.api["popout"].called)
    assert hub.page.isVisible()
    hub.api["popout"].assert_called_once_with("card", "same")
    hub.point(".hub-icon", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.menu')") is True)
    hub.point(".menu li", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    assert hub.reg.get_floating_cards()["same"].container == "bottom"
    reveal.assert_called_once_with("same", main_widget=None)
    hub.reg.toggle_floating_card.assert_not_called()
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
    _open_positions(hub, qtbot, last)
    assert js(f"""document.querySelector('.hub-picker').getBoundingClientRect().bottom
                 <= document.querySelector('{last}').getBoundingClientRect().top""")
    hub.point(".hub-popout", Qt.MouseButton.LeftButton)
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


def test_hub_search_combines_plugin_id_and_title(hub, qtbot):
    js = hub.js
    js("search.input.value = '  TEST-WIN   窗口 '; search.input.dispatchEvent(new Event('input'))")
    titles = "Array.from(document.querySelectorAll('.hub-open .hub-title'), node => node.textContent)"
    qtbot.waitUntil(lambda: js(titles) == ["B 窗口"])
    js("search.input.value = '卡片 test-win'; search.input.dispatchEvent(new Event('input'))")
    qtbot.waitUntil(lambda: js(titles) == [])
    assert not js("document.querySelector('.hub-empty').hidden")
    js("search.input.value = ''; search.input.dispatchEvent(new Event('input'))")
    qtbot.waitUntil(lambda: len(js(titles)) == 3)


def test_hub_search_by_task_rank_and_empty_actions(hub, qtbot):
    hub.api["catalog"] = lambda: {
        "plugins": [
            {"name": "test-card", "description": "用窗口预览图纸"},
            {"name": "test-window", "description": "专门解析 CAD 文件"},
        ]
    }
    hub.page.refresh()
    js = hub.js
    qtbot.waitUntil(lambda: js("entries.some(e => e.description === '用窗口预览图纸')") is True)

    def query(text):
        js(f"search.set({json.dumps(text)}); search.input.dispatchEvent(new Event('input'))")
        return js("Array.from(grid.querySelectorAll('.hub-open .hub-title'), n => n.textContent)")

    assert query("窗口") == ["B 窗口", "A 卡片"]
    assert query("cad 窗口") == ["B 窗口"]
    assert query("预览 图纸") == ["A 卡片"]
    assert not query("找不到的插件")
    assert js("document.querySelector('.hub-market').hidden")
    hub.point(".hub-reset", Qt.LeftButton)
    qtbot.waitUntil(lambda: js("!search.input.value && document.activeElement === search.input"))
    assert js("grid.querySelectorAll('.hub-open').length") == 3
    view = hub.page.view.focusProxy()
    for title in ("A 卡片", "B 窗口", "C 回调"):
        qtbot.keyClick(view, Qt.Key_Down)
        qtbot.waitUntil(lambda: js("document.activeElement.getAttribute('aria-label')") == title)
    qtbot.keyClick(view, Qt.Key_Up)
    qtbot.waitUntil(lambda: js("document.activeElement.getAttribute('aria-label')") == "B 窗口")
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: js("document.activeElement === search.input"))
    hub.reg.toggle_floating_card.assert_not_called()


@pytest.mark.parametrize("group", ["custom", "system"])
def test_hub_task_aliases_and_market_dispatch(hub, qtbot, group):
    grouped = {"custom": [], "system": []}
    for name, title in (("system-cleaner", "系统清理"), ("plugin-marketplace", "插件市场"), ("system-browser", "浏览器")):
        target = group if name == "plugin-marketplace" else "custom"
        grouped[target].append({"key": name, "kind": "card", "plugin_name": name, "title": title})
    hub.api["grouped"] = lambda: grouped
    hub.api["activate"] = Mock(return_value=True)
    hub.page.refresh()
    js = hub.js
    qtbot.waitUntil(lambda: js("entries.some(e => e.title === '插件市场')") is True)
    assert js("grid.querySelectorAll('.hub-open').length") == len(grouped["custom"])
    assert hub.page.rpc_entries()["count"] == len(grouped["custom"])
    for term, title in [("清缓存", "系统清理"), ("插件商店", "插件市场"), ("上网", "浏览器"), ("未安装", None)]:
        js(f"search.set({json.dumps(term)}); search.input.dispatchEvent(new Event('input'))")
        assert js("grid.querySelector('.hub-open .hub-title')?.textContent || null") == title
    hub.api["activate"].assert_not_called()
    hub.point(".hub-market", Qt.LeftButton)
    qtbot.waitUntil(hub.page.isHidden)
    hub.api["activate"].assert_called_once_with("card", "plugin-marketplace")


def test_catalog_layout_plugin_is_clickable_and_plain_ui_plugin_readonly(hub, qtbot):
    hub.api["catalog"] = lambda: {
        "plugins": [
            {
                "name": "event-deck",
                "title": "星际观测站",
                "version": "1.2.0",
                "description": "在飞船驾驶台里向当前会话发送消息。",
                "system": False,
                "enabled": True,
                "blocked": False,
                "components": ["ui"],
                "layout_commands": ["orion"],
                "direct_ui": True,
                "places": [{"kind": "command", "key": "orion", "label": "命令 /orion"}],
            },
            {
                "name": "settings-plugin",
                "title": "设置插件",
                "version": "1.0.0",
                "description": "",
                "system": False,
                "enabled": False,
                "blocked": False,
                "components": ["ui"],
                "direct_ui": False,
                "places": [{"kind": "sidebar", "label": "左侧栏"}],
            },
            {
                "name": "terminal",
                "title": "终端",
                "version": "1.0.0",
                "description": "",
                "system": True,
                "enabled": True,
                "blocked": False,
                "components": ["ui", "tools"],
                "direct_ui": False,
                "places": [{"kind": "sidebar", "label": "左侧栏"}],
            },
        ],
        "total": 3,
    }
    hub.api["activate"] = Mock(return_value=True)
    hub.page.refresh()
    js = hub.js
    qtbot.waitUntil(lambda: js("entries.some(e => e.plugin === 'event-deck')") is True)
    row = js("JSON.stringify(entries.find(e => e.plugin === 'event-deck'))")
    info = json.loads(row)
    assert info["kind"] == "layout" and info["key"] == "orion"
    assert js("entries.some(e => e.plugin === 'terminal')") is False
    card = (
        "(() => {const c = [...document.querySelectorAll('.hub-card')]"
        ".find(n => n.querySelector('.hub-title')?.textContent === '星际观测站');"
        "return c ? [c.querySelector('.hub-place')?.textContent || '', c.querySelector('.hub-badge')?.textContent || '', c.dataset.place || ''] : null})()"
    )
    assert js(card) == ["直接改界面", "", "直接改界面"]
    plain = (
        "(() => {const c = [...document.querySelectorAll('.hub-card')]"
        ".find(n => n.querySelector('.hub-title')?.textContent === '设置插件');"
        "return c ? [c.querySelector('.hub-place')?.textContent || '', c.querySelector('.hub-badge')?.textContent || ''] : null})()"
    )
    assert js(plain) == ["左侧栏", "已停用"]
    assert js("document.querySelectorAll('.hub-open').length") == 5
    click_plain = (
        "([...document.querySelectorAll('.hub-card')]"
        ".find(n => n.querySelector('.hub-title')?.textContent === '设置插件')).querySelector('.hub-open').click()"
    )
    js(click_plain)
    assert not hub.api["activate"].called
    click_deck = (
        "([...document.querySelectorAll('.hub-card')]"
        ".find(n => n.querySelector('.hub-title')?.textContent === '星际观测站')).querySelector('.hub-open').click()"
    )
    js(click_deck)
    qtbot.waitUntil(lambda: hub.api["activate"].called)
    hub.api["activate"].assert_called_once_with("layout", "orion")


def test_pin_and_unpin_in_place_including_after_reopening(hub, qtbot, monkeypatch):
    from plugins.foundation.utils import app_state

    pinned = set()
    monkeypatch.setattr(sidebar_entries, "get_pinned_plugins", lambda: pinned)
    monkeypatch.setattr(app_state, "set", lambda key, names: (pinned.clear(), pinned.update(names)))
    monkeypatch.setattr(hub.reg, "refresh_sidebar_launcher", Mock())
    hub.reg.register_sidebar_item("system", "native", "系统常驻", group="system")
    js = hub.js
    original = js("entries.map(e => e.id)")
    assert original == ["card:same", "window:same", "sidebar:action"]
    js("search.input.value = '窗口'; search.input.dispatchEvent(new Event('input'))")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-open .hub-title')?.textContent") == "B 窗口")
    hub.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-pin-action').offsetWidth") > 0)
    hub.point(".hub-pin-action")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-intent').textContent") == "固定")
    assert js("document.querySelector('.hub-card.previewing').dataset.dock") == "pin"
    assert not pinned
    js("window.pinButton = document.querySelector('.hub-pin-action')")
    hub.point(".hub-pin-action", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: pinned == {"test-window"})
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-pin-action')?.title") == "取消固定")
    assert js("entries.map(e => e.id)") == original
    assert js("pinButton === document.querySelector('.hub-pin-action') && pinButton.offsetWidth > 0")
    assert js("document.querySelector('.hub-intent').textContent") == "取消固定"
    assert js("search.input.value") == "窗口"
    assert js("document.querySelector('.hub-count').textContent") == "1 / 3"
    # 鼠标不挪动，原按钮就能反向操作。
    js("pinButton.click()")
    qtbot.waitUntil(lambda: js("pinButton.title") == "固定到常驻区")
    assert not pinned and js("pinButton.isConnected && pinButton.offsetWidth > 0")
    js("pinButton.click()")
    qtbot.waitUntil(lambda: js("pinButton.title") == "取消固定")
    assert pinned == {"test-window"}
    assert hub.page.isVisible() and not hub.reg.get_open_windows()
    hub.page.hide()
    hub.page.show_card()
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-pin')?.title") == "取消固定")
    hub.point(".hub-pin")
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-card.previewing')?.dataset.dock") == "unpin")
    hub.point(".hub-pin", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not pinned)
    qtbot.waitUntil(lambda: js("!document.querySelector('.hub-pin')"))
    assert js("entries.map(e => e.id)") == original
    assert hub.page.isVisible() and not hub.reg.get_open_windows()
    hub.reg.toggle_floating_card.assert_not_called()


def test_position_preview_has_no_side_effect_and_center_click_still_activates(hub, qtbot):
    js = hub.js
    hub.api["move"] = Mock(return_value=True)
    hub.point(".hub-open .hub-title")
    _open_positions(hub, qtbot, hover=True)
    hub.point('.hub-position[title="移到右侧"]')
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-intent').textContent") == "右侧")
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
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from tools.eol_guard import write_text_keep_eol

    root = tmp_path / "plugins/test-card"
    (root / "ui").mkdir(parents=True)
    write_text_keep_eol(root / "ui/__init__.py", "# 原插件")
    info = SimpleNamespace(plugin_type="user", path=root, overridden_by="", is_system=False, manifest={})
    monkeypatch.setitem(PluginManager.get_instance()._plugins, "test-card", info)
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    hub.writer = Mock()
    hub.user_plugins = {"test-card"}

    def capability(name, **_):
        if name == "plugin.entries":
            return lambda: hub.api
        if name == "plugin.read":
            return lambda: {"get": lambda s: SimpleNamespace(is_system=s not in hub.user_plugins)}
        if name == "plugin.trial":
            return ui_core._plugin_trial(None, SimpleNamespace(plugin="plugin-hub", check_access=None))
        if name == "input.write":
            return hub.writer
        return None

    monkeypatch.setattr(page_module, "caps_for", capability)
    hub.page.window().resize(485, 710)
    hub.page.refresh()
    qtbot.waitUntil(lambda: hub.js("entries.some(t => t.editable)") is True)
    return hub


def _idea(js, text="我想做个随手记"):
    js(f"document.querySelector('#studio-brief').value = {json.dumps(text)}")
    js("document.querySelector('#studio-brief').dispatchEvent(new Event('input'))")


def test_studio_preserves_position_and_mode_across_suspension(studio, qtbot):
    page, js = studio.page, studio.js
    studio.point(".hub-create", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    assert js("document.querySelector('.studio-footer button').disabled")
    _idea(js, "帮我润色输入框的内容")
    studio.point(".studio-where", Qt.MouseButton.LeftButton)
    js("document.querySelector('.studio-choices [data-dock=completion]').click()")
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
    assert request.args[0].startswith("/ui-plugin-studio") and "润色" in request.args[0]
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
    assert js("document.querySelector('.studio-feedback button').textContent") == "标注修改"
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
    assert "/ui-plugin-studio 修改 test-card 的试制副本" in request.args[0]
    assert "保留当前入口" in request.kwargs["context_text"]
    assert "question" in request.kwargs["context_text"]


@pytest.mark.parametrize("legacy", [False, True])
def test_unfinished_choice_waits_for_page_and_recovers_on_save(studio, qtbot, legacy):
    from pathlib import Path
    import runpy
    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    assert page.rpc_create("我想养一只猫", "window")["ok"]
    track = page._track
    root = track.session.work / "pudding-cat"
    script = (
        Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator/scripts/scaffold_ui.py"
    )
    runpy.run_path(str(script))["scaffold"](root, "布丁陪你", "window", "native")
    if legacy:
        entry = root / "ui/__init__.py"
        write(entry, entry.read_text().replace(' and callable(getattr(Page, "apply_studio_choice", None))', ""))
    write(root / "ui/studio-choice.json", '{"question":"换个毛色","options":["小橘","奶牛"],"selected":"小橘"}')
    assert page.rpc_trial(track.folder.name)["ok"]
    trial = page.trial
    assert "apply_studio_choice" in trial.error and "AttributeError" not in trial.error
    assert not track.failed and track.waiting and not track.session.ready
    assert trial.install.isHidden() and trial.edit.text() == "让 AI 继续"
    trial.refresh_style()
    assert "正在制作" in trial.title.text()
    write(
        root / "ui/page.py",
        """from PyQt5.QtWidgets import QLabel

class PluginPage(QLabel):
    def apply_studio_choice(self, value):
        self.setText(value)
""",
    )
    qtbot.waitUntil(lambda: trial.widget is not None, timeout=5000)
    assert trial.widget.text() == "小橘" and trial.install.isEnabled()
    trial.options[1].click()
    assert trial.widget.text() == "奶牛"


def test_invalid_qpainter_call_reports_line_and_recovers(studio, qtbot):
    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    assert page.rpc_create("萤火虫瓶", "right")["ok"]
    track = page._track
    root = track.session.work / "firefly"
    (root / "ui").mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    manifest = {"name": root.name, "version": "0.1.0", "components": {"ui": True}, "api_version": 2, "capabilities": ["ui.slots"]}
    write(root / ".drifox-plugin/plugin.json", json.dumps(manifest))
    path = root / "ui/__init__.py"
    source = """from PyQt5.QtCore import QRectF
from PyQt5.QtGui import QPainter, QPainterPath
from PyQt5.QtWidgets import QWidget

class Jar(QWidget):
    broken = True

    def paintEvent(self, event):
        painter = QPainter(self)
        path = QPainterPath()
        area = self.rect() if self.broken else QRectF(self.rect())
        path.addRoundedRect(area, 16, 16)
        painter.drawPath(path)
        painter.end()

class Page(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.jar = Jar(self)

def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id="jar", widget_class=Page, container="right")
"""
    write(path, source)
    assert page.rpc_trial(track.folder.name)["ok"]
    trial = page.trial
    assert trial.error.startswith("ui/__init__.py · 第 12 行 · paintEvent") and "QRect" in trial.error
    assert track.failed and not track.session.revisions and not track.session.ready
    write(path, source.replace("broken = True", "broken = False"))
    qtbot.waitUntil(lambda: trial.widget is not None, timeout=5000)
    assert trial.install.isEnabled()
    trial.widget.jar.broken = True
    trial.widget.jar.update()
    qtbot.waitUntil(lambda: track.failed, timeout=5000)
    assert "paintEvent" in trial.error and not track.session.ready and trial.install.isHidden()


def test_inline_trial_failure_retry_and_edit_in_place(studio, qtbot):
    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    result = page.rpc_create("做一个便签", "left")
    assert result["ok"]
    track = page._track
    root = track.session.work / "draft-ui"
    (root / ".drifox-plugin").mkdir(parents=True)
    (root / "ui").mkdir()
    manifest = {"name": root.name, "version": "0.1.0", "components": {"ui": True}, "api_version": 2, "capabilities": ["ui.slots"]}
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
    registry["ui.slots"]("register", slot="card:floating", entry_id="quick", widget_class=QLineEdit, container="left")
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
    _idea(js)
    studio.point(".studio-footer button", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.track.waiting')"))
    assert studio.page.isVisible()
    assert "随手记" in js("document.querySelector('.track-banner').textContent")
    assert js("document.querySelector('.hub-body').offsetHeight") > 0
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
    _idea(studio.js)
    studio.js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: studio.js("!!document.querySelector('.track.waiting')"))
    root = page._track.session.work / "draft-web"

    def run(script, *args):
        subprocess.run([sys.executable, str(scripts / script), str(root), *args], check=True, timeout=30)

    run("scaffold_ui.py", "--title", "真实界面", "--ui", "web", "--position", "right")
    source = root / "ui/page.py"
    write(
        source,
        source.read_text()
        + """
    def apply_studio_choice(self, value):
        self.title = value
        if self._ready:
            self.build()
""",
    )
    write(root / "ui/studio-choice.json", '{"question":"选个标题","options":["笔记","灵感"],"selected":"笔记"}')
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
    trial.options[1].click()
    assert trial.widget is widget and widget.title == "灵感"

    def applied():
        result = []
        widget.view.page().runJavaScript(
            "[document.querySelector('strong').textContent, document.querySelector('textarea').value]", result.append
        )
        qtbot.waitUntil(lambda: bool(result))
        return result[0] == ["灵感", "我在试用"]

    # WebChannel 异步投递，要等到实际 DOM 完成这次更新。
    qtbot.waitUntil(applied, timeout=2000)
    widget.run_js("document.querySelector('button').click()")
    qtbot.waitUntil(lambda: widget._draft == "")
    assert "draft-web" not in studio.reg.get_floating_cards()
    jsfile = root / "ui/view.js"
    original = jsfile.read_text()
    css = root / "ui/view.css"
    write(css, css.read_text() + "\n#root { --live-test: ok; }\n")
    qtbot.waitUntil(lambda: trial.widget is not widget and page._track.session.ready is not None, timeout=10000)
    script_result = []
    trial.widget.view.page().runJavaScript(
        "getComputedStyle(document.getElementById('root')).getPropertyValue('--live-test').trim()", script_result.append
    )
    qtbot.waitUntil(lambda: bool(script_result))
    assert script_result == ["ok"] and trial.widget.title == "灵感"
    assert len(page._track.session.revisions) == 1
    write(jsfile, "\n\nthrow new Error('稿件载入失败');\n")
    run("preview_ui.py", "--stage")
    qtbot.waitUntil(lambda: bool(trial.error), timeout=10000)
    assert "view.js · 第 3 行" in trial.error and "稿件载入失败" in trial.error
    assert not trial.install.isVisible()
    assert len(page._track.session.revisions) == 1 and page._track.session.ready is None
    write(jsfile, original)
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


def test_sentence_with_optional_placement_and_inline_edit(studio, qtbot):
    page, js = studio.page, studio.js
    js("document.querySelector('.hub-create').click()")
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    assert not js("!!document.querySelector('.studio-routes,.studio-examples,.studio-templates')")
    assert js("document.querySelector('.studio-layout').hidden")
    js("document.body.style.fontSize = '20px'")
    for width in (440, 350, 248):
        page.setFixedWidth(width)
        qtbot.wait(80)
        assert js("""(() => {
            const a = document.querySelector('.studio-prompt label').getBoundingClientRect();
            const b = document.querySelector('.studio-target').getBoundingClientRect();
            return a.right <= b.left && a.top < b.bottom && b.top < a.bottom && b.right <= innerWidth;
        })()""")
    _idea(js, "我想养只猫")
    js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: studio.writer.called)
    request = studio.writer.call_args
    assert "我想养只猫" in request.args[0]
    context = request.kwargs["context_text"]
    assert "自动选择" in context and "question" in context and "action=progress" in context
    assert "studio-choice.json" in context and "result.json" in context
    assert page.isVisible() and not page._track.session.revisions


def test_studio_position_expansion_has_no_extra_scroll(studio, qtbot):
    page, js = studio.page, studio.js
    page.window().resize(750, 835)
    page.setFixedWidth(554)
    js("document.body.style.fontSize = '20px'")
    js("document.querySelector('.hub-create').click()")
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    studio.point(".studio-where", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: js("!document.querySelector('.studio-layout').hidden"))
    for width in (554, 350, 248):
        page.setFixedWidth(width)
        qtbot.wait(80)
        js("document.querySelector('.studio-choices [data-dock=window]').click()")
        qtbot.wait(240)
        assert js("""(() => {
            const scroll = document.querySelector('.studio-scroll');
            const form = document.querySelector('.studio-form');
            const last = document.querySelector('.studio-choices button:last-child').getBoundingClientRect();
            return scroll.scrollHeight <= Math.max(scroll.clientHeight,form.offsetHeight) + 1 &&
                last.bottom <= scroll.getBoundingClientRect().bottom + 1 && last.right <= innerWidth;
        })()""")
    js("document.querySelector('.studio-where').click()")
    qtbot.waitUntil(lambda: js("document.querySelector('.studio-scroll').scrollTop === 0"))


def test_project_cache_releases_oldest(studio):
    page = studio.page
    projects = []
    for i in range(4):
        assert page.rpc_create(f"工具 {i}")["ok"]
        projects.append(page._track)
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
    _idea(js)
    js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.track.waiting')"))
    assert js("!document.querySelector('.track-detail')")
    track = page._track
    root = track.session.work / "stage-check"
    (root / "ui").mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    manifest = {"name": root.name, "version": "0.1.0", "components": {"ui": True}, "api_version": 2, "capabilities": ["ui.slots"]}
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

    assert run("--progress", "正在加一个输入框", "--decision", "先写便签").returncode == 0
    qtbot.waitUntil(lambda: js("document.querySelector('.track-banner').textContent.includes('先写便签')"))
    assert "输入框" in track.progress and not track.session.revisions
    assert run("--stage").returncode == 0
    qtbot.waitUntil(lambda: bool(page.trial.error))
    result = run("--result")
    assert result.returncode and "无法读取便签" in result.stderr
    write(
        path,
        """from PyQt5.QtWidgets import QLineEdit

def register_ui(registry):
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="notes",
        widget_class=Editor,
        container="right",
        title="工作便签",
    )

class Editor(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.count = 0

    def apply_studio_choice(self, value):
        self.setPlaceholderText(value)

    def export_studio_state(self):
        return {"strokes": self.count}

    def restore_studio_state(self, state):
        self.count = state["strokes"]
""",
    )
    write(
        root / "ui/studio-choice.json", '{"question":"喜欢哪个提示？","options":["随手记","灵感"],"selected":"随手记"}'
    )
    assert run("--stage", "--try", "输入一个词", "--changes", "修复启动问题").returncode == 0
    assert "尚未收到" in run("--result").stdout
    qtbot.waitUntil(lambda: page.trial.widget is not None)
    assert page.trial.widget.isVisible()
    assert "输入一个词" in page.trial.notice.text() and "修复启动问题" in page.trial.notice.text()
    page.trial.widget.setText("仅保留在试用控件")
    assert "已显示" in run("--result").stdout
    assert "仅保留在试用控件" not in (track.folder / "result.json").read_text()
    card = page.trial.widget
    assert not track.progress and page.trial.choice_panel.isVisible()
    page.trial.options[1].click()
    assert page.trial.widget is card and card.placeholderText() == "灵感"
    assert card.text() == "仅保留在试用控件"
    assert "灵感" in run("--result").stdout and "仅保留" not in run("--result").stdout
    page.hide()
    assert run("--progress", "正在加搜索").returncode == 0
    qtbot.waitUntil(lambda: track.progress == "正在加搜索")
    page.show_card()
    qtbot.waitUntil(lambda: "正在加搜索" in page.trial.notice.text())
    assert page.trial.widget is card and len(track.session.revisions) == 1
    page.trial.install.click()
    assert page.trial.choice_panel.isHidden() and "灵感" in page.trial.notice.text()
    page.trial.edit.click()
    assert page.trial.choice_panel.isVisible()
    page.trial.back.click()
    assert page.rpc_create("再做一本新笔记")["ok"]
    assert page.rpc_switch_project(track.folder.name)["ok"]
    assert page.rpc_trial(track.folder.name)["ok"]
    assert page.trial.widget is card and card.text() == "仅保留在试用控件"
    page.trial.edit.click()
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    js("document.querySelector('.studio-feedback button').click()")
    js("document.querySelector('.studio-footer button').click()")
    qtbot.waitUntil(lambda: "常用操作" in studio.writer.call_args.args[0])
    assert "灵感" in studio.writer.call_args.kwargs["context_text"]
    assert str(root) in studio.writer.call_args.kwargs["context_text"]
    qtbot.waitUntil(page.trial.isVisible)
    assert page.trial.widget is card
    card.count = 42
    good = path.read_text()
    write(path, "def register_ui(registry):\n    raise ValueError('新版暂时无法启动')\n")
    assert run("--stage").returncode == 0
    qtbot.waitUntil(lambda: bool(page.trial.error))
    assert page.trial.choice_panel.isHidden() and page.trial.install.isHidden()
    write(path, good)
    assert run("--stage").returncode == 0
    qtbot.waitUntil(lambda: page.trial.widget is not None)
    assert page.trial.widget is not card and page.trial.widget.count == 42
    assert page.trial.widget.placeholderText() == "灵感"
    assert "strokes" not in (track.folder / "result.json").read_text()


def test_draft_drawer_rename_trash_undo_and_erase(studio, qtbot):
    page, js = studio.page, studio.js
    assert page.rpc_create("花园")["ok"]
def test_draft_drawer_rename_trash_undo_and_erase(studio, qtbot):
    page, js = studio.page, studio.js
    assert page.rpc_create("花园")["ok"]
    first = page._track
    assert page.rpc_create("草地")["ok"]
    second = page._track
    js("document.querySelector('.draft-toggle').click()")
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.draft-item').length") == 2)
    # 点击草稿列表时隐藏底下的插件市场，且底部不再出现回收站区块
    assert js("document.querySelector('.hub-body').offsetHeight === 0")
    assert js("!document.querySelector('.draft-trash')")

    # 通过行尾更多菜单原地展开改名框（不离开草稿页）
    js("document.querySelectorAll('.draft-more')[0].click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.menu li li, li[role=menuitem]')"))
    js("Array.from(document.querySelectorAll('li[role=menuitem]')).find(li => li.textContent.includes('改名')).click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.draft-item.editing input.draft-input')"))
    assert js("document.querySelector('.hub-body').offsetHeight === 0")
    # 不能为 Servo 留原生 placeholder，否则聚焦时显示成整段选中文本
    assert js("document.querySelector('.draft-input').hasAttribute('placeholder')") is False
    # 焦点放在输入框里按 Esc / 点击输入框都不能触发「继续草稿」离开当前页
    js("const inp=document.querySelector('.draft-input'); inp.focus(); document.activeElement === inp")
    js("const i=document.querySelector('.draft-input'); i.value='草地二号'; i.dispatchEvent(new Event('input'));")
    assert page._track is second and js("!document.querySelector('.draft-list').hidden")
    # 保存按钮在展开区最后一行最后一个按钮
    js("document.querySelector('.draft-expand.open .draft-btn-save').click()")
    qtbot.waitUntil(lambda: second.alias == "草地二号")
    qtbot.waitUntil(
        lambda: js(
            "Array.from(document.querySelectorAll('.draft-item-title')).some(n => n.textContent.includes('草地二号'))"
        )
    )
    qtbot.waitUntil(lambda: js("!document.querySelector('.draft-expand.open')"))
    # 改名后仍然停留在草稿页，不回插件首页
    assert js("!document.querySelector('.draft-list').hidden && document.querySelector('.hub-body').offsetHeight === 0")

    # 点第一行「继续制作」原地展开提示词输入框，补想法填到底部输入框（这里无 input_area 应报失败提示并不跳页）
    js("document.querySelector('.draft-cta').click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('textarea.draft-input')"))
    assert js("document.querySelector('textarea.draft-input').hasAttribute('placeholder')") is False
    assert js("studio.panel.hidden === true")
    js("const t=document.querySelector('textarea.draft-input'); t.value='加个浇水按钮'; t.dispatchEvent(new Event('input'));")
    js("document.querySelector('.draft-btn-fill').click()")
    qtbot.waitUntil(lambda: js("document.querySelector('.draft-inline-msg.err') !== null"))
    assert js("document.querySelector('.draft-list').hidden === false")
    js("document.querySelector('textarea.draft-input').dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
    qtbot.waitUntil(lambda: js("!document.querySelector('.draft-expand.open')"))

    # 移到回收站（顶部第二行 = 草地二号），顶部「撤销」出现，回收站不会出现在底部
    js("Array.from(document.querySelectorAll('.draft-item'))[0].querySelector('.draft-more').click()")
    qtbot.waitUntil(lambda: js("document.querySelectorAll('li[role=menuitem]').length >= 2"))
    js("Array.from(document.querySelectorAll('li[role=menuitem]')).find(li => li.textContent.includes('回收站')).click()")
    qtbot.waitUntil(lambda: js("document.querySelector('.draft-list').textContent.includes('撤销')") and page._track is first)
    assert not second.folder.exists()
    assert js("!document.querySelector('.draft-trash-row')")

    # 通过顶部「回收站」独立 tab 查看和恢复，恢复后自动回到同一个回收站页
    js("document.querySelectorAll('.draft-toggle')[1].click()")
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.draft-trash-row').length === 1"))
    assert js("document.querySelector('.draft-page-head strong').textContent.includes('回收站')")
    js("document.querySelector('.draft-trash-row .draft-inline-btn').click()")
    qtbot.waitUntil(lambda: second.folder.exists() and js("document.querySelectorAll('.draft-trash-row').length === 0"))
    assert page._projects[second.folder.name].alias == "草地二号"
    assert page.rpc_manage_draft(second.folder.name, "delete")["ok"]
    assert page.rpc_manage_draft(second.folder.name, "erase")["ok"]
    assert page.rpc_drafts()["deleted"] == [] and first.folder.exists()


def test_draft_inline_prompt_fill_writes_input_area_without_sending_or_leaving(studio, qtbot):
    from PyQt5.QtWidgets import QPlainTextEdit, QVBoxLayout, QWidget

    from plugins.qt_frontend.utils.input_context import create_context

    class FakeHost(QWidget):
        pass

    page, js = studio.page, studio.js
    host = page.window()
    area = QPlainTextEdit(host)
    host.input_area = area
    host._attachments = []

    class Sig:
        @staticmethod
        def emit(paths):
            area.setProperty("context_paths", list(paths))

    area.files_dropped = Sig
    assert page.rpc_create("灯泡")["ok"]
    track = page._track

    studio.writer.reset_mock()
    res = page.rpc_fill_draft(track.folder.name, "灯泡", "改成暖黄色可以调亮度")
    assert res["ok"], res
    assert "暖黄色" in area.toPlainText()
    studio.writer.assert_not_called()  # 不通过旧 studio writer 自动提交给聊天
    assert not res.get("sent")

    js("document.querySelector('.draft-toggle').click()")
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.draft-item').length") == 1)
    js("document.querySelector('.draft-item').style.opacity = '1'; document.querySelector('.draft-cta').click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('textarea.draft-input')"))
    js("const t=document.querySelector('textarea.draft-input'); t.value='换个蓝色图标，再宽一点'; t.dispatchEvent(new Event('input'));")
    js("document.querySelector('.draft-btn-fill').click()")
    qtbot.waitUntil(lambda: "蓝色图标" in area.toPlainText())
    # 成功后留在草稿页/编辑框自动收起，不回插件首页
    qtbot.waitUntil(lambda: js("!document.querySelector('.draft-expand.open')"))
    assert js("document.querySelector('.draft-list').hidden === false && studio.panel.hidden === true")


def test_installed_plugin_annotate_copy_and_continue_after_install(studio, qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.ui_trial import UITrial
    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    root = tmp_path / "plugins/test-card"
    (root / ".drifox-plugin").mkdir()
    write(root / "config.json", '{"private":"retained"}')
    write(root / ".drifox-plugin/plugin.json", json.dumps({
        "name": root.name, "version": "0.1.0", "components": {"ui": True}, "api_version": 2, "capabilities": ["ui.slots"],
    }))
    original = """from PyQt5.QtWidgets import QPushButton, QVBoxLayout, QWidget

class Editor(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.button = QPushButton("喂食")
        self.button.setObjectName("feedCat")
        QVBoxLayout(self).addWidget(self.button)

def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id="other", widget_class=QWidget, container="right")
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="same",
        widget_class=Editor,
        container="left",
        title="小猫",
    )
"""
    write(root / "ui/__init__.py", original)
    sender = Mock()
    monkeypatch.setattr(ui_core, "_send_studio", sender)
    assert not page.rpc_annotate("test-card", "same", "window")["ok"]
    assert not page.rpc_annotate("test-window", "same", "window")["ok"]
    assert not page._projects
    studio.point(".hub-open .hub-title")
    qtbot.waitUntil(lambda: studio.js("document.querySelector('.hub-annotate').offsetWidth") > 0)
    studio.point(".hub-annotate", Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: page.trial.isVisible())
    trial = page.trial
    track = page._track
    assert not trial.error, trial.error
    assert track.entry == "same" and track.session.ready.entry == "same"
    work = track.session.work / "test-card"
    assert not (work / "config.json").exists()
    assert trial.install.text() == "更新" and not trial.install.isEnabled()
    studio.writer.assert_not_called()
    sender.assert_not_called()
    bar = trial.feedback
    qtbot.waitUntil(lambda: bar.overlay is not None and bar.overlay.isVisible())
    qtbot.mouseClick(bar.overlay, Qt.MouseButton.LeftButton, pos=trial.widget.button.geometry().center())
    bar.overlay.editor.input.setText("改成蓝色")
    bar.overlay.editor.save.click()
    assert "feedCat" in bar.annotation and "改成蓝色" in bar.annotation
    trial.leave()
    assert page.rpc_annotate("test-card")["ok"]
    assert page.trial is trial and bar.overlay and len(page._projects) == 1
    assert "改成蓝色" in bar.annotation
    bar.send.click()
    _, session, _, _, context, feedback, _ = sender.call_args.args
    assert session is track.session and "feedCat" in context and "改成蓝色" in feedback
    assert str(work) in context and str(root) not in context and "保留这个 entry" in context
    write(work / "ui/__init__.py", original.replace("喂食", "喂小鱼"))
    qtbot.waitUntil(lambda: bool(trial.widget and trial.widget.button.text() == "喂小鱼"))
    assert (root / "ui/__init__.py").read_text() == original
    assert UITrial.restore_all()[0].record["entry"] == "same"
    assert trial.install.isEnabled()

    # 模拟正式版已更新，旧记录再改要以新安装内容为准，不能写回已安装记录。
    write(root / "ui/__init__.py", original.replace("喂食", "喂小鱼"))
    # The fixture has already simulated the on-disk update above. Use the
    # currently supported review/confirm callback rather than a retired method.
    def prepare_review(reviewed):
        assert reviewed is session

        def confirm(approved):
            assert approved is reviewed
            approved.installed = True

        return confirm

    monkeypatch.setattr(page, "prepare_install", prepare_review)
    trial.install.click()
    assert trial.reviewing and not session.installed
    trial.install.click()
    assert trial.edit.isVisible() and trial.edit.text() == "标注修改"
    trial.edit.click()
    assert page.trial is not trial and page.trial.feedback.overlay is not None
    assert page.trial.widget.button.text() == "喂小鱼"
    assert page._track.session.work != session.work and session.installed
    assert (root / "config.json").read_text() == '{"private":"retained"}'


def test_annotation_intercepts_click_and_preserves_a_failed_note(studio, qtbot, monkeypatch):
    from tools.eol_guard import write_text_keep_eol as write

    page = studio.page
    assert page.rpc_create("按钮")["ok"]
    track = page._track
    write(
        track.session.work / "first.py",
        """# {"name":"pin-test","title":"按钮","position":"right"}
from PyQt5.QtWidgets import QWidget,QVBoxLayout,QPushButton
class PluginPage(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.clicks=0
        self.add=QPushButton("种树")
        self.add.clicked.connect(self.plant)
        QVBoxLayout(self).addWidget(self.add)
    def plant(self):
        self.clicks+=1
# play
""",
    )
    page._check_previews()
    page.rpc_trial(track.folder.name)
    bar = page.trial.feedback
    card = page.trial.widget
    qtbot.waitUntil(bar.isVisible)
    bar.pin.click()
    qtbot.mouseClick(bar.overlay, Qt.MouseButton.LeftButton, pos=card.add.geometry().center())
    assert card.clicks == 0 and "种树" in bar.annotation and "距左" in bar.annotation
    submit = Mock(side_effect=[{"ok": False, "error": "稍后再试"}, {"ok": True}])
    monkeypatch.setattr(page, "rpc_create", submit)
    bar.input.setText("颜色改蓝")
    qtbot.keyClick(bar.input, Qt.Key.Key_Return)
    assert bar.input.text() == "颜色改蓝" and bar.annotation
    bar.send.click()
    assert submit.call_args.kwargs["direct"] and "种树" in submit.call_args.kwargs["annotation"]
    assert not bar.input.text() and not bar.overlay
    bar.pin.click()
    qtbot.keyClick(bar.overlay, Qt.Key.Key_Escape)
    assert bar.overlay is None and not bar.annotation
    card.add.click()
    assert card.clicks == 1


def test_direct_submit_keeps_chat_separate_and_handles_interruption(studio, qtbot, monkeypatch):
    sender = Mock()
    monkeypatch.setattr(ui_core, "_send_studio", sender)
    js, page = studio.js, studio.page
    js("document.querySelector('.hub-create').click()")
    _idea(js, "星星点灯")
    js(
        "document.querySelector('#studio-brief').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true,bubbles:true}))"
    )
    sender.assert_not_called()
    js("document.querySelector('#studio-brief').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    qtbot.waitUntil(lambda: sender.called)
    studio.writer.assert_not_called()
    _, session, prompt, _, context, feedback, interrupted = sender.call_args.args
    assert "星星点灯" in prompt and "first.py" in context and not feedback
    assert session is page._track.session
    qtbot.waitUntil(lambda: js("studio.panel.hidden && !document.querySelector('.track').hidden"))
    interrupted("模型请求失败")
    assert not page._track.progress and not page._track.waiting
    qtbot.waitUntil(lambda: js("document.querySelector('.track-banner').textContent.includes('模型请求失败')"))
    js("document.querySelector('.track-banner').click()")
    qtbot.waitUntil(lambda: js("!studio.panel.hidden"))
    assert js("document.querySelector('#studio-brief').value") == "星星点灯"


def test_back_from_draft_retains_list_and_skips_intermediate_page(studio, qtbot):
    from tools.eol_guard import write_text_keep_eol as write

    page, js = studio.page, studio.js
    assert page.rpc_create("计数器")["ok"]
    write(
        page._track.session.work / "first.py",
        """# {"name":"same-place","title":"计数器","position":"right"}
from PyQt5.QtWidgets import QLineEdit
class PluginPage(QLineEdit):
    pass
# play
""",
    )
    qtbot.waitUntil(page.trial.isVisible)
    widget = page.trial.widget
    widget.setText("保留我的进度")
    page.trial.back.click()
    qtbot.waitUntil(lambda: js("document.querySelector('.hub-body').offsetHeight > 0"))
    for _ in range(2):
        js("document.querySelector('.draft-toggle').click()")
        qtbot.waitUntil(
            lambda: js("!document.querySelector('.draft-list').hidden && !!document.querySelector('.draft-title')")
        )
        assert js("document.querySelector('.hub-body').offsetHeight === 0")
        js("document.querySelector('.draft-title').click()")
        qtbot.waitUntil(page.trial.isVisible)
        assert page.trial.widget is widget
        page.trial.back.click()
        qtbot.waitUntil(lambda: js("document.querySelector('.draft-title') && document.querySelector('.draft-title').offsetHeight>0"))
        assert js("!document.querySelector('.track-detail') && document.querySelector('.hub-body').offsetHeight === 0")
        js("document.querySelector('.draft-toggle').click()")
        qtbot.waitUntil(
            lambda: js(
                "document.querySelector('.hub-create').offsetHeight>0 && document.querySelector('.track-banner').offsetHeight>0"
            )
        )
        js("document.querySelector('.track-banner').click()")
        qtbot.waitUntil(page.trial.isVisible)
        assert page.trial.widget is widget and widget.text() == "保留我的进度"
        page.trial.back.click()
        qtbot.waitUntil(
            lambda: js(
                "document.querySelector('.draft-list').hidden && document.querySelector('.hub-create').offsetHeight>0"
            )
        )
