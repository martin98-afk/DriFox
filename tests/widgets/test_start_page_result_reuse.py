"""工作台插件搜索跨过虚拟列表边界时，保留结果和键盘反馈。"""

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_workbench_start_navigation import start_page  # noqa: F401

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def catalog(start_page, qtbot):  # noqa: F811
    widget, _, js = start_page
    entries = [
        dict(key=f"workbench:g{i % 5}-{i}", kind="workbench", id=f"g{i % 5}-{i}", title=f"工具 {i}") for i in range(600)
    ]
    widget.set_entries(entries)
    qtbot.waitUntil(lambda: not widget._push_pending)
    assert js("document.getElementById('hitCount').textContent") == "600"
    js("""window.findText=q=>{box.value=q;box.dispatchEvent(new Event('input'))};
        window.resultList=document.getElementById('popResults');
        window.current=()=>document.getElementById(box.getAttribute('aria-activedescendant'));
        window.topRow=current();""")
    return widget, js


def test_reuse_switches_between_full_and_windowed_layouts(catalog, qtbot):
    widget, js = catalog
    js("""key('ArrowDown');window.second=current();findText('g1-')""")
    assert js("""resultList.children.length===120 && current()===second && second.id==='hit-0' && second.dataset.pick==='0' &&
        !second.style.height && !second.style.top && !second.hasAttribute('aria-setsize') &&
        panel.querySelectorAll('.sel').length===1""")
    js("""window.last=resultList.lastElementChild;
        for(let i=0;i<4;i++){findText('g2-');findText('g1-')}""")
    assert js("last===resultList.lastElementChild && current()===second")
    js("findText('工具')")
    assert js("""current()===topRow && second.id==='hit-1' && second.dataset.pick==='1' &&
        second.getAttribute('aria-posinset')==='2' && second.getAttribute('aria-setsize')==='601' &&
        panel.querySelectorAll('.sel').length===1 && resultList.querySelectorAll('button').length<32""")
    with qtbot.waitSignal(widget.pluginRequested) as chosen:
        js("second.click()")
    assert chosen.args == ["workbench", "g1-1"]


def test_same_result_keeps_feedback_and_page_keys_stay_inside(catalog):
    _, js = catalog
    assert js("""(() => {
        const observer = new MutationObserver(()=>{});
        observer.observe(topRow, {attributes:true,attributeFilter:['class','aria-selected']});
        findText('工');findText('工具');
        const changes=observer.takeRecords();
        observer.disconnect();
        return current()===topRow && !changes.length;
    })()""")
    js("""window.pageRows=Math.floor(resultList.clientHeight/topRow.offsetHeight);
        window.showing=()=>current().getBoundingClientRect().bottom<=resultList.getBoundingClientRect().bottom+1 &&
            current().getBoundingClientRect().top>=resultList.getBoundingClientRect().top-1;
        key('PageDown',true);
        box.dispatchEvent(new KeyboardEvent('keydown',{key:'PageDown',shiftKey:true,bubbles:true}));""")
    assert js("current()===topRow")
    js("key('PageDown')")
    assert js("current().title==='工具 '+pageRows && showing() && document.activeElement===box")
    js("key('PageDown'); key('PageUp')")
    assert js("current().title==='工具 '+pageRows && showing()")
    js("findText('g1-'); key('PageDown')")
    assert js("current().dataset.pick===String(pageRows) && showing()")
    js("key('PageUp');key('PageUp')")
    assert js("current().id==='hit-0' && resultList.scrollTop===0 && showing()")
    js("findText('工具 599');key('PageDown')")
    assert js("current().textContent.includes('浏览器') && panel.querySelectorAll('.sel').length===1")
    js("key('PageUp')")
    assert js("current().title==='工具 599' && showing()")


@pytest.fixture
def bundled_themes(monkeypatch):
    """插件热更新测试可能在共享索引里留下临时主题，开始页应从随包配置切换。"""
    from plugins.qt_frontend.utils import theme_manager
    from plugins.qt_frontend.utils.design_tokens import Colors
    from tests.widgets._theme_preview import isolated_theme_manager

    with monkeypatch.context() as patch:
        yield isolated_theme_manager(patch, theme_manager)
    Colors.refresh()


def test_dark_search_icon_after_theme_switch_and_compact_hint(start_page, qtbot, monkeypatch, bundled_themes):  # noqa: F811
    from plugins.qt_frontend.utils import theme_mode

    widget, _, js = start_page
    for light in (True, False):
        name = theme_mode.default_theme_for(light)
        assert bundled_themes.get_theme(name) is not None
        monkeypatch.setattr(bundled_themes, "get_current_theme_id", lambda theme=name: theme)
        widget.refresh_theme()
        qtbot.waitUntil(lambda: not widget._push_pending)
        assert js("document.documentElement.dataset.theme") == ("light" if light else "dark")
    assert js("getComputedStyle(panel.querySelector('.page-keys')).display==='inline'")
    x, y, w, h = js("""(() => {
        const r=panel.querySelector('.pop-ic svg').getBoundingClientRect();
        return [r.left,r.top,r.width,r.height];
    })()""")

    # Servo 在 SVG 继承过渡中的 currentColor 时可能仍画旧色。校验实际图标像素。
    def dark_icon_visible():
        image = widget.grab().toImage()
        scale = image.width() / widget.width()
        pixels = [
            image.pixelColor(i, j).lightness()
            for i in range(round(x * scale), round((x + w) * scale))
            for j in range(round(y * scale), round((y + h) * scale))
        ]
        return sum(value < 60 for value in pixels) > len(pixels) // 3 and sum(value > 100 for value in pixels) > 5

    qtbot.waitUntil(dark_icon_visible, timeout=5000)
    widget.resize(300, 470)
    qtbot.waitUntil(lambda: js("getComputedStyle(panel.querySelector('.page-keys')).display === 'none'"))
    assert js("panel.querySelector('.pop-foot').scrollWidth<=panel.querySelector('.pop-foot').clientWidth")
