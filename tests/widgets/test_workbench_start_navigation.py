"""工作台开始页在真实 Servo 文档内的键盘导航、主题与列表刷新。"""

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.workbench_start_page import WorkbenchStartPage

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
    from plugins.qt_frontend.utils.design_tokens import Animations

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


def test_empty_search_recent_pages_and_plugins(start_page, qtbot, monkeypatch, tmp_path):
    from importlib import import_module
    from types import SimpleNamespace

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets import workbench_start_page as start

    page, entries, js = start_page
    data = import_module("plugins.system-browser.ui.data")

    service = import_module("plugins.system-browser.services")
    monkeypatch.setattr(service.library, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(data, "library", service.execute)
    browser = SimpleNamespace(metadata={"recent_web_pages": data.load_recent_web_pages})
    monkeypatch.setattr(UIPluginRegistry, "get_floating_cards", lambda self: {"browser": browser})
    recent = ["workbench:1", "removed", "workbench:4", "workbench:0", "card:browser", "workbench:2"]
    monkeypatch.setattr(start, "_recent_plugins", lambda: recent)
    for i in range(4):
        data.record_history(f"https://example.org/{i}?test=hidden", f"文档 <img src=x> {i}" + "长标题" * 30)
    for url in ["file:///tmp/hidden", "https://name:password@host.test", "javascript:void(0)", "data:text/html,test"]:
        data.record_history(url, "应当过滤")
    page.resize(320, 470)
    page.set_entries(entries + [dict(key="card:browser", kind="card", id="browser", title="浏览器")])
    qtbot.waitUntil(lambda: len(page._web_pages) == 3 and not page._push_pending)
    assert js("!panel.classList.contains('recents') && panel.querySelectorAll('.pop-item').length===120")
    js("box.value='  '; box.dispatchEvent(new Event('input'))")
    assert js("panel.classList.contains('recents') && panel.querySelectorAll('.pop-item').length===6")
    assert js(
        "!panel.querySelector('img') && !panel.innerHTML.includes('test=hidden') && !panel.innerHTML.includes('应当过滤')"
    )
    assert js("panel.querySelector('.pop-sub').textContent") == "example.org"
    assert js("Array.from(panel.querySelectorAll('button'), b=>b.title).slice(3)") == ["工具 4", "工具 0", "浏览器"]
    assert js("document.getElementById('view').scrollWidth <= innerWidth")
    with qtbot.waitSignal(page.webSearchRequested, timeout=3000) as opened:
        js("panel.querySelector('.pop-item').click()")
    assert opened.args == ["https://example.org/3?test=hidden"]
    assert js("!panel.classList.contains('open')")
    js("box.click()")
    with qtbot.waitSignal(page.pluginRequested, timeout=3000) as plugin:
        js("key('ArrowUp'); key('Enter')")
    assert plugin.args == ["card", "browser"]
    js("box.click()")
    data.clear_history()
    page.refresh_data()
    qtbot.waitUntil(lambda: not page._web_pages and not page._push_pending)
    assert js("!panel.querySelector('.pop-sub') && panel.querySelectorAll('.pop-item').length===3")
    js("box.value='网页查询'; box.dispatchEvent(new Event('input'))")
    with qtbot.waitSignal(page.webSearchRequested, timeout=3000) as search:
        js("key('Enter')")
    assert search.args == ["网页查询"]
    assert js("!panel.classList.contains('open')")


def test_only_focused_empty_search_shows_recent_dropdown(start_page, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import workbench_start_page as start

    page, entries, js = start_page
    monkeypatch.setattr(start, "_recent_plugins", lambda: ["workbench:0"])
    page.resize(480, 740)
    page.set_entries(entries[:2])
    qtbot.waitUntil(lambda: not page._push_pending)
    js("key('Escape'); box.blur()")
    assert js("!panel.childElementCount && box.getAttribute('aria-expanded')==='false'")
    before = js("box.getBoundingClientRect().top")
    grid_top = js("document.getElementById('grid').getBoundingClientRect().top")
    js("box.focus()")
    assert js("panel.classList.contains('recents') && getComputedStyle(panel).position==='absolute'")
    assert js("panel.getBoundingClientRect().top > box.getBoundingClientRect().bottom")
    assert js("document.getElementById('grid').getBoundingClientRect().top") == grid_top
    js("box.value='工';box.dispatchEvent(new Event('input'))")
    assert js("box.getBoundingClientRect().top") == pytest.approx(before, abs=1)
    assert js("!panel.classList.contains('recents')")
    js("box.value='';box.dispatchEvent(new Event('input'))")
    assert js("panel.classList.contains('recents')")
    js("key('Escape')")
    assert js("!panel.childElementCount && !panel.classList.contains('open')")
    assert js("box.getBoundingClientRect().top") == pytest.approx(before, abs=1)
    js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'k',metaKey:true,bubbles:true}))")
    assert js("panel.classList.contains('recents')")
    js("box.blur()")
    assert js("!panel.childElementCount && !panel.classList.contains('open')")


@pytest.mark.parametrize(
    "dismiss", ["key('Escape')", "box.blur()", "tile.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}))"]
)
def test_late_history_does_not_reopen_dismissed_dropdown(start_page, qtbot, monkeypatch, dismiss):
    from types import SimpleNamespace

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets import workbench_start_page as start

    page, _, js = start_page
    pending = []
    browser = SimpleNamespace(metadata={"recent_web_pages": lambda owner, done: pending.append(done)})
    monkeypatch.setattr(UIPluginRegistry, "get_floating_cards", lambda self: {"browser": browser})
    monkeypatch.setattr(start, "_recent_plugins", lambda: [])
    page.set_entries([dict(key="card:browser", kind="card", id="browser", title="浏览器")])
    qtbot.waitUntil(lambda: not page._push_pending)
    js("box.value='';box.dispatchEvent(new Event('input'));window.tile=document.querySelector('.pcard')")
    assert js("!panel.childElementCount")
    js(dismiss)
    pending.pop()([{"url": "https://example.org", "title": "迟到的历史"}])
    qtbot.waitUntil(lambda: not page._push_pending)
    assert js("!panel.childElementCount && box.getAttribute('aria-expanded')==='false'")
    js("box.blur(); box.focus()")
    assert js("panel.classList.contains('recents') && panel.querySelector('.pop-item').title==='迟到的历史'")


def test_manager_keeps_focus_and_scroll_across_preference_echo(start_page, qtbot):
    page, entries, js = start_page

    def echo(order, hidden):
        catalog = {entry["key"]: entry for entry in entries}
        page.set_entries([dict(catalog[key], hidden=key in hidden) for key in order])

    page.prefsChanged.connect(echo)
    js("""document.getElementById('manageBtn').click();
        window.list=document.getElementById('mgrList');
        list.scrollTop=850;
        window.eye=list.children[19].querySelector('.eye');eye.focus();window.y=list.scrollTop;""")
    for hidden in (True, False):
        with qtbot.waitSignal(page.prefsChanged, timeout=3000):
            js("eye.click()")
        qtbot.waitUntil(lambda: not page._push_pending)
        assert page._entries[19]["hidden"] is hidden
        assert js("eye===document.activeElement && list.scrollTop===y && list.children.length===120")
        assert js("eye.closest('.mrow').classList.contains('off')") is hidden
        assert js("eye.getAttribute('aria-label')") == ("显示" if hidden else "隐藏") + "「工具 19」"
        assert js("document.getElementById('mgrCount').textContent") == f"已显示 {118 if hidden else 119} / 120"
    js("key('Escape')")
    assert js("document.activeElement.id==='manageBtn' && document.querySelectorAll('.pcard').length===119")
    js("document.getElementById('manageBtn').click()")
    assert js("list.children[19].querySelector('.eye')===eye")


def _begin_sort(js):
    js("""document.getElementById('manageBtn').click();
        window.list=document.getElementById('mgrList');
        window.pointer=(target,type,y)=>target.dispatchEvent(new MouseEvent(type,{bubbles:true,clientY:y}));
        window.row=list.firstElementChild;
        window.topY=row.getBoundingClientRect().top;
        window.bottomY=list.getBoundingClientRect().bottom;
        pointer(row,'pointerdown',topY+4);""")
    assert js("row.classList.contains('wds-dragging')")


def test_manager_edge_scroll_cancel_and_reverse(start_page, qtbot):
    page, _, js = start_page
    saved = []
    page.prefsChanged.connect(lambda *args: saved.append(args))
    _begin_sort(js)
    js("pointer(document,'pointermove',bottomY-2)")
    qtbot.waitUntil(lambda: js("list.scrollTop > 75"), timeout=3000)
    js("key('Escape')")
    assert js("row===list.firstElementChild && list.scrollTop===0 && !document.querySelector('.wds-placeholder')")
    assert not saved
    js("""pointer(row,'pointerdown',topY+4);
        pointer(document,'pointermove',topY+254);
        pointer(document,'pointermove',topY+1);
        pointer(document,'pointermove',topY+133);""")
    assert js("list.children[2].classList.contains('wds-placeholder')")
    with qtbot.waitSignal(page.prefsChanged, timeout=3000) as signal:
        js("pointer(document,'pointerup',topY+133)")
    assert signal.args[0][:4] == ["workbench:1", "workbench:2", "workbench:0", "workbench:3"]
    assert signal.args[1] == ["workbench:1"]
    assert js("list.children[2]===row && !document.querySelector('.wds-dragging') && list.children.length===120")
    qtbot.wait(80)
    assert len(saved) == 1 and js("list.scrollTop") == 0


def test_manager_reduced_motion_and_pointer_cancel(start_page, qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    page, _, js = start_page
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    page.refresh_theme()
    qtbot.waitUntil(lambda: not page._push_pending)
    _begin_sort(js)
    js("pointer(document,'pointermove',topY+170)")
    assert js("list.children[3].classList.contains('wds-placeholder')")
    assert js("Array.from(list.children).every(x=>!x.style.transform && !x.style.transition)")
    with qtbot.assertNotEmitted(page.prefsChanged, wait=80):
        js("pointer(document,'pointercancel',topY+170)")
    assert js("list.firstElementChild===row && !document.querySelector('.wds-placeholder')")


def test_search_reuses_rows_and_reindexes_after_filtering(start_page, qtbot):
    page, entries, js = start_page
    js("""window.searchFor=q=>{box.value=q;box.dispatchEvent(new Event('input'))};
        window.tenth=panel.querySelectorAll('.pop-item')[9];
        key('ArrowDown');searchFor('工具 10')""")
    assert js("panel.querySelector('.sel')===tenth && tenth.dataset.pick==='0' && tenth.id==='hit-0'")
    js("searchFor('<模糊>')")
    assert js(
        "panel.querySelectorAll('.pop-item').length===1 && panel.querySelector('.sel').textContent.includes('<模糊>')"
    )
    js("searchFor('工具')")
    assert js("panel.querySelector('.sel')===first && panel.querySelectorAll('.sel').length===1")
    assert js("tenth.dataset.pick==='9' && tenth.id==='hit-9'")
    page.set_entries([{**entry, "title": entry["title"] + " 新"} for entry in entries])
    qtbot.waitUntil(lambda: not page._push_pending)
    assert js("panel.querySelector('.sel')!==first && panel.querySelector('.sel').title==='工具 0 新'")
    with qtbot.waitSignal(page.pluginRequested, timeout=3000) as signal:
        js("panel.querySelector('#hit-9').click()")
    assert signal.args == ["workbench", "10"]


def test_manager_keyboard_move_keeps_focus_order_and_hidden(start_page, qtbot):
    page, _, js = start_page
    js("""document.getElementById('manageBtn').click();
        window.list=document.getElementById('mgrList');
        window.eye=list.querySelector('.eye');eye.focus();
        window.moveItem=(key,altKey=true)=>eye.dispatchEvent(new KeyboardEvent(
            'keydown',{key,altKey,bubbles:true,cancelable:true}));""")
    with qtbot.assertNotEmitted(page.prefsChanged, wait=50):
        js("moveItem('ArrowUp');moveItem('ArrowDown',false)")
    with qtbot.waitSignal(page.prefsChanged, timeout=1600) as signal:
        js("moveItem('ArrowDown')")
    assert signal.args[0][:3] == ["workbench:1", "workbench:0", "workbench:2"]
    assert signal.args[1] == ["workbench:1"]
    assert js("document.activeElement===eye && list.children[1].contains(eye)")
    with qtbot.waitSignal(page.prefsChanged, timeout=1600):
        js("moveItem('ArrowUp')")
    assert js("document.activeElement===eye && list.firstElementChild.contains(eye)")


def test_manager_drag_layout_reads_and_cleanup(start_page, qtbot):
    _, _, js = start_page
    _begin_sort(js)
    reads = js("""(() => {
        const proto=Element.prototype, read=proto.getBoundingClientRect;
        let calls=0;
        proto.getBoundingClientRect=function(){calls++;return read.call(this)};
        try {pointer(document,'pointermove',topY+310);}
        finally {proto.getBoundingClientRect=read;}
        return calls;
    })()""")
    assert reads <= 2
    js("pointer(document,'pointerup',topY+310)")
    assert js("list.children[6]===row && Array.from(list.children).every(x=>!x.style.transform && !x.style.top)")


@pytest.mark.parametrize("count", [80, 600])
def test_search_resize_keeps_keyboard_target_and_actions_visible(start_page, qtbot, count):
    page, _, js = start_page
    page.set_entries([dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}") for i in range(count)])
    qtbot.waitUntil(lambda: not page._push_pending)
    # Servo 先更新 innerHeight，随后派发 resize。等页面完成本次事件后再断言第一帧布局。
    js("""for(let i=0;i<5;i++) key('ArrowDown');
        window.addEventListener('resize',()=>{window.resizedHeight=innerHeight;});
        window.fits=()=>{
            const active=document.getElementById(box.getAttribute('aria-activedescendant'));
            const list=document.getElementById('popResults').getBoundingClientRect();
            const r=active.getBoundingClientRect(), footer=panel.querySelector('.pop-foot').getBoundingClientRect();
            return active.dataset.pick==='5' && r.top>=list.top-1 && r.bottom<=list.bottom+1 &&
                   footer.bottom<=innerHeight && footer.top>=list.bottom &&
                   panel.querySelector('#pluginHits + .pop-label').getBoundingClientRect().top>=list.bottom;
        }""")
    page.resize(310, 286)
    qtbot.waitUntil(lambda: js("window.resizedHeight===286"))
    assert js("fits()")
    assert js("""(() => {
        const list=document.getElementById('popResults');
        const step=panel.querySelector('.sel').getBoundingClientRect().height;
        return Math.abs(Math.round(list.clientHeight/step)*step-list.clientHeight)<1;
    })()""")
    page.resize(450, 740)
    qtbot.waitUntil(lambda: js("window.resizedHeight===740"))
    assert js("fits() && document.getElementById('popResults').clientHeight>=260")
    with qtbot.waitSignal(page.pluginRequested, timeout=3000) as signal:
        js("key('Enter')")
    assert signal.args == ["workbench", "5"]


def test_manager_returns_to_same_tiles_and_picks_the_new_order(start_page, qtbot):
    page, _, js = start_page
    js("""window.manage=()=>document.getElementById('manageBtn').click();
        window.done=()=>document.getElementById('mgrDone').click();
        window.grid=document.getElementById('grid');
        window.lastTile=grid.lastElementChild;
        manage();document.querySelector('.eye').click();done();""")
    assert js("grid.lastElementChild===lastTile && grid.children.length===118 && !tile.isConnected")
    js("manage();document.querySelector('.eye').click();done()")
    assert js("grid.firstElementChild===tile && grid.children.length===119")
    _begin_sort(js)
    js("pointer(document,'pointermove',topY+133);pointer(document,'pointerup',topY+133);done()")
    assert js("grid.children[1]===tile && grid.firstElementChild.dataset.key==='workbench:2'")
    with qtbot.waitSignal(page.pluginRequested, timeout=3000) as signal:
        js("grid.firstElementChild.click()")
    assert signal.args == ["workbench", "2"]


def test_manager_middle_row_can_cross_origin_and_cancel(start_page, qtbot):
    page, _, js = start_page
    _begin_sort(js)
    js("""pointer(document,'pointercancel',topY+4);
        window.middle=list.children[3];window.initial=list.scrollHeight;
        window.stride=list.children[1].getBoundingClientRect().top-topY;
        pointer(middle,'pointerdown',topY+3*stride+4);""")
    # 向下越过目标行中心，向上回到目标行中心之前。
    for destination, offset in ((0, 4), (5, 36), (1, 4)):
        js(f"pointer(document,'pointermove',topY+{destination}*stride+{offset})")
        qtbot.waitUntil(lambda: js(f"list.children[{destination}].classList.contains('wds-placeholder')"))
    qtbot.waitUntil(
        lambda: js("""Array.from(list.children).slice(0,7).every(
        (item,i)=>Math.abs(item.getBoundingClientRect().top-topY-i*stride)<1)""")
    )
    with qtbot.assertNotEmitted(page.prefsChanged, wait=50):
        js("key('Escape')")
    assert js("""list.children[3]===middle && list.scrollHeight===initial &&
        !document.querySelector('.wds-shift,.wds-dragging,.wds-placeholder')""")


def test_manager_merges_visibility_and_order_before_grid_return(start_page):
    _, _, js = start_page
    js("""window.grid=document.getElementById('grid');
        window.original=Array.from(grid.children);
        document.getElementById('manageBtn').click();
        window.rows=Array.from(document.querySelectorAll('#mgrList .eye'));
        rows[0].click(); rows[1].click(); rows[0].click();
        window.moveItem=(i,key)=>rows[i].dispatchEvent(new KeyboardEvent(
            'keydown',{key,altKey:true,bubbles:true,cancelable:true}));
        moveItem(0,'ArrowDown');moveItem(0,'ArrowDown');moveItem(3,'ArrowUp');""")
    assert js("document.querySelector('#mgrList .eye')===rows[1]")
    assert js("original.every((t,i)=>t===grid.children[i])")
    js("document.getElementById('mgrDone').click()")
    assert js("""(() => {
        const shown=Array.from(document.querySelectorAll('#mgrList .mrow:not(.off)'));
        return shown.length===grid.children.length && shown.every((r,i)=>r.dataset.key===grid.children[i].dataset.key);
    })()""")


def test_search_by_plugin_id_clear_and_recover_hidden(start_page, qtbot):
    page, _, js = start_page
    page.set_entries([
        dict(key="workbench:terminal", kind="workbench", id="terminal", title="终端"),
        dict(key="workbench:terminal-old", kind="workbench", id="terminal-old", title="旧终端", hidden=True),
    ])
    qtbot.waitUntil(lambda: not page._push_pending)
    js("""box.value='终端 TERMINAL'; box.dispatchEvent(new Event('input'))""")
    assert js("panel.querySelectorAll('.pop-item').length===2 && panel.querySelector('.sel').title==='终端'")
    assert js("!document.getElementById('clearSearch').hidden && document.getElementById('shortcut').hidden")
    with qtbot.waitSignal(page.pluginRequested) as opened:
        js("key('Enter')")
    assert opened.args == ["workbench", "terminal"]
    js("document.getElementById('clearSearch').click()")
    assert js("box.value==='' && document.activeElement===box && document.getElementById('clearSearch').hidden")
    js("""document.getElementById('manageBtn').click();
        document.querySelector('.eye').click(); document.getElementById('mgrDone').click()""")
    assert js("!document.querySelector('.pcard') && document.getElementById('showHidden').offsetWidth > 0")
    js("""document.getElementById('showHidden').click(); document.querySelector('.eye').click();
        document.getElementById('mgrDone').click()""")
    assert js("document.querySelector('.pcard').textContent.includes('终端') && !document.getElementById('empty').offsetWidth")
