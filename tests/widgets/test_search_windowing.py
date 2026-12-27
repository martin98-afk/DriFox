"""通过实际 Servo 页面检查键盘目标、快速退格、字号和省略边界。"""

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_picker_window import page  # noqa: F401
from tests.widgets.test_settings_label_fit import js as labels  # noqa: F401
from tests.widgets.test_workbench_start_navigation import start_page  # noqa: F401

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


def test_search_large_catalog_wrap_scroll_and_replace(start_page, qtbot, monkeypatch):  # noqa: F811
    widget, _, js = start_page
    entries = [dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}") for i in range(600)]
    widget.set_entries(entries)
    qtbot.waitUntil(lambda: not widget._push_pending)
    assert js("document.getElementById('hitCount').textContent") == "600"
    js("""window.results = document.getElementById('popResults');
        window.targetRow = () => document.getElementById(box.getAttribute('aria-activedescendant'));
        window.originalRow = targetRow();
        box.value='工';box.dispatchEvent(new Event('input'));
        box.value='工具';box.dispatchEvent(new Event('input'))""")
    assert js("originalRow===targetRow()")
    js("key('ArrowUp');key('ArrowUp')")
    assert js("targetRow().title==='工具 599' && targetRow().getAttribute('aria-posinset')==='600'")
    assert js("results.querySelectorAll('button').length < 32 && results.scrollTop>0")
    js("results.scrollTop=0")
    qtbot.waitUntil(lambda: js("!!document.getElementById('hit-0')"))
    assert js("targetRow().title==='工具 599' && panel.querySelectorAll('.sel').length===1")
    js("key('ArrowDown');key('ArrowDown');for(let i=0;i<38;i++)key('ArrowDown')")
    assert js("targetRow().title==='工具 38' && results.querySelectorAll('button').length<32")
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    widget.refresh_theme()
    qtbot.waitUntil(lambda: not widget._push_pending)
    assert js("targetRow().title==='工具 38' && getComputedStyle(targetRow()).animationName==='none'")
    step = js("targetRow().getBoundingClientRect().height")
    js("""window.findText=q=>{box.value=q;box.dispatchEvent(new Event('input'))};
        findText('工具 59');findText('工具');findText('工具 599')""")
    assert js("!results.querySelector('.result-track') && targetRow().title==='工具 599'")
    assert abs(js("targetRow().getBoundingClientRect().height") - step) < 1
    js("findText('工具');key('ArrowUp');key('ArrowUp')")
    widget.set_entries([entries[-1], *entries[:200]])
    qtbot.waitUntil(lambda: not widget._push_pending)
    assert js("targetRow().id==='hit-0' && targetRow().title==='工具 599'")
    with qtbot.waitSignal(widget.pluginRequested) as chosen:
        js("key('Enter')")
    assert chosen.args == ["workbench", "599"]
    assert js("!panel.childElementCount && !box.hasAttribute('aria-activedescendant')")


def test_medium_picker_reaches_end_and_keeps_columns(page, qtbot):  # noqa: F811
    card, js = page
    card.set_providers_data([("示例", [f"示例 {i}" for i in range(80)], True)], "示例", "示例 40")
    qtbot.waitUntil(lambda: js("visible.length===80"))
    assert js("""(() => {
        point(visible[40]);
        document.documentElement.style.setProperty('--accent','#cf467a');
        const row=list.querySelector('.model[aria-selected=true]');
        return getComputedStyle(row.querySelector('.tick path')).stroke===getComputedStyle(row).color;
    })()""")
    js("point(visible[79])")
    assert js("""(() => {
        const cell=active.node.querySelector('.price'), head=document.querySelector('header .price');
        return list.querySelectorAll('.model').length<44 &&
            Math.abs(cell.getBoundingClientRect().right-head.getBoundingClientRect().right)<2 &&
            active.node.getBoundingClientRect().bottom<=list.getBoundingClientRect().bottom+1;
    })()""")
    with qtbot.waitSignal(card.modelSelected) as chosen:
        js("active.node.click()")
    assert chosen.args == ["示例", "示例 79"]


def test_resize_uses_measured_interval_and_restores_full_name(labels):  # noqa: F811
    assert labels("""
        const root = document.createElement('div');
        document.body.appendChild(root);
        const names = Array.from({length:16}, (_,i)=>{
            const n = document.createElement('div');
            n.style.cssText='white-space:nowrap;overflow:hidden;width:164px;font-size:16px';
            n.setAttribute('data-fit','');
            n.textContent='测试标题 '+i+' 文本重复'.repeat(7)+'ii';
            root.appendChild(n);
            return n;
        });
        fitAll(root);
        const kept = names.map(n=>n.__lastFit);
        names.forEach(n=>n.style.width='165px');
        fitAll(root);
        const reused = names.some((n,i)=>n.__lastFit===kept[i]);
        for (const width of [67, 150, 230, 315, 545, 720, 1400]) {
            names.forEach(n=>n.style.width=width+'px');
            fitAll(root);
            const actual=names.map(n=>n.textContent);
            fitAll(root,true);
            if (names.some((n,i)=>n.textContent!==actual[i] || n.scrollWidth>n.clientWidth+1)) return false;
        }
        return reused && names.every(n=>n.textContent===n.dataset.full);
    """)
