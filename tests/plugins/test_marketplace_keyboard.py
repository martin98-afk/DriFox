"""离屏 Servo 真实按键，使用本地市场清单与操作记录器。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def market(qtbot, monkeypatch):
    ui = import_module("plugins.plugin-marketplace.ui.page")
    page = ui.MarketplacePage()
    qtbot.addWidget(page)
    page.resize(980, 600)
    ctl = page._ctl
    calls = []
    monkeypatch.setattr(ctl, "_kickoff_icons", lambda *_: None)
    monkeypatch.setattr(ctl, "_build_local_extra_plugins", lambda: [])
    monkeypatch.setattr(ctl, "_sources_payload", lambda: [])
    monkeypatch.setattr(ctl, "_records_payload", lambda: [])
    for method in ("detail", "install", "update", "open_plugin_dir"):
        monkeypatch.setattr(ctl, method, lambda name, op=method: calls.append((op, name)) or {"ok": True})
    ctl._all_plugins = [
        {"name": "local-" + name, "version": "1.0", "description": "本地样例"} for name in ("one", "two")
    ]
    ctl._rebuild_explore()
    page.show()

    def js(expression):
        results = []
        page.view.page().runJavaScript(expression, results.append)
        qtbot.waitUntil(lambda: bool(results))
        return results[0]

    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.mk-card').length") == 2)
    return page, js, calls


def test_search_returns_to_results_and_opens_only_unique_detail(market, qtbot):
    page, js, calls = market
    view = page.view.focusProxy()
    page._ctl.set_view({"tab": "proxy"})
    qtbot.waitUntil(lambda: js("document.querySelector('.mk-card').offsetWidth") == 0)
    js("document.querySelector('.search input').focus()")
    qtbot.keyClicks(view, "two")
    qtbot.keyClick(view, Qt.Key_Return)
    qtbot.waitUntil(lambda: page._ctl._query == "two")
    assert page._ctl._tab == "browse"
    qtbot.waitUntil(lambda: bool(calls))
    assert calls == [("detail", "local-two")]
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: js("!document.querySelector('.mk-drawer.open')"))
    assert js("document.querySelector('.search input').value") == "two"
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: not page._ctl._query)
    qtbot.keyClicks(view, "local")
    qtbot.keyClick(view, Qt.Key_Return)
    qtbot.waitUntil(lambda: js("document.activeElement.dataset.name") == "local-one")
    assert calls == [("detail", "local-two")]


def test_enter_on_install_does_not_open_detail(market, qtbot):
    page, js, calls = market
    js("document.querySelector('.mk-card .mk-act').focus()")
    qtbot.keyClick(page.view.focusProxy(), Qt.Key_Return)
    qtbot.waitUntil(lambda: bool(calls))
    assert calls == [("install", "local-one")]


def test_market_source_search_needs_no_submit_and_skips_ime_enter(market, qtbot):
    page, js, calls = market
    page._ctl.set_view({"tab": "markets"})
    qtbot.waitUntil(lambda: js("document.querySelector('.mk-card').offsetWidth") == 0)
    js("document.querySelector('.search input').focus()")
    qtbot.keyClicks(page.view.focusProxy(), "two")
    qtbot.waitUntil(lambda: page._ctl._query == "two")
    assert page._ctl._tab == "browse"
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.mk-card').length") == 1)
    js("""document.activeElement.dispatchEvent(
        new KeyboardEvent('keydown', {key:'Enter', bubbles:true, isComposing:true})
    )""")
    assert js("document.activeElement.type") == "search"
    assert not calls
    assert js("!document.querySelector('.mk-drawer.open')")
