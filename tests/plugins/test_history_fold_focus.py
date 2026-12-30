"""历史分区切换列表布局时的键盘连续性。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


def _tree(qtbot, monkeypatch, motion, *, size=160, projects=16):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": f"项目{i % projects}", "title": f"会话{i}"} for i in range(size)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web, "_motion_enabled", lambda: motion)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_save_preferences", lambda self: True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.project')"), timeout=10000)
    return js


@pytest.mark.parametrize("motion", [False, True])
def test_history_focus_after_full_project_collapse(qtbot, monkeypatch, motion):
    """整个项目区折叠时会从虚拟列表切到普通列表，再次展开时也应保留焦点。"""
    js = _tree(qtbot, monkeypatch, motion)
    assert js("""(() => {
        const projects = () => host.querySelector('[data-key="label:projects"] .section-toggle');
        projects().focus();
        projects().click();
        if (list.isVirtual() || list.items.length !== 13 || document.activeElement !== projects()) return false;
        projects().click();
        window.expandedRows = list.items;
        return list.isVirtual() && document.activeElement === projects();
    })()""")
    qtbot.waitUntil(lambda: js("!folds.size"))
    assert js("list.items === expandedRows")
    assert js("!host.querySelector('[data-folding]') && host.querySelectorAll('.list-item').length < 40")


def test_fold_frame_changes_only_the_clip_boundary(qtbot, monkeypatch):
    js = _tree(qtbot, monkeypatch, True)
    assert js("""(() => {
        prefs.folded = state.projects.slice(0, 6);
        draw();
        if (list.isVirtual()) return false;
        host.querySelector('[data-key="label:projects"] .section-toggle').click();
        const section = folds.get('section:projects');
        if (!section || movingRows.length < 20) return false;
        const clipAt = height => {
            section.value = height / movingRows.length;
            paintFoldRows();
        };
        clipAt(3.5);
        const style = CSSStyleDeclaration.prototype;
        const set = style.setProperty;
        let writes = 0;
        style.setProperty = function(...args) {
            if (args[0] === '--fold-height') writes++;
            return set.apply(this, args);
        };
        try {
            clipAt(3.25);
            clipAt(3.25);
            const height = movingRows[3].node.getBoundingClientRect().height;
            return writes === 1 && Math.abs(height - rowHeightPx * .25) < 1;
        } finally {
            style.setProperty = set;
        }
    })()""")
    qtbot.waitUntil(lambda: js("!folds.size"))
    assert js("!host.querySelector('.project') && !host.querySelector('[data-folding]')")


def test_fold_accepts_keyboard_activation_after_drag(qtbot, monkeypatch):
    js = _tree(qtbot, monkeypatch, False)
    assert js("""(() => {
        const button = host.querySelector('.section-toggle');
        button.focus();
        suppressClick = true;
        button.click();
        if (button.getAttribute('aria-expanded') !== 'false' || !suppressClick) return false;
        const trailing = new MouseEvent('click', {bubbles:true, cancelable:true, detail:1});
        button.dispatchEvent(trailing);
        return trailing.defaultPrevented && !suppressClick && button.getAttribute('aria-expanded') === 'false';
    })()""")
