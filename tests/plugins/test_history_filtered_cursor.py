"""侧栏未读筛选的键盘导航，当前行离开时不跳回首屏。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_unread_search_uses_neighbor_when_current_disappears(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "项目", "title": f"会话 {i}"} for i in range(32)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 460)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    page.open_search()
    qtbot.waitUntil(lambda: js("!!host.querySelector('.key-active')"))
    assert js("""(() => {
        applyStatePatch({unreadRows:Object.fromEntries(list.items.map(row => [row.id, true]))});
        setStatusFilter('unread');
        for (let i=0; i<30; ++i) search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
        const top = host.scrollTop;
        applyStatePatch({unreadRows:{s30:false}});
        return [list.items[activePosition].id, top > 0 && host.scrollTop === top];
    })()""") == ["s31", True]
    qtbot.waitUntil(lambda: js("host.querySelector('.key-active')?._item.id") == "s31")
    assert js("""(() => {
        applyStatePatch({unreadRows:{s31:false}});
        const last = list.items[activePosition].id;
        search.input.value = '会话';
        search.input.dispatchEvent(new Event('input'));
        return [last, activePosition, host.scrollTop, list.items[activePosition].id];
    })()""") == ["s29", 0, 0, "s0"]
