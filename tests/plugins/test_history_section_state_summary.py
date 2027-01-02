"""Top-level history summaries count offscreen sessions and update in place."""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader


def test_folded_sections_count_running_sessions_and_keep_actions(qtbot, monkeypatch):
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": "pinned", "project": "P", "title": "pinned", "pinned": True},
        {"session_id": "team", "project": "P", "title": "team", "team_run_id": "t",
         "members": [{"session_id": "m1"}, {"session_id": "m2"}]},
        {"session_id": "custom", "project": "Q", "title": "custom"},
        *({"session_id": f"q{i}", "project": "Q", "title": f"q{i}"} for i in range(12)),
        {"session_id": "old", "project": "Q", "title": "old"},
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {
        "pinned": ["P"], "folded": ["P", "Q"],
        "collapsed": ["pins", "recent", "projects", "custom:1"],
        "sections": [{"id": "custom:1", "name": "个人", "items": ["custom"]}],
    }))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(260, 440)
    page.show()
    js = _reader(page, qtbot)
    counts = "Object.fromEntries(list.items.filter(r=>r.section).map(r=>[r.id,[r.runCount,r.waitCount,r.errCount]]))"
    qtbot.waitUntil(lambda: page._ready and len(js(counts)) == 4, timeout=10000)
    assert js("list.items.every(r => r.section && r.folded)")
    assert js("host.querySelectorAll('.section-state-counts').length") == 0

    page.emit("state", {"rows": {"pinned": "thinking", "t:P": "thinking", "old": "thinking", "custom": "error"},
                        "members": {"m1": "thinking", "m2": "question"}})
    expected = {"pins": [2, 1, 0], "recent": [3, 1, 0], "projects": [1, 0, 0], "custom:1": [0, 0, 1]}
    qtbot.waitUntil(lambda: js(counts) == expected, timeout=3000)
    assert js("(draw(), " + counts + ")") == expected

    # The overlay draws real-sized rings for the three sections with running sessions.
    qtbot.waitUntil(lambda: sum(kind == "running" and rect.width() == 11 and right is not None
                               for kind, rect, right in page._run_state_overlay._placements) == 3)
    assert js("""(() => {
        const toggle = host.querySelector('[aria-label=最近]');
        const row = toggle.parentElement;
        const badge = row.querySelector('.section-state-counts');
        const action = row.querySelector('[aria-label=最近会话选项]');
        toggle.focus(); // Reveal the normally hidden actions before moving focus.
        action.focus();
        applyStatePatch({rows:{old:''}});
        const count = badge.querySelector('.running');
        return [action === document.activeElement, toggle.getAttribute('aria-expanded'),
            count.lastChild.textContent, count.getBoundingClientRect().right <= action.getBoundingClientRect().left];
    })()""") == [True, "false", "2", True]
    assert js("host.querySelector('[aria-label=项目]').parentElement.querySelector('.section-state-counts') === null")

    page.emit("state", {"rows": {"pinned": "", "t:P": "", "custom": ""}, "members": {"m1": "", "m2": ""}})
    qtbot.waitUntil(lambda: js("host.querySelectorAll('.section-state-counts').length") == 0)
    qtbot.waitUntil(lambda: not page._run_state_overlay._placements)
