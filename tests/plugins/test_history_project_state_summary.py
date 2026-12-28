# -*- coding: utf-8 -*-
"""项目行状态摘要：聚合接线、Servo 增量更新与悬停样式。"""

from pathlib import Path

UI_DIR = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"


def _read(name: str) -> str:
    return (UI_DIR / name).read_text(encoding="utf-8")


def test_project_state_counts_wired_from_rows_to_project_item():
    js = _read("view.js")
    assert "function projectStateCounts()" in js
    assert "const countsByProject = projectStateCounts();" in js
    assert "pushProjectRows(rows, project, groups.get(project), countsByProject.get(project));" in js
    assert "runCount: counts ? counts.running : 0" in js


def test_empty_project_uses_icon_without_extra_row(qtbot, monkeypatch):
    from importlib import import_module

    import pytest
    from plugins.qt_frontend.widgets.servo_view import servo_host_path
    from tests.plugins.test_history_web_switcher import _reader

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": "a", "project": "Beta", "title": "置顶会话", "pinned": True}]
    caps = {
        "project.read": {"list": lambda: ["Alpha", "Beta"]},
        "session.history": {"list": lambda *a: list(records)},
    }
    monkeypatch.setattr(web, "_api", caps.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(260, 440)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("document.querySelectorAll('.project').length === 2"), timeout=10000)
    assert js("list.items.filter(r => r.kind === 'empty').length") == 0
    actions = "host.querySelector('[aria-label=筛选与整理项目]').parentElement"
    assert js(f"getComputedStyle({actions}).display") == "none"
    page.run_js(f"{actions}.closest('.label').classList.add('pointer-hover')")
    assert js(f"getComputedStyle({actions}).display") == "flex"
    page.run_js(f"{actions}.closest('.label').classList.remove('pointer-hover')")
    assert js(f"getComputedStyle({actions}).display") == "none"
    icons = "Array.from(host.querySelectorAll('.folder-glyph'), g => getComputedStyle(g).opacity < 1)"
    assert js("getComputedStyle(host.querySelector('[data-project=Alpha] .folder-glyph')).borderTopStyle") == "solid"
    assert js(icons) == [True, False]
    assert js("!!host.querySelector('[data-project=Alpha] button[aria-label=新建会话]')")
    page.run_js("prefs.folded = ['Alpha']; draw()")
    qtbot.waitUntil(lambda: js("!!host.querySelector('[data-project=Alpha] .folder-glyph.folded')"))
    assert js(icons) == [True, False]
    records.append({"session_id": "b", "project": "Alpha", "title": "首条会话"})
    page.emit("data", page._data())
    qtbot.waitUntil(lambda: js(icons) == [False, False])


def test_team_state_delta_counts_once_and_falls_back_to_leader(qtbot, monkeypatch):
    from importlib import import_module

    import pytest
    from plugins.qt_frontend.widgets.servo_view import servo_host_path
    from tests.plugins.test_history_web_switcher import _reader

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": "a", "project": "P", "title": "会话"},
        {
            "session_id": "b",
            "project": "P",
            "title": "团队",
            "team_run_id": "t",
            "members": [{"session_id": "m1"}, {"session_id": "m2"}],
        },
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: list(records)}}.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 640)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!document.querySelector('.project')"), timeout=10000)
    counts = "list.items.filter(r=>r.kind==='project').map(r=>[r.runCount,r.waitCount,r.errCount])[0]"
    page.emit("state", {"rows": {"a": "thinking", "t:P": "question"}, "members": {"m1": "question", "m2": "error"}})
    qtbot.waitUntil(lambda: js(counts) == [1, 1, 1])

    def project_rings():
        return [rect for kind, rect, right in page._run_state_overlay._placements
                if kind == "running" and rect.width() == 11 and right is not None]

    dot = "document.querySelector('.state-count.running .state-dot')"
    qtbot.waitUntil(lambda: len(project_rings()) == 1, timeout=2000)
    assert js(f"getComputedStyle({dot}).borderTopColor") == "rgba(0, 0, 0, 0)"
    page.run_js("""
        const row = host.querySelector('.project');
        row.classList.add('pointer-hover');
        row.dispatchEvent(new Event('pointerover', {bubbles:true}));
    """)
    qtbot.waitUntil(lambda: not project_rings())
    page.run_js("""
        host.querySelector('.project').classList.remove('pointer-hover');
        host.dispatchEvent(new Event('pointerleave'));
    """)
    qtbot.waitUntil(lambda: len(project_rings()) == 1)
    page.emit("state", {"members": {"m1": "", "m2": ""}})
    qtbot.waitUntil(lambda: js(counts) == [1, 1, 0])
    page.emit("state", {"rows": {"t:P": "", "a": ""}})
    qtbot.waitUntil(lambda: js(counts) == [0, 0, 0])
    qtbot.waitUntil(lambda: not project_rings())


def test_project_state_badge_rendered_and_hidden_on_hover():
    js = _read("view.js")
    css = _read("view.css")
    assert "const summary = projectCountBadge(item);" in js
    assert "node.append(summary);" in js
    # 摘要保留独立尺寸和样式，仅运行中小环交给覆盖层。
    assert "el('span', 'state-dot')" in js
    assert ".tree-body .project-state-counts" in css
    assert ".project:hover > .project-state-counts" in css
    assert ".project:focus-within > .project-state-counts" in css
    assert ".tree-body .state-count.waiting .state-dot { background: #f59e0b; }" in css
    assert ".tree-body .state-count.error .state-dot { background: var(--danger); }" in css
