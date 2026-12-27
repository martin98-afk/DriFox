"""消息分组与工作台页签快速换位的实际控件开销。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer


@pytest.mark.perf
def test_many_group_updates(qtbot):
    viewer = CodeWebViewer()
    qtbot.addWidget(viewer)
    viewer.resize(640, 500)
    viewer.show()
    qtbot.waitUntil(lambda: viewer._is_js_ready)
    js = viewer._run_js_sync
    assert js("""
        (() => {
            const root = document.getElementById('content-placeholder');
            const groups = [];
            for (let i = 0; i < 100; ++i) {
                for (const kind of ['tool', 'text']) {
                    const el = document.createElement('div');
                    el.dataset.blockWrapper = '1';
                    el.dataset.blockKind = kind;
                    el.textContent = kind + i;
                    root.appendChild(el);
                }
                groups.push([2*i, 2*i+1, false, '已读取文件 ' + i]);
            }
            window.runGroups = () => _applyMessageGroups(groups, true, 'compact');
            return true;
        })()
    """)
    results = []
    for i in range(24):
        sample = js("""
            (() => {
                const start = performance.now();
                runGroups();
                document.body.offsetHeight;
                const time = performance.now() - start;
                const root = document.getElementById('content-placeholder');
                return [time, root.querySelectorAll('.dfx-group-body[data-group-hidden]').length,
                        _blockNodes(root).length, root.lastElementChild.textContent];
            })()
        """)
        assert sample[1:] == [100, 200, "text99"]
        results.append(sample[0])
    print(f"100 组首次 {results[0]:.3f} ms，重复更新中位 {median(results[1:]):.3f} ms")


@pytest.mark.perf
def test_workbench_drag_reversals(qapp, qtbot, monkeypatch):
    from PyQt5.QtCore import QCoreApplication, QEvent, QPropertyAnimation
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.design_tokens import Animations
    from tests.widgets.test_workbench_tab_drag import _make_panel

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    for i in range(57):
        panel.open_card_tab(f"t{i}", f"Tab {i}", QWidget())
    host.resize(900, 500)
    panel.setGeometry(0, 0, 850, 400)
    host.show()
    qapp.processEvents()
    panel._sync_tab_scroll()
    qapp.processEvents()
    button = panel._tab_buttons[0]
    state = {"btn": button, "tab_id": "a", "start": button.mapToGlobal(button.rect().center())}
    panel._tab_drag = state
    panel._begin_tab_drag(state)
    targets = [59, 0, 40, 5]
    samples = []
    for target in targets * 21:
        start = perf_counter()
        panel._set_tab_drag_target(state, target)
        samples.append((perf_counter() - start) * 1000)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    initial = len(panel.findChildren(QPropertyAnimation))
    for target in targets * 20:
        panel._set_tab_drag_target(state, target)
    count = len(panel.findChildren(QPropertyAnimation)) - initial
    print(f"页签换位中位 {median(samples[4:]):.3f} ms，连续换位新增属性动画 {count}")
    assert state["target"] == 5
    panel._finish_tab_drag()
