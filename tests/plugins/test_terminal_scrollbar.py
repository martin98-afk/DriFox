"""终端滚动条在多次重绘和批量输出间只提交必要的几何变化。"""

import pytest

from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.terminal.ui.document import terminal_document_url


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_terminal_scrollbar_burst_and_idle_render(qtbot):
    view = WebView()
    qtbot.addWidget(view)
    view.resize(540, 330)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.load(terminal_document_url(view))

    def js(script):
        results = []
        view.page().runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    # 直接驱动 xterm 回调，避免把系统 shell 的输出分批时机当作帧边界。
    counts = js("""(() => {
        const rail = document.getElementById("history");
        const thumb = document.getElementById("thumb");
        const active = {baseY: 20, viewportY: 15};
        const events = {};
        const term = {rows: 20, buffer: {active},
            scrollLines(n) {
                active.viewportY = Math.max(0, Math.min(active.baseY, active.viewportY + n));
                events.scroll();
            },
            onRender: f => events.render = f, onResize: f => events.resize = f, onScroll: f => events.scroll = f};
        attachScrollbar(term);
        events.render();
        const observed = new MutationObserver(() => {});
        observed.observe(rail, {attributes: true, subtree: true});
        for (let i = 0; i < 200; i++) events.render();
        const idle = observed.takeRecords().length;
        for (let i = 0; i < 200; i++) {
            active.viewportY = ++active.baseY;
            events.scroll();
        }
        events.render();
        const burst = observed.takeRecords().length;
        observed.disconnect();
        window.scrollCheck = {term, events, active, rail, thumb};
        return [idle, burst, rail.getAttribute('aria-valuenow'), rail.getAttribute('aria-valuemax')];
    })()""")
    print("终端滚动条属性写入次数及最终位置", counts)
    assert counts[2:] == ["220", "220"]
    assert counts[0] == 0 and counts[1] <= 6
    assert js("""(() => {
        const {term, events, active, rail, thumb} = scrollCheck;
        term.rows = 220;
        events.resize();
        if (Math.abs(parseFloat(thumb.style.height) - rail.clientHeight / 2) > 1) return false;
        active.viewportY = 0;
        events.scroll();
        return true;
    })()""")
    # 没有后续 onRender 时也应提交最后一次滚动。
    qtbot.waitUntil(lambda: js("scrollCheck.rail.getAttribute('aria-valuenow') === '0'"))
    assert js("""(() => {
        const {events, active, rail, thumb} = scrollCheck;
        rail.dispatchEvent(new KeyboardEvent('keydown', {key: 'PageDown'}));
        events.render();
        if (rail.getAttribute('aria-valuenow') !== '220') return false;
        rail.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowUp'}));
        events.render();
        if (rail.getAttribute('aria-valuenow') !== '219') return false;
        active.viewportY = 0;
        active.baseY = 0;
        events.render();
        if (!rail.hidden) return false;
        active.baseY = 220;
        events.render();
        return !rail.hidden && parseFloat(thumb.style.top) === 0;
    })()""")
    assert js("scrollCheck.rail.style.height = '180px'") == "180px"
    qtbot.waitUntil(lambda: js("Math.abs(parseFloat(scrollCheck.thumb.style.height) - 90) < 1"))
