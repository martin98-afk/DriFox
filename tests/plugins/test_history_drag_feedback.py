"""真实 Servo 上的历史列表拖动换向、边缘滚动与取消反馈。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def history(qtbot, monkeypatch, motion):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "DriFox", "title": f"会话 {i}" * 10} for i in range(250)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web, "_motion_enabled", lambda: motion)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    monkeypatch.setattr(web.HistoryPage, "_save_preferences", lambda self: True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(220, 440)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    return page, js


@pytest.mark.parametrize("motion", [False, True])
def test_history_drag_frame_uses_last_position(qtbot, history, motion):
    page, js = history
    page.run_js("""
        (() => {
            const rows = host.querySelectorAll('.history');
            for (const node of [rows[0], rows[1]]) {
                node.querySelector('.pick').dispatchEvent(new MouseEvent('click', {bubbles:true, metaKey:true}));
            }
            const box = host.getBoundingClientRect();
            const target = rows[4].getBoundingClientRect().top;
            const fire = (type,y) => rows[0].dispatchEvent(new PointerEvent(type, {
                bubbles:true, pointerId:41, button:0, buttons:1, clientX:box.left+64, clientY:y
            }));
            const move = y => fire('pointermove', y);
            fire('pointerdown', rows[0].getBoundingClientRect().top + 8);
            // 同帧内经过底边，最后停在普通行。已离开边缘，不能再滚动一个步长。
            move(box.bottom-4);
            move(target+5);
            requestAnimationFrame(() => {
                const line = drag.indicator.getBoundingClientRect();
                const ghost = drag.ghost.getBoundingClientRect();
                const count = drag.ghost.querySelector('.drag-count')?.getBoundingClientRect();
                const source = getComputedStyle(rows[0]);
                const label = drag.ghost.querySelector('.caption');
                const first = [
                    host.scrollTop, line.width > 0 && Math.abs(line.top + 1 - target) < 1,
                    count?.width > 0 && count.right <= ghost.right && ghost.right <= box.right,
                    label.textContent.endsWith('…') && label.scrollWidth <= label.clientWidth + 1,
                    source.transitionProperty === 'opacity'
                ];
                move(box.bottom-4);
                requestAnimationFrame(() => {
                    const down = host.scrollTop;
                    // 在待处理的自动滚动帧前反向。
                    move(box.top+4);
                    requestAnimationFrame(() => {
                        const up = host.scrollTop;
                        move(box.bottom-4);
                        document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}));
                        requestAnimationFrame(() => {
                            window.dragResult = [first, down > 0, up < down, host.scrollTop === up,
                                !drag && !document.querySelector('.drag-source,.drag-ghost,.drop-inside,.drag-indicator')];
                        });
                    });
                });
            });
        })()
    """)
    qtbot.waitUntil(lambda: js("!!window.dragResult"), timeout=5000)
    assert js("dragResult") == [[0, True, True, True, motion], True, True, True, True]


@pytest.mark.parametrize("motion", [True])
def test_history_drag_cancel_when_context_changes(qtbot, history):
    page, js = history
    assert js("""(() => {
        const row = host.querySelector('.history');
        const box = row.getBoundingClientRect();
        window.point = (type, x, y = box.top+12) => row.dispatchEvent(new PointerEvent(type, {
            bubbles:true, pointerId:41, button:0, buttons:1, clientX:x, clientY:y
        }));
        window.startMove = () => {
            point('pointerdown', box.left+45);
            point('pointermove', box.left+68);
        };
        point('pointerdown', box.left+45);
        point('pointerup', box.left+45);
        if (drag || suppressClick || placing) return false;
        startMove();
        point('pointerup', box.right+100);
        if (drag || placing) return false;
        startMove();
        return !!drag;
    })()""")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.drag-ghost')"))
    # 页面隐藏后即使手柄未释放，也不能在再次显示时落入旧目标。
    page.hide()
    qtbot.wait(50)
    page.show()
    clear = "!drag && !placing && !document.querySelector('.drag-source,.drag-ghost,.drop-inside,.drag-indicator')"
    qtbot.waitUntil(lambda: js(clear))
    # 收起分组可能重建或删除节点，不能遗留旧的指针捕获与自动滚动。
    assert js("""(() => {
        startMove();
        if (!drag) return false;
        toggleSectionFold('recent');
        return !drag && prefs.collapsed.includes('recent');
    })()""")
    qtbot.waitUntil(lambda: js("!folds.size && " + clear))
