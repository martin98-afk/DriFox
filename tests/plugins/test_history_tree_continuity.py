"""历史侧栏折叠跨虚拟化阈值、搜索还原及标题排序的真实 Servo 回归。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def tree(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": f"s{i}", "project": f"项目{i % 16}", "title": f"会话 {i * 1777 % 500} 规划"} for i in range(500)
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"sort": "title"}))
    monkeypatch.setattr(web.HistoryPage, "_save_preferences", lambda self: True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    return js


def test_recent_fold_keeps_focus_and_virtual_viewport(tree):
    assert tree("""(() => {
        const button = host.querySelector('.section-toggle');
        const view = host.querySelector('.viewport');
        button.focus();
        const snap = () => [list.items.length, view.isConnected, document.activeElement === button,
            button.getAttribute('aria-expanded'), host.querySelectorAll('.pick').length < 40];
        const initial = snap();
        button.click();
        const closed = snap();
        host.querySelector('.section-toggle').click();
        return [initial, closed, snap()];
    })()""") == [[109, True, True, "true", True], [98, True, True, "false", True], [109, True, True, "true", True]]


def test_project_jump_mounts_rows_synchronously_and_reuses_adjacent_range(tree):
    """跨屏后在当前调用内命中项目，邻行仍在预留范围时不换行。"""
    assert tree("""(() => {
        const rect = host.getBoundingClientRect();
        const hit = y => document.elementFromPoint(rect.left + 64, rect.top + y)?.closest('.list-item')?._item;
        const project = list.items.filter(item => item.kind === 'project')[10];
        const index = list.items.indexOf(project);
        window.__drifoxEvents([['reveal-project', project.id]]);
        const target = hit(host.clientHeight / 2) === project;
        const mounted = () => Array.from(host.querySelectorAll('.list-item'), node => node._item);
        const first = mounted();
        list.scrollToIndex(index + 1);
        const second = mounted();
        const next = hit(host.clientHeight / 2) === list.items[index + 1];
        const reused = first.length === second.length && first.every((item, i) => item === second[i]);
        revealSection('recent');
        return [target, next, reused, hit(6) === list.items[0]];
    })()""") == [True, True, True, True]


def test_search_restore_renders_the_previous_viewport_in_place(tree, qtbot):
    tree("prefs.layout = 'merged'; draw(); host.scrollTop = rowHeight() * 250")
    qtbot.waitUntil(lambda: tree("host.scrollTop === rowHeight() * 250"))
    assert tree("""(() => {
        const top = host.scrollTop;
        const expected = list.items[250].id;
        openSearch();
        search.input.value = '无匹配';
        search.input.dispatchEvent(new Event('input'));
        closeSearch();
        const rect = host.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.left + 64, rect.top + 6)?.closest('.list-item');
        return [host.scrollTop === top, hit?._item.id === expected];
    })()""") == [True, True]


def test_title_sort_uses_current_rows_and_respects_manual_order(tree):
    assert (
        tree("""(() => {
        const key = 'project:项目0';
        const first = () => containerKeys.get(key)[0];
        const before = first();
        const last = containerKeys.get(key).at(-1);
        draw();
        const stable = first();
        applyDelta({base:state.rev, rev:state.rev+1, windowId:state.windowId, edits:{[last]:{title:'!改名'}}});
        const renamed = first();
        prefs.orders[key] = containerKeys.get(key).slice().reverse();
        draw();
        const manual = first();
        delete prefs.orders[key];
        draw();
        const restored = first();
        archiving.add(last);
        draw();
        const removed = first();
        archiving.clear();
        draw();
        return [before === stable, last === renamed, manual !== renamed, restored === last,
            removed === before, first() === last];
    })()""")
        == [True] * 6
    )


def test_search_does_not_change_fold_mode_of_a_small_tree(tree):
    assert tree("""(() => {
        prefs.hidden = state.projects.slice(8);
        draw();
        prefs.hidden = state.projects.slice(14);
        draw();
        const before = [list.items.length, list.isVirtual()];
        openSearch();
        const searching = list.isVirtual();
        closeSearch();
        return [before, searching, list.items.length, list.isVirtual()];
    })()""") == [[97, False], True, 97, False]


def test_folder_and_section_respect_theme_and_reduced_motion(tree):
    assert tree("""(() => {
        const button = host.querySelector('.project-name');
        const folder = button.querySelector('.folder-glyph');
        const caret = host.querySelector('.section-caret');
        const duration = node => getComputedStyle(node).transitionDuration;
        const x = button.querySelector('.caption').getBoundingClientRect().x;
        button.focus();
        const accent = getComputedStyle(folder).borderTopColor === getComputedStyle(button).outlineColor;
        const stable = x === button.querySelector('.caption').getBoundingClientRect().x;
        host.style.setProperty('--dur-hover', '123ms');
        host.classList.add('motion');
        const normal = duration(folder) === duration(caret) && duration(caret) === '0.123s';
        host.classList.remove('motion');
        return [accent, stable, normal, parseFloat(duration(folder)), parseFloat(duration(caret))];
    })()""") == [True, True, True, 0, 0]
