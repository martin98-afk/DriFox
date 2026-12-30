"""在真实的侧栏 Servo 文档里测量排序与折叠后强制排版的同步耗时。"""

from importlib import import_module
from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_title_order_interactions(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": f"s{i}", "project": f"项目{i % 16}", "title": f"会话 {i * 1777 % 5000} 开发进度与检查"}
        for i in range(5000)
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    for layout in ("group", "merged"):
        for sort in ("recent", "title"):
            samples = []
            for index in range(9):
                elapsed, total, mounted = js(f"""(() => {{
                    const begin = performance.now();
                    prefs.sort = '{sort}';
                    prefs.layout = '{layout}';
                    prefs.collapsed = {["recent"] if index % 2 else []};
                    draw();
                    const height = host.scrollHeight;
                    return [performance.now() - begin, list.items.length, host.querySelectorAll('.pick').length];
                }})()""")
                assert total > 80 and 0 < mounted < 100
                samples.append(elapsed)
            print(
                f"5000 行 {layout} {sort} 含排版 首次 {samples[0]:.2f} ms，中位 {median(samples):.2f} ms，"
                f"最大 {max(samples):.2f} ms"
            )
