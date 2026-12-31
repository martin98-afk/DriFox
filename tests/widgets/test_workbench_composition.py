"""真实 Servo 上的中文输入、目录跳转、排序和隐藏。"""

import pytest
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_start_page_result_reuse import catalog, start_page  # noqa: F401

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


def test_preedit_keeps_keyboard_selection(catalog, qtbot):  # noqa: F811
    widget, js = catalog
    js("""key('PageDown'); key('PageDown');
        window.item=current(); window.offset=resultList.scrollTop; window.title=box.value;
        window.pos=document.getElementById('hitPosition');
        box.dispatchEvent(new Event('compositionstart'));
        findText('go');key('ArrowUp');key('Escape');key('Enter')""")
    assert js("""offset>0 && item===current() && offset===resultList.scrollTop &&
        pos.textContent===(Number(item.dataset.pick)+1)+' / ' && box.parentNode.classList.contains('composing')""")
    js("""box.value=title;box.dispatchEvent(new Event('compositionend'));box.dispatchEvent(new Event('input'))""")
    assert js("current()===item && offset===resultList.scrollTop && !box.parentNode.classList.contains('composing')")
    view = widget._view.focusProxy()
    view.setFocus()
    js("box.select()")
    for term in ("g", "gongju"):
        QApplication.sendEvent(view, QInputMethodEvent(term, []))
        qtbot.waitUntil(lambda: js(f"box.value.includes('{term}')"))
        assert js("current()===item && offset===resultList.scrollTop")
    commit = QInputMethodEvent()
    commit.setCommitString("工具 11")
    QApplication.sendEvent(view, commit)
    qtbot.waitUntil(lambda: js("current() && current().title==='工具 11'"))
    assert js("""!box.parentNode.classList.contains('composing') && resultList.scrollTop===0 &&
        pos.textContent==='1 / ' && document.getElementById('hitCount').textContent==='15'""")
    js("key('ArrowUp')")
    assert js("current().textContent.includes('浏览器') && !pos.textContent")
    js("findText('工具 599')")
    assert js("current().title==='工具 599' && !pos.textContent")


def test_manager_jump_focus_and_reorder(catalog, qtbot):  # noqa: F811
    widget, js = catalog
    js("""key('Escape');document.getElementById('manageBtn').click();
        window.rows=document.getElementById('mgrList');
        window.lastRow=rows.lastElementChild;
        window.first=rows.firstElementChild""")
    assert js("""rows.children.length===600 && rows.querySelectorAll('.eye').length<40 &&
        first.offsetHeight===lastRow.offsetHeight && first.querySelector('.mname').textContent==='工具 0'""")
    js("rows.scrollTop=rows.scrollHeight")
    qtbot.waitUntil(lambda: js("!!lastRow.querySelector('.eye')"))
    assert js("lastRow.querySelector('.mname').textContent==='工具 599'")
    js("window.target=rows.children[303];target.focus()")
    assert js("document.activeElement===target.querySelector('.eye')")
    js(
        """document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',altKey:true,bubbles:true}))"""
    )
    assert js("rows.children[302]===target && document.activeElement===target.querySelector('.eye')")
    js("document.activeElement.click()")
    assert js("target.classList.contains('off') && target.querySelector('.eye').title.includes('显示')")
    js("""document.getElementById('mgrDone').click();document.getElementById('manageBtn').click()""")
    assert js("rows.children[302]===target && target.classList.contains('off') && first===rows.firstElementChild")


def test_grid_scroll_resize_and_focus(catalog, qtbot):  # noqa: F811
    widget, js = catalog
    js("""key('Escape');
        window.grid=document.getElementById('grid'); window.view=document.querySelector('.view');
        window.finalTile=grid.lastElementChild;
        window.focusTile=grid.children[227];""")
    assert js("""grid.querySelectorAll('.pname').length<65 && !finalTile.firstElementChild &&
        grid.firstElementChild.offsetHeight===finalTile.offsetHeight &&
        focusTile.getAttribute('aria-label')==='工具 227'""")
    js("view.scrollTop=view.scrollHeight")
    qtbot.waitUntil(lambda: js("!!finalTile.querySelector('.pname')"))
    assert js("finalTile.textContent.includes('工具 599')")
    js("focusTile.focus()")
    assert js("focusTile===document.activeElement && focusTile.textContent.includes('工具 227')")
    widget.resize(260, 510)
    qtbot.waitUntil(lambda: js("innerWidth<300"))
    js("view.scrollTop=view.scrollHeight/2")
    qtbot.waitUntil(
        lambda: js("""Array.from(grid.children).every(tile=>{
        const r=tile.getBoundingClientRect();
        return r.bottom<0 || r.top>innerHeight || !!tile.querySelector('.pname')
    })""")
    )
    with qtbot.waitSignal(widget.pluginRequested) as chosen:
        js("finalTile.click()")
    assert chosen.args == ["workbench", "g4-599"]
