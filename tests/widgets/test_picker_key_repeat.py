"""真实选模页的连续方向键、跨分组翻页和输入法组合。"""

import pytest
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_picker_window import page  # noqa: F401

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")


def test_repeat_keys_reuse_list_geometry(page):  # noqa: F811
    _, js = page
    assert js("""(() => {
        input.value='model-'; input.oninput();
        window.moveKey = key => input.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles:true}));
        moveKey('ArrowDown');
        return active===visible[1];
    })()""")
    # 只统计导航期间的读取，断言实际行位置时恢复真实的测量方式。
    result = js("""(() => {
        const rect = Element.prototype.getBoundingClientRect;
        let reads = 0;
        Element.prototype.getBoundingClientRect = function() { reads++; return rect.call(this) };
        try {
            for (let i=0; i<4; i++) moveKey('ArrowDown');
            for (let i=0; i<4; i++) moveKey('ArrowUp');
        } finally { Element.prototype.getBoundingClientRect = rect; }
        return [reads, active.model.id, input.getAttribute('aria-activedescendant'),
                list.querySelectorAll('.pointed').length];
    })()""")
    assert result == [0, 1, "row-1", 1]
    # 手动滚开后，下一次键盘定位应使用实时滚动位置。字号和筛选变化要重新测量。
    assert js("""(() => {
        const covered = () => {
            const row = active.node.getBoundingClientRect(), box = list.getBoundingClientRect();
            return row.top >= box.top + active.group.head.offsetHeight - 1 && row.bottom <= box.bottom + 1;
        };
        list.scrollTop=list.scrollHeight; list.onscroll();
        moveKey('ArrowDown');
        if (active!==visible[2] || !covered()) return false;
        point(visible[198]);
        moveKey('PageDown');
        if (active.group!==groups[1] || !covered()) return false;
        document.body.style.fontSize='18px'; layout();
        moveKey('PageUp');
        if (!covered()) return false;
        input.value='model-19'; input.oninput();
        moveKey('ArrowUp');
        return active===visible[29] && covered();
    })()""")


def test_composition_does_not_replace_results_until_committed(page, qtbot):  # noqa: F811
    card, js = page
    assert js("""(() => {
        input.value='model-1'; input.oninput();
        point(visible[35]);
        const before = active.node, y = list.scrollTop;
        input.dispatchEvent(new Event('compositionstart', {bubbles:true}));
        input.value='中';
        input.dispatchEvent(new Event('input',{bubbles:true}));
        const line = getComputedStyle(input.parentNode, '::after');
        if (!input.parentNode.classList.contains('composing') || line.transitionDuration !== '0s') return false;
        input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown', bubbles:true}));
        if (active?.node!==before || !before.isConnected || visible.length!==300 || list.scrollTop!==y) return false;
        input.value='model-1';
        input.dispatchEvent(new Event('compositionend', {bubbles:true}));
        input.dispatchEvent(new Event('input', {bubbles:true}));
        return active?.node===before && list.scrollTop===y && !input.parentNode.classList.contains('composing');
    })()""")
    assert js("""(() => {
        input.dispatchEvent(new Event('compositionstart', {bubbles:true}));
        input.value='model-199';
        input.dispatchEvent(new Event('compositionend', {bubbles:true}));
        return visible.length===3 && active===visible[0] && active.node.isConnected
             && !input.parentNode.classList.contains('composing');
    })()""")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as signal:
        js("input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert signal.args == ["A", "model-199"]


def test_picker_preedit_via_servo(page, qtbot):  # noqa: F811
    """从实际 Qt 输入事件经过 Servo，再读回选模页的焦点和筛选结果。"""
    card, js = page
    assert js("document.activeElement===input && selected.node.isConnected")
    js("window.beforeComposition = selected.node; window.beforeOffset = list.scrollTop")
    for term in ("mo", "model-19"):
        QApplication.sendEvent(card._view, QInputMethodEvent(term, []))
        qtbot.waitUntil(lambda: js(f"input.value === '{term}'"))
        assert js("visible.length === 600 && beforeComposition.isConnected && list.scrollTop===beforeOffset")
    commit = QInputMethodEvent()
    commit.setCommitString("model-19")
    QApplication.sendEvent(card._view, commit)
    qtbot.waitUntil(lambda: js("visible.length === 30 && active === visible[0]"))
    assert js("!composing && active.node.isConnected && input.value==='model-19' && list.scrollTop===0")
