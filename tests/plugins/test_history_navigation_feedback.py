"""历史列表点击的即时反馈和按需生成的搜索摘要。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.mark.parametrize("motion", [False, True])
def test_history_press_keeps_current_and_geometry(qtbot, monkeypatch, motion):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": f"s{i}", "project": "DriFox", "title": f"会话 {i}", "preview": f"摘要 {i}  进展"}
        for i in range(160)
    ]
    requests = []
    apis = {
        "session.history": {"list": lambda *a: list(records)},
        "session.manage": {"request_select": lambda sid, **kw: requests.append(sid) or True},
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web, "_motion_enabled", lambda: motion)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "s0"}))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(380, 540)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history.current')"), timeout=10000)
    assert js("""(() => {
        const [current, first, second] = host.querySelectorAll('.pick');
        const rect = () => second.querySelector('.caption').getBoundingClientRect();
        const before = rect();
        first.click();
        second.click();
        return [host.classList.contains('motion'), current.getAttribute('aria-current'),
            host.querySelectorAll('.opening').length, pressRow._item.id,
            before.x === rect().x && before.width === rect().width];
    })()""") == [motion, "true", 1, "s2", True]
    qtbot.waitUntil(lambda: requests == ["s1", "s2"])
    qtbot.waitUntil(lambda: js("!host.querySelector('.opening')"))
    assert js("host.querySelector('.current')._item.id") == "s0"
    page.open_search()
    qtbot.waitUntil(lambda: js("!!host.querySelector('.result-detail')"))
    assert js("host.querySelector('.result-detail').textContent") == "DriFox · 摘要 0 进展"
    page.run_js("""
        search.input.value = '进展';
        search.input.dispatchEvent(new Event('input'));
        host.scrollTop = 100 * rowHeight();
    """)
    qtbot.waitUntil(
        lambda: js("""Array.from(host.querySelectorAll('.result-detail'))
        .some(n => n.textContent === '… 101 进展 · DriFox')""")
    )
    # 缩小到一百条以内，再清空和恢复。检查实际挂载行数和键盘目标。
    assert js("""(() => {
        const input = term => {
            search.input.value = term;
            search.input.dispatchEvent(new Event('input'));
        };
        input('会话 1');
        const small = [list.items.length, list.isVirtual(), host.querySelectorAll('.pick').length < 61];
        search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
        const active = host.querySelector('.key-active');
        const selected = [active._item.id === list.items[1].id, !!activeKey];
        input('无匹配记录');
        const empty = [activeKey, resultCount.textContent, shortcuts.hidden];
        input('');
        return [small, selected, empty, list.items.length, resultIndex(list.items)];
    })()""") == [[71, True, True], [True, True], ["", "0 条", True], 160, 0]
    assert js("""(() => {
        const node = host.querySelector('.result-detail');
        const full = '😀保留关键词和完整原文，缩窄后不能截断半个字';
        node.dataset.full = full;
        node.dataset.query = '保留';
        node.style.width = '90px';
        fitAll(host);
        const narrow = [node.textContent.endsWith('…'), node.querySelector('mark')?.textContent,
            node.scrollWidth <= node.clientWidth + 1, node.dataset.full === full];
        node.style.width = '800px';
        fitAll(host);
        node.dataset.query = '标题';
        fitAll(host);
        const plain = node.firstChild;
        node.dataset.query = '标题二';
        fitAll(host);
        return [narrow, node.textContent === full, plain === node.firstChild, !node.querySelector('mark')];
    })()""") == [[True, "保留", True, True], True, True, True]


def test_history_reuses_search_rows_and_updates_click_target(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    rows = [
        {"session_id": f"s{i}", "project": "DriFox", "title": f"{group} {i}", "preview": f"摘要 {i}"}
        for i, group in enumerate(["甲"] * 60 + ["乙"] * 60)
    ]
    requests = []
    apis = {
        "session.history": {"list": lambda *a: rows},
        "session.manage": {"request_select": lambda sid, **kw: requests.append(sid) or True},
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "s1"}))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(320, 550)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    page.open_search()
    qtbot.waitUntil(lambda: js("!!host.querySelector('.result-detail')"))
    assert js("""(() => {
        const input = term => {
            search.input.value = term;
            search.input.dispatchEvent(new Event('input'));
        };
        input('甲');
        const buttons = new Set(host.querySelectorAll('.pick'));
        input('乙');
        fitAll(host);
        search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
        const nextButtons = Array.from(host.querySelectorAll('.pick'));
        return nextButtons.filter(row => buttons.has(row)).length >= buttons.size - 1;
    })()""")
    # 标题高亮在下一绘制帧随宽度计算更新。
    qtbot.waitUntil(lambda: js("!!host.querySelector('.key-active mark')"))
    assert js("""(() => {
        const active = host.querySelector('.key-active');
        const snapshot = [
            host.querySelectorAll('.key-active').length, !host.querySelector('.current'),
            active.querySelector('.pick').getAttribute('aria-label'),
            active.querySelector('mark').textContent, active.querySelector('.result-detail').textContent,
            resultCount.textContent, !resultProgress.hidden
        ];
        active.querySelector('.pick').click();
        return snapshot;
    })()""") == [1, True, "乙 61", "乙", "DriFox · 摘要 61", "2 / 60", True]
    qtbot.waitUntil(lambda: requests == ["s61"])
