"""历史分区快速反向、同时开合、关闭动效与虚拟布局。"""

import json
from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_tab_switch_expands_visible_rows(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "DriFox", "title": f"会话{i}"} for i in range(40)]
    archived = [{"path": f"/tmp/a{i}.jsonl.zst", "title": f"归档{i}", "project": "DriFox"} for i in range(40)]
    apis = {"session.history": {"list": lambda *a: records, "archived": lambda: archived}}
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 420)
    page.show()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.archive-link')") is True)
    assert js("!list.isVirtual()") is True

    data = page.rpc_switch_tab("archived")
    assert js(f"""(() => {{
        apply({json.dumps(data, ensure_ascii=False)});
        const motion = folds.get('tab');
        if (!motion || motion.from !== 0 || !host.querySelectorAll('[data-folding]').length) return false;
        // 只裁切可见窗口内的行，动画时长不被整表总行数摊薄。
        if (motion.keys.size >= list.items.length) return false;
        motion.value = 0.5;
        paintFoldRows();
        const rows = movingRows.filter(r => r.tab === motion).map(r => r.node);
        if (!rows.length) return false;
        const rect = n => n.getBoundingClientRect();
        return rows.every((n, i) => {{
            const units = Math.max(0, Math.min(1, rows.length * 0.5 - i));
            return Math.abs(rect(n).height - rowHeightPx * units) < 1;
        }});
    }})()""") is True
    qtbot.waitUntil(lambda: js("folds.size") == 0)
    assert js("host.querySelectorAll('[data-folding]').length") == 0

    # 关闭动效设置时直接切换，不挂折叠状态。
    back = page.rpc_switch_tab("history")
    back["motion"] = False
    assert js(f"apply({json.dumps(back, ensure_ascii=False)}); !folds.size") is True

    # 超过虚拟阈值：行按 index 固定定位，改用列表视口整体向下揭示。
    records.extend(
        {"session_id": f"x{i}", "project": "DriFox", "title": f"扩展{i}"} for i in range(120)
    )
    archived.extend({"path": f"/tmp/b{i}.jsonl.zst", "title": f"归档扩展{i}", "project": "DriFox"} for i in range(120))
    virtual = page.rpc_switch_tab("archived")
    assert js(f"""(() => {{
        apply({json.dumps(virtual, ensure_ascii=False)});
        const viewport = host.querySelector('.viewport');
        if (!list.isVirtual() || !viewport || folds.size) return false;
        return viewport.style.overflow === 'hidden' && viewport.style.height === '0px';
    }})()""") is True
    qtbot.waitUntil(lambda: js("host.querySelector('.viewport').style.height") == "")
    qtbot.waitUntil(lambda: js("!host.classList.contains('run-state-animating')") is True)
    assert js("host.querySelector('.viewport').style.overflow") == ""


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
        // 正反向都只裁切末行，标题和右侧操作区不能跟着可见高度缩放或上移。
        const recent = folds.get('section:recent');
        const rows = movingRows.filter(r => r.section === recent).map(r => r.node);
        const rect = node => node.getBoundingClientRect();
        const offset = node => rect(node.querySelector('.caption-text')).top - rect(node).top;
        const normal = offset(rows[0]);
        for (const count of [5.5, 2.25, 5.5]) {
            recent.value = count / rows.length;
            paintFoldRows();
            for (const [i, node] of rows.entries()) {
                const expected = rowHeightPx * Math.max(0, Math.min(1, count - i));
                if (Math.abs(rect(node).height - expected) > 1) return false;
                if (expected && (Math.abs(offset(node) - normal) > 1 ||
                    Math.abs(rect(node.querySelector('.chat-side')).height - rowHeightPx) > 1)) return false;
            }
        }
        const before = recent.value;
        recentButton.click();
        draw();
        return folds.get('section:recent').from === before;
    })()""") is True
    qtbot.waitUntil(lambda: js("folds.size") == 0)
    assert js("list.items.some(r => r.sectionId === 'recent')") is True
    assert js("list.items.some(r => r.sectionId === 'custom:x')") is False
    assert js("host.querySelectorAll('[data-folding]').length") == 0
    qtbot.waitUntil(lambda: saved.get("collapsed") == ["custom:x"])
    # 项目先裁切子行，分区再按项目当前可见高度裁切，按钮保持焦点。
    assert js("""(() => {
        const project = host.querySelector('.project-name');
        project.focus();
        project.click();
        if (project !== host.querySelector('.project-name') || project.getAttribute('aria-expanded') !== 'false')
            return false;
        header('projects').click();
        const nested = movingRows.find(r => r.project && r.section);
        if (!nested) return false;
        const children = movingRows.filter(r => r.project === nested.project);
        nested.project.value = 0.5;
        paintFoldRows();
        const heights = () => children.map(r => r.node.getBoundingClientRect().height / rowHeightPx);
        // 4 条会话 + 展开更多；收起一半后只显示 2.5 行。
        const projectOnly = heights();
        nested.section.value = 0.5;
        paintFoldRows();
        // 分区含 1 行项目标题，(1 + 2.5) / 2 后首个会话仅露出 0.75 行。
        const both = heights();
        header('projects').click();
        project.click();
        const matches = (actual, expected) => actual.length === expected.length &&
            actual.every((v, i) => Math.abs(v - expected[i]) < 0.01);
        return matches(projectOnly, [1, 1, 0.5, 0, 0]) && matches(both, [0.75, 0, 0, 0, 0]);
    })()""") is True
    qtbot.waitUntil(lambda: js("folds.size") == 0)
    assert js("!prefs.folded.length && !prefs.collapsed.includes('projects')") is True
    # 两个入口的「展开更多」只裁新增行；刷新列表时也应延续当前帧。
    for zone in ("recent", "project"):
        js(f"window.moreZone = '{zone}'")
        assert js("""(() => {
            const recent = moreZone === 'recent';
            const more = [...host.querySelectorAll('.more')].find(n => (n._item.zone === 'recent') === recent);
            const old = new Set(list.items.map(rowKey));
            more.querySelector('button').click();
            const added = [...host.querySelectorAll('.history')].filter(n => !old.has(rowKey(n._item)));
            if (!added.length || folds.size !== 1) return false;
            const motion = [...folds.values()][0];
            motion.value = (added.length - 0.5) / added.length;
            paintFoldRows();
            draw();
            const normal = host.querySelector('.history:not([data-folding])');
            const rect = n => n.getBoundingClientRect();
            const offset = n => rect(n.querySelector('.caption-text')).top - rect(n).top;
            return added.every((node, i) => node.isConnected &&
                Math.abs(rect(node).height - rowHeightPx * (i === added.length - 1 ? 0.5 : 1)) < 1 &&
                Math.abs(offset(node) - offset(normal)) < 1);
        })()""") is True
        qtbot.waitUntil(lambda: js("folds.size") == 0)
        assert js("host.querySelectorAll('[data-folding]').length") == 0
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
