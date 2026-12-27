"""历史分区快速反向、同时开合、关闭动效与虚拟布局。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_section_fold_reverses_in_place_and_keeps_other_sections(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": str(i), "project": "DriFox", "title": f"会话{i}"} for i in range(12)]
    saved = {"sections": [{"id": "custom:x", "name": "发布", "items": ["0"], "sort": "manual"}]}
    apis = {"session.history": {"list": lambda *args: records}}
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: saved))
    monkeypatch.setattr(web.HistoryPage, "_save_preferences", lambda self: saved.update(self._preferences) or True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 650)
    page.show()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.project')") is True)
    assert js("""(() => {
        state.motion = true;
        window.header = id => [...host.querySelectorAll('.label')].find(n => n._item.id === id)
            .querySelector('.section-toggle');
        window.recentButton = header('recent');
        recentButton.focus();
        recentButton.click();
        header('custom:x').click();
        if (recentButton !== header('recent') || recentButton.getAttribute('aria-expanded') !== 'false' ||
            folds.size !== 2 || !host.querySelector('[data-folding]')) return false;
        const before = folds.get('section:recent').value;
        recentButton.click();
        draw();
        return folds.get('section:recent').from === before;
    })()""") is True
    qtbot.waitUntil(lambda: js("folds.size") == 0)
    assert js("list.items.some(r => r.sectionId === 'recent')") is True
    assert js("list.items.some(r => r.sectionId === 'custom:x')") is False
    assert js("host.querySelectorAll('[data-folding]').length") == 0
    qtbot.waitUntil(lambda: saved.get("collapsed") == ["custom:x"])
    # 项目与其所在的分区同时开合时，行高由两层进度共同决定，按钮保持焦点。
    assert js("""(() => {
        const project = host.querySelector('.project-name');
        project.focus();
        project.click();
        if (project !== host.querySelector('.project-name') || project.getAttribute('aria-expanded') !== 'false')
            return false;
        header('projects').click();
        const nested = movingRows.find(r => r.project && r.section);
        if (!nested) return false;
        nested.project.value = nested.section.value = 0.5;
        paintFoldRows();
        const actual = nested.node.getBoundingClientRect().height;
        header('projects').click();
        project.click();
        return Math.abs(actual - rowHeightPx / 4) <= 1;
    })()""") is True
    qtbot.waitUntil(lambda: js("folds.size") == 0)
    assert js("!prefs.folded.length && !prefs.collapsed.includes('projects')") is True
    js("state.motion = false; header('custom:x').click()")
    assert js("!folds.size && list.items.some(r => r.sectionId === 'custom:x')") is True
    js("""
        state.rows = Array.from({length:150}, (_, i) => ({id:'big'+i, title:'big', project:'DriFox'}));
        prefs.layout = 'merged';
        state.motion = true;
        draw();
    """)
    assert js("list.isVirtual()") is True
    js("header('recent').click()")
    assert js("!folds.size && !list.items.some(r => r.sectionId === 'recent')") is True
    assert js("host.querySelectorAll('.list-item').length") < 60
