"""通过实际 Servo 页面找回已选模型，不改变配置和搜索框键盘焦点。"""

import pytest
from PyQt5.QtCore import QPoint, Qt

from tests.widgets.test_picker_window import page, pytestmark  # noqa: F401


def test_locate_from_empty_results_and_collapsed_group(page, qtbot):  # noqa: F811
    card, js = page
    signals = []
    card.modelSelected.connect(lambda *args: signals.append(args))
    assert js("!!byId('locate') && !byId('locate').hidden")
    js("input.value='not-in-catalog';input.oninput()")
    assert js("visible.length === 0 && !selected.node")
    x, y = js("""(() => {
        const r = byId('locate').getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2];
    })()""")
    qtbot.mouseClick(card._view, Qt.MouseButton.LeftButton, pos=QPoint(round(x), round(y)))
    qtbot.waitUntil(lambda: js("active === selected && selected.node?.isConnected && input.value === ''") is True)
    assert js("""(() => {
        const r = selected.node.getBoundingClientRect(), box = list.getBoundingClientRect();
        return visible.length === 600 && r.top >= box.top + selected.group.head.offsetHeight - 1
            && r.bottom <= box.bottom + 1 && document.activeElement === input
            && getComputedStyle(byId('locate')).transitionDuration === '0s'
            && input.getAttribute('aria-activedescendant') === 'row-366';
    })()""")
    js("fold(groups[0]);fold(groups[1]);byId('locate').click()")
    assert js("groups[0].body.hidden && !groups[1].body.hidden && selected.node.isConnected")
    assert not signals
    with qtbot.waitSignal(card.modelSelected) as signal:
        js("input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert signal.args == ["B", "model-166"]


def test_locate_follows_reselection_and_width(page, qtbot):  # noqa: F811
    card, js = page
    rows = [(p, [f"model-{i:03}" for i in range(200)], p == "B") for p in "ABC"]
    card.set_providers_data(rows, "C", "model-199")
    qtbot.waitUntil(lambda: js("selected?.model.id===599"))
    assert js("!!byId('locate') && byId('locate').getAttribute('aria-label').includes('model-199')")
    js("byId('locate').click()")
    assert js("active === visible[599] && active.node.isConnected")
    card.resize(375, 450)
    qtbot.waitUntil(lambda: js("document.body.clientWidth===375 && document.body.classList.contains('compact')"))
    assert js("byId('locate').offsetWidth === 0 && byId('count').offsetWidth > 0")
    card.resize(562, 450)
    card.set_providers_data(rows, "", "")
    qtbot.waitUntil(lambda: js("!selected && byId('locate').hidden"))


def test_three_row_wheel_keeps_visible_dom(page):  # noqa: F811
    _, js = page
    assert js("""(() => {
        point(visible[329]);
        const before = Array.from(list.querySelectorAll('.model'));
        list.scrollTop += Math.floor(2.9 * active.node.offsetHeight);
        list.onscroll();
        return before.every(node => node.isConnected) && list.querySelectorAll('.model').length === before.length;
    })()""")
