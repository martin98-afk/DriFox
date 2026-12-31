"""历史列表点击的即时反馈和按需生成的搜索摘要。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QKeyEvent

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


@pytest.mark.parametrize(
    ("key", "modifier"),
    [(Qt.Key_Control, Qt.ControlModifier), (Qt.Key_Meta, Qt.MetaModifier), (Qt.Key_Shift, Qt.ShiftModifier)],
)
def test_history_click_after_missing_modifier_release(qtbot, qapp, monkeypatch, key, modifier):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "DriFox", "title": f"会话 {i}"} for i in range(5)]
    requests = []
    apis = {
        "session.history": {"list": lambda *a: records},
        "session.manage": {"request_select": lambda sid, **kw: requests.append(sid) or True},
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web, "_motion_enabled", lambda: False)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "s0"}))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(320, 480)
    page.show()
    view = page._servo_view
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history.current')"), timeout=10000)
    positions = js("""Array.from(host.querySelectorAll('.history .pick'), b => {
        const r = b.getBoundingClientRect();
        return [r.left + 40, r.top + r.height / 2];
    })""")

    def click(index, modifiers=Qt.NoModifier):
        qtbot.mouseClick(view, Qt.LeftButton, modifiers, pos=QPoint(*map(round, positions[index])))

    # 按住修饰键时切走焦点，松键事件发给了别的控件。回到侧栏直接单击。
    view.setFocus()
    qapp.sendEvent(view, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
    view.clearFocus()
    view.setFocus()
    click(1)
    qtbot.waitUntil(lambda: bool(requests) or js("marked.size > 0"))
    assert js("marked.size") == 0
    assert requests == ["s1"]

    # 在其他控件按住修饰键，再回到侧栏点选。只有鼠标事件携带实际状态。
    marked = "Array.from(host.querySelectorAll('.history.marked'), n => n._item.id)"
    click(3, modifier)
    expected = ["s1", "s2", "s3"] if key == Qt.Key_Shift else ["s3"]
    qtbot.waitUntil(lambda: js(marked) == expected)
    click(4, modifier)
    qtbot.waitUntil(lambda: js(marked) == [*expected, "s4"])
    assert requests == ["s1"]

    # 无需先按 Esc，直接单击已选中的行也应只加载一次。
    click(3)
    qtbot.waitUntil(lambda: len(requests) == 2)
    assert requests == ["s1", "s3"]
    assert js(marked) == []

    # 同一宿主的另一个页面也能留下修饰键状态，不能只在当前视图记账。
    other = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(other)
    other.show()
    qtbot.waitUntil(lambda: other._ready, timeout=10000)
    source = other._servo_view
    assert source._process is view._process
    source.setFocus()
    qapp.sendEvent(source, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
    source.clearFocus()
    view.setFocus()
    click(2)
    qtbot.waitUntil(lambda: len(requests) == 3 or js("marked.size > 0"))
    assert js(marked) == []
    assert requests == ["s1", "s3", "s2"]
