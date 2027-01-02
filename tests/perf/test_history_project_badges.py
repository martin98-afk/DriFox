"""历史项目折叠时的运行状态推送，在 Servo 页面上计入同步布局。"""

from importlib import import_module
from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_folded_project_state_changes(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    projects = [f"项目{i}" for i in range(20)]
    rows = [{"session_id": str(i), "project": p, "title": f"会话{i}"} for i, p in enumerate(projects)]
    prefs = {"folded": projects, "collapsed": ["recent"]}
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: rows}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: prefs))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 800)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("host.querySelectorAll('.project').length === 20"), timeout=10000)
    for count in (1, 20):
        samples, changes, created = [], [], []
        for _ in range(9):
            elapsed, replaced, size, elements = js(f"""(() => {{
                const buttons = Array.from(host.querySelectorAll('.project-name'));
                const patch = state => ({{rows:Object.fromEntries(Array.from({{length:{count}}}, (_, i) => [i,state]))}});
                const patches = [patch('thinking'), patch('question')];
                const create = document.createElement;
                let made = 0;
                document.createElement = function(...args) {{
                    ++made;
                    return create.apply(this, args);
                }};
                const start = performance.now();
                for (let i=0; i<10; ++i) {{
                    applyStatePatch(patches[i % 2]);
                    host.scrollHeight;
                }}
                const elapsed = performance.now() - start;
                document.createElement = create;
                return [elapsed, buttons.filter(b => !b.isConnected).length,
                    host.querySelectorAll('.project .state-count.waiting').length, made];
            }})()""")
            assert size == count
            samples.append(elapsed)
            changes.append(replaced)
            created.append(elements)
        print(
            f"{count} 个项目，10 次推送中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms，"
            f"重建按钮 {max(changes)}，createElement 中位 {median(created)} 次"
        )
