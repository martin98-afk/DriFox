"""在真实 Servo 会话树中核对隐藏项目、状态筛选与搜索焦点。"""

from importlib import import_module
from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_hidden_project_search(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": f"项目{i % 1000}", "title": f"会话 {i} 讨论"} for i in range(10000)]
    hidden = [f"项目{i}" for i in range(500)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(
        web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged", "hidden": hidden})
    )
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    page.open_search()
    qtbot.waitUntil(lambda: js("!!host.querySelector('.key-active')"))
    samples = []
    for _ in range(9):
        elapsed, height, size, first = js("""(() => {
            const input = term => {
                search.input.value = term;
                search.input.dispatchEvent(new Event('input'));
            };
            input('99');
            fitAll(host);
            const start = performance.now();
            input('会话');
            fitAll(host);
            const height = host.scrollHeight;
            return [performance.now() - start, height, list.items.length, list.items[0].id];
        })()""")
        assert height > 680 and size == 5000 and first == "s500"
        samples.append(elapsed)
    print(f"万行历史隐藏 500 个项目，搜索含排版中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms")
    # 明确指定项目时仍可搜到被隐藏的会话，再切回全部项目后恢复隐藏。
    assert js("""(() => {
        state.filter = '项目2';
        draw();
        const filtered = list.items.map(row => row.project);
        state.filter = state.filterAll;
        draw();
        return [filtered.length, filtered.every(p => p === '项目2'), list.items.length];
    })()""") == [10, True, 5000]
