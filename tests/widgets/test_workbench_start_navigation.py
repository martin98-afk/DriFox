"""工作台开始页在真实 Servo 文档内的键盘导航、主题与列表刷新。"""

import pytest

from app.widgets.servo_view import servo_host_path
from app.widgets.workbench_start_page import WorkbenchStartPage

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def start_page(qtbot):
    page = WorkbenchStartPage()
    qtbot.addWidget(page)
    page.resize(420, 470)
    entries = [
        dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}", hidden=i == 1) for i in range(120)
    ]
    page.set_entries(entries)
    page.show()
    qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)

    def js(script):
        results = []
        page._view.page().runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    assert js("document.querySelectorAll('.pcard').length") == 119
    js("""window.box=document.getElementById('q');window.panel=document.getElementById('pop');
        window.key=(k,ime=false)=>box.dispatchEvent(new KeyboardEvent('keydown',{key:k,isComposing:ime,bubbles:true}));
        box.focus(); box.value='工具'; box.dispatchEvent(new Event('input'));
        window.first=panel.querySelector('.pop-item');window.tile=document.querySelector('.pcard');""")
    yield page, entries, js
    page.hide()
    page._release_view()


def test_arrows_keep_results_and_scroll_to_active_row(start_page, qtbot):
    page, _, js = start_page
    js("for(let i=0;i<32;i++) key('ArrowDown')")
    assert js("panel.querySelector('.pop-item')===window.first")
    assert js("panel.querySelector('.pop-results').scrollTop>0 && panel.querySelector('.sel').dataset.pick==='32'")
    assert js("""(() => {
        const selected = panel.querySelector('.sel'), r=selected.getBoundingClientRect();
        const view = panel.querySelector('.pop-results').getBoundingClientRect();
        const foot = panel.querySelector('.pop-foot').getBoundingClientRect();
        return r.top >= view.top && r.bottom <= view.bottom && foot.bottom <= innerHeight && foot.top >= view.bottom &&
            document.getElementById(box.getAttribute('aria-activedescendant')) === selected;
    })()""")
    with qtbot.waitSignal(page.pluginRequested, timeout=3000) as signal:
        js("key('Enter')")
    assert signal.args == ["workbench", "33"]
    js("key('Escape')")
    assert js("!panel.classList.contains('open') && !box.hasAttribute('aria-activedescendant')")


def test_refresh_preserves_grid_and_ime_selection(start_page, qtbot):
    page, entries, js = start_page
    page.set_entries(entries)
    page.refresh_data()
    page.refresh_theme()
    qtbot.waitUntil(lambda: not page._push_pending)
    assert js("window.tile===document.querySelector('.pcard') && !document.querySelector('.mrow')")
    with qtbot.assertNotEmitted(page.pluginRequested, wait=80):
        js("key('ArrowDown',true);key('Enter',true)")
    assert js("panel.querySelector('.sel')===first")
    js("key('ArrowUp')")
    assert js("panel.querySelector('.sel').dataset.pick==='119'")
    page.set_entries(entries[:3])
    qtbot.waitUntil(lambda: not page._push_pending)
    assert js("panel.querySelectorAll('.sel').length===1 && panel.querySelectorAll('.pop-item').length===3")
    js("document.getElementById('manageBtn').click()")
    assert js("document.querySelectorAll('.mrow').length===3")
    js("document.getElementById('mgrDone').click()")
    assert js("document.querySelectorAll('.pcard').length===2")


def test_theme_and_view_release_preserve_current_catalog(start_page, qtbot, monkeypatch):
    from app.utils.design_tokens import Animations

    page, _, js = start_page
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    page.refresh_theme()
    qtbot.waitUntil(lambda: not page._push_pending)
    assert js("getComputedStyle(document.documentElement).getPropertyValue('--feedback').trim()==='0ms'")
    assert js("document.querySelector('.pcard')===tile && panel.querySelectorAll('.pop-item').length===120")
    page.hide()
    page._release_view()
    page.show()
    qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)
    assert js("document.querySelectorAll('.pcard').length===119 && !document.querySelector('.mrow')")
