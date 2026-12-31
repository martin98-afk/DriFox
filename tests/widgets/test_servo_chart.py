"""验证工作台图表页通过原生 Servo 进程加载、绘制、调整视口和回传 PNG。"""

import base64
import os
from pathlib import Path
import re
import shutil
import subprocess

from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QWheelEvent
import psutil
import pytest

from plugins.qt_frontend.widgets.chart_svg import CHART_SVG_SCRIPT
from tools.eol_guard import write_text_keep_eol
from plugins.qt_frontend.widgets.cards.settings.chart_viewer_card import ChartViewerCard
from plugins.qt_frontend.widgets.servo_view import chat_servo_owner, servo_host_path


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_chart_view_uses_native_servo(qtbot, qapp):
    card = ChartViewerCard()
    card.resize(600, 420)
    card.show()
    view = card._webview
    failures = []
    view.renderFailed.connect(failures.append)

    def evaluate(script):
        result = []
        view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result or failures), timeout=10000)
        assert not failures, failures
        return result[0]

    def load(mode, data):
        with qtbot.waitSignal(view.loadFinished, timeout=30000) as signal:
            card.load_chart(mode, base64.b64encode(data.encode()).decode())
        assert signal.args == [True], failures

    try:
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="80"><rect width="160" height="80" fill="red"/></svg>'
        load("svg", svg)
        pid = view._process.processId()
        assert evaluate("window._chartType") == "svg"

        def red_center():
            image = view.grab().toImage()
            return image.pixelColor(image.rect().center()) == QColor("red")

        qtbot.waitUntil(red_center, timeout=10000)
        initial_width = evaluate("innerWidth")
        card.resize(card.width() + 80, card.height())
        qtbot.waitUntil(lambda: evaluate("innerWidth") == initial_width + 80, timeout=10000)

        def scroll(amount, modifiers):
            center = view.rect().center()
            qapp.sendEvent(
                view,
                QWheelEvent(
                    QPointF(center),
                    QPointF(view.mapToGlobal(center)),
                    QPoint(),
                    QPoint(0, amount),
                    Qt.NoButton,
                    modifiers,
                    Qt.ScrollUpdate,
                    False,
                ),
            )

        # 鼠标悬停在页面上，键盘焦点仍在卡片头部。只有滚轮事件携带 Ctrl。
        card._export_btn.setFocus()
        assert not view.hasFocus()
        scroll(120, Qt.ControlModifier)
        qtbot.waitUntil(
            lambda: "scale(1.15)" in evaluate("document.querySelector('.chart-pan-layer').style.transform"), timeout=5000
        )
        scroll(-120, Qt.ControlModifier)
        qtbot.waitUntil(lambda: "scale(1)" in evaluate("document.querySelector('.chart-pan-layer').style.transform"), timeout=5000)

        # mac 默认把 Command 映射成 ControlModifier；关闭交换时是 MetaModifier，同样要缩放
        scroll(120, Qt.MetaModifier)
        qtbot.waitUntil(
            lambda: "scale(1.15)" in evaluate("document.querySelector('.chart-pan-layer').style.transform"), timeout=5000
        )

        # 按住左键拖拽平移：不放大也能拖
        before = evaluate("document.querySelector('.chart-pan-layer').style.transform")
        start = view.rect().center()
        end = start + QPoint(60, 40)
        qapp.sendEvent(
            view,
            QMouseEvent(QEvent.MouseButtonPress, QPointF(start), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier),
        )
        qapp.sendEvent(
            view, QMouseEvent(QEvent.MouseMove, QPointF(end), Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        )
        qapp.sendEvent(
            view, QMouseEvent(QEvent.MouseButtonRelease, QPointF(end), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        )
        qtbot.waitUntil(
            lambda: evaluate("document.querySelector('.chart-pan-layer').style.transform") != before, timeout=5000
        )

        # 双击复位：Servo 不合成 dblclick，页面按两次 mousedown 间隔识别
        for _ in range(2):
            qapp.sendEvent(
                view,
                QMouseEvent(QEvent.MouseButtonPress, QPointF(start), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier),
            )
            qapp.sendEvent(
                view,
                QMouseEvent(QEvent.MouseButtonRelease, QPointF(start), Qt.NoButton, Qt.NoButton, Qt.NoModifier),
            )
        qtbot.waitUntil(
            lambda: "scale(1)" in evaluate("document.querySelector('.chart-pan-layer').style.transform"), timeout=5000
        )

        exported = []
        card._save_png = lambda name, data: exported.append(QImage.fromData(base64.b64decode(data), "PNG"))
        card._on_export_clicked()
        qtbot.waitUntil(lambda: bool(exported), timeout=10000)
        assert not exported[0].isNull()
        assert exported[0].width() > 160

        load("html", '<button style="width:100px;height:40px">查看差异</button>')
        center = evaluate("""(() => {
            const button = document.querySelector("button");
            button.onclick = () => {window.clicked = true};
            const r = button.getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2];
        })()""")
        qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(*map(round, center)))
        qtbot.waitUntil(lambda: evaluate("window.clicked") is True, timeout=5000)
        card._export_btn.setFocus()
        original = evaluate("innerWidth")
        scroll(120, Qt.NoModifier)
        assert evaluate("innerWidth") == original
        scroll(120, Qt.ControlModifier)
        qtbot.waitUntil(lambda: evaluate("innerWidth") < original, timeout=5000)
        scroll(-120, Qt.ControlModifier)
        qtbot.waitUntil(lambda: evaluate("innerWidth") == original, timeout=5000)

        load("echarts", '{"xAxis":{},"yAxis":{},"series":[{"type":"line","data":[[0,1],[10,2]]}]}')
        def data_span():
            return evaluate("""(() => {
                const chart = echarts.getInstanceByDom(document.querySelector('[_echarts_instance_]'));
                const zoom = chart.getOption().dataZoom[0];
                return zoom.end - zoom.start;
            })()""")

        assert data_span() == 100
        scroll(120, Qt.ControlModifier)
        qtbot.waitUntil(lambda: data_span() < 100, timeout=5000)
        scroll(-120, Qt.ControlModifier)
        qtbot.waitUntil(lambda: abs(data_span() - 100) < 0.001, timeout=5000)

        load("echarts", '{"series":[{"type":"pie","data":[{"value":4,"name":"A"}]}]}')
        assert evaluate("document.querySelectorAll('canvas').length") >= 1
        with qtbot.waitSignal(view.loadFinished, timeout=10000):
            card.clear()
        assert not card._export_ready
        assert evaluate("location.href") == "about:blank"
    finally:
        card.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sip.isdeleted(view)
    qtbot.waitUntil(lambda: not psutil.pid_exists(pid), timeout=5000)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_svg_pixels_remain_visible_during_zoom_and_held_drag(qtbot, qapp, monkeypatch):
    card = ChartViewerCard()
    qtbot.addWidget(card)
    card.resize(600, 420)
    card.show()
    view = card._webview
    svg = '<svg viewBox="0 0 160 80"><rect width="160" height="80" fill="red"/></svg>'
    with qtbot.waitSignal(view.loadFinished, timeout=10000):
        card.load_chart("svg", base64.b64encode(svg.encode()).decode())

    start = view.rect().center()
    def red_at(point):
        ratio = view.devicePixelRatioF()
        return view._image.pixelColor(round(point.x() * ratio), round(point.y() * ratio)) == QColor("red")

    qtbot.waitUntil(lambda: not view._image.isNull() and red_at(start))
    visible = []
    present = view._present_frame

    def record(*args, **kwargs):
        present(*args, **kwargs)
        visible.append(red_at(start))

    monkeypatch.setattr(view, "_present_frame", record)
    for _ in range(4):
        wheel = QWheelEvent(QPointF(start), QPointF(view.mapToGlobal(start)), QPoint(), QPoint(0, 60),
                            Qt.NoButton, Qt.ControlModifier, Qt.ScrollUpdate, False)
        qapp.sendEvent(view, wheel)
        qtbot.wait(20)
    # 右边缘由中心外 80px 移到约 106px。确保收到了缩放后的像素。
    qtbot.waitUntil(lambda: red_at(start + QPoint(98, 0)))
    assert visible and all(visible), "连续缩放期间出现空白帧"

    visible.clear()
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseButtonPress, QPointF(start), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    for dx in range(3, 31, 3):
        end = QPointF(start + QPoint(dx, 0))
        qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        qtbot.wait(20)
    qtbot.waitUntil(lambda: red_at(start + QPoint(128, 0)))
    assert visible and all(visible), "按住鼠标拖动期间出现空白帧"
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_expanded_svg_keeps_visible_text_and_stable_frames_when_zoomed(qtbot, qapp):
    import hashlib

    card = ChartViewerCard()
    qtbot.addWidget(card)
    card.resize(580, 340)
    card.show()
    view = card._webview
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 280 120">
        <rect width="280" height="120" fill="white"/>
        <rect x="40" y="15" width="200" height="85" rx="9" fill="#d8e8ff"/>
        <text x="140" y="65" fill="#172445" text-anchor="middle" font-size="24">节点文字</text></svg>"""
    with qtbot.waitSignal(view.loadFinished, timeout=10000):
        card.load_chart("svg", base64.b64encode(svg.encode()).decode())

    def js(script):
        result = []
        view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    qtbot.waitUntil(lambda: js("!!document.querySelector('[data-dfx-glyphs] path')"))
    for delta in (0, 120, 120, -120):
        if delta:
            old = js("document.querySelector('.chart-pan-layer').style.transform")
            center = view.rect().center()
            wheel = QWheelEvent(QPointF(center), QPointF(view.mapToGlobal(center)), QPoint(), QPoint(0, delta),
                                Qt.NoButton, Qt.ControlModifier, Qt.ScrollUpdate, False)
            qapp.sendEvent(view, wheel)
            qtbot.waitUntil(lambda: js("document.querySelector('.chart-pan-layer').style.transform") != old)
        x, y, w, h = js("""(() => {
            const r = document.querySelector('svg').getBoundingClientRect();
            return [r.x+r.width*0.26, r.y+r.height*0.32, r.width*0.48, r.height*0.28];
        })()""")
        dpr = view.devicePixelRatioF()

        def glyph_frame():
            tile = view.grab().toImage().copy(*(round(n*dpr) for n in (x,y,w,h)))
            dark = sum(tile.pixelColor(col,row).lightness() < 105
                       for col in range(0,tile.width(),2) for row in range(0,tile.height(),2))
            return dark, hashlib.sha256(tile.constBits().asstring(tile.byteCount())).digest()

        qtbot.waitUntil(lambda: glyph_frame()[0] > 16)
        qtbot.wait(120)
        count, pixels = glyph_frame()
        assert count > 16
        for _ in range(4):
            qtbot.wait(60)
            assert glyph_frame()[1] == pixels


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_widget_fence_executes_with_theme_bridge_and_reports_height(qtbot):
    from plugins.qt_frontend.widgets.card_render_core import _WIDGET_CSP
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    view = CodeWebViewer()
    qtbot.addWidget(view)
    view.resize(520, 260)
    view.show()
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    js = view._run_js_sync
    js("window.addEventListener('message', e => { if (e.data.demo) window.demo = e.data.demo });")
    widget = ("<article style='height:175px'>互动</article><script>__drifoxBridge.getTheme()"
              ".then(t => parent.postMessage({demo: typeof t.isDark}, '*'));</script>")
    view.append_chunk("```widget\n" + widget + "\n```")
    qtbot.waitUntil(lambda: js("window.demo") == "boolean")
    qtbot.waitUntil(lambda: js("document.querySelector('iframe')?.style.height") == "175px")
    assert js("""(() => {
        const frame = document.querySelector('iframe');
        const doc = new DOMParser().parseFromString(frame.srcdoc, 'text/html');
        return [frame.sandbox.value, doc.querySelector('meta[http-equiv]').content];
    })()""") == ["allow-scripts", _WIDGET_CSP]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_tool_preview_highlight_travels_across_glyphs(qtbot):
    import json

    from plugins.qt_frontend.widgets.card_render_core import _render_tool_streaming_block
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    chat = CodeWebViewer()
    qtbot.addWidget(chat)
    chat.resize(440, 140)
    chat.show()
    qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
    tool = _render_tool_streaming_block("pending", "read", "MMMMMMMMMMMMMMMMMMMM")
    js = chat._run_js_sync
    js(f"_setStreamingDock(true); document.querySelector('#content-placeholder').innerHTML = {json.dumps(tool)}")
    if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        assert js("getComputedStyle(document.querySelector('.tool-sweep-band')).animationName") == "none"
        return
    x, y, w, h = js("""(() => {
        const r = document.querySelector('.tool-streaming-preview').getBoundingClientRect();
        return [r.x, r.y, r.width, r.height];
    })()""")
    scale = chat.devicePixelRatioF()
    rect = [round(v * scale) for v in (x, y, w, h)]
    assert min(rect[2:]) > 0

    # 首次布局会短暂冻结装饰动画，等扫光时钟恢复再采样。
    qtbot.waitUntil(lambda: js("getComputedStyle(document.querySelector('.tool-sweep-band')).animationDuration") == "3s")
    # 在同一条真实动画上取四帧，比较左右字形区域与停顿帧的像素差。
    js("""window.bands = document.querySelectorAll('.tool-sweep-band');
        for (const band of bands) {
            band.style.animationName = 'none';
            getComputedStyle(band).animationName;
            band.style.animationPlayState = 'paused';
            band.style.removeProperty('animation-name');
        }""")

    def sample(elapsed_ms):
        js(f"bands.forEach(b => b.style.animationDelay = '-{elapsed_ms}ms'); window.sampleReady = false;"
           "requestAnimationFrame(() => requestAnimationFrame(() => { window.sampleReady = true; }))")
        qtbot.waitUntil(lambda: bool(js("window.sampleReady")))
        frames = []
        chat.captureFrame(frames.append)
        qtbot.waitUntil(lambda: bool(frames))
        image = frames[0].copy(*rect)
        third = image.width() // 3
        return [image.copy(x, 0, third, image.height()) for x in (0, image.width() - third)]

    resting = sample(1600)
    assert resting == sample(2600)
    left = sample(285)
    right = sample(570)
    assert left[0] != resting[0] and left[1] == resting[1]
    assert right[0] == resting[0] and right[1] != resting[1]

    # 实际字形上应同时看得到青色前沿和紫色尾迹。
    colors = [left[0].pixelColor(x, y) for x in range(left[0].width()) for y in range(left[0].height())]
    assert any(c.green() > c.red() + 25 and c.blue() > c.red() + 30 for c in colors)
    assert any(c.red() > c.green() + 20 and c.blue() > c.red() + 20 for c in colors)

    # 暂停在入场中点，从实际栅格比较左右字形。运行行的位置在揭示期间保持不动。
    baseline = sample(1600)
    js("""window.preview = document.querySelector('.tool-streaming-preview');
        window.testEntry = {start: 0, shown: -1, steps: 20, ms: 460};
        paintToolLabel(preview, testEntry, 230);""")
    half = sample(1600)
    assert half[0] == baseline[0] and half[1] != baseline[1]
    js("paintToolLabel(preview, testEntry, 460)")
    assert sample(1600) == baseline


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_tool_preview_sweep_survives_parameter_updates_and_execution(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    chat = card.viewer
    js = chat._run_js_sync
    try:
        qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
        # 字符数属于普通工具。文件编辑工具只在差异可用后展示行数，单独验证其预览。
        card.update_tool_streaming("progress", "read", {"_args_len": 10})
        qtbot.waitUntil(lambda: js("!!document.querySelector('.tool-streaming-preview')"))
        assert not js("!!document.querySelector('.tool-streaming-spinner,.dfx-ring-turn')")
        reduced = js("matchMedia('(prefers-reduced-motion: reduce)').matches")
        js("window.toolPreview = document.querySelector('.tool-streaming-preview')")
        position = "getComputedStyle(toolPreview.firstElementChild).clipPath"
        js("window.toolTitle = document.querySelector('.tool-progress-title');"
           "window.toolCount = document.querySelector('[data-tool-count]');")
        count_clip = "getComputedStyle(toolCount).clipPath"
        if not reduced:
            assert js("toolTitle.style.getPropertyValue('--enter-duration')") == "227ms"
            qtbot.wait(140)
            clip = js("getComputedStyle(toolTitle).clipPath")
            right = re.search(r" ([\d.]+)%", clip)
            assert right and 0 < float(right[1]) < 100, clip
            assert "100%" in js("getComputedStyle(toolPreview).clipPath")
            assert "100%" in js(count_clip)
            qtbot.wait(160)
            assert js("getComputedStyle(toolTitle).clipPath") == "none"
            clip = js("getComputedStyle(toolPreview).clipPath")
            right = re.search(r" ([\d.]+)%", clip)
            assert right and 0 < float(right[1]) < 100, clip
            assert "100%" in js(count_clip)
            card.update_tool_streaming("progress", "read", {"_args_len": 19})
            qtbot.waitUntil(lambda: js("toolCount.textContent") == "(19字符)")
            qtbot.waitUntil(lambda: js("getComputedStyle(toolPreview).clipPath") == "none" and
                            js(count_clip) != "none" and "100%" not in js(count_clip))
        samples = []
        for count in range(20, 40):
            card.update_tool_streaming("progress", "read", {"_args_len": count})
            qtbot.waitUntil(lambda: str(count) in (js("document.querySelector('.tool-streaming-badge')?.textContent") or ""))
            qtbot.wait(85)
            assert js("toolPreview === document.querySelector('.tool-streaming-preview')")
            assert js("toolCount === document.querySelector('[data-tool-count]')")
            samples.append(js(position))
        assert js(count_clip) == "none" and js("toolCount.textContent") == "(39字符)"
        if not reduced:
            assert len(set(samples)) >= 4, samples
        card.finish_tool_streaming("progress", "read", {"path": "input.txt"})
        card.append_tool_result("read", {"path": "input.txt"}, result="完成", tool_call_id="progress")
        qtbot.waitUntil(lambda: not js("!!document.querySelector('.tool-streaming-preview')"))
        card.update_tool_streaming("cmd", "write", {"_args_len": 10})
        qtbot.waitUntil(lambda: js("!!document.querySelector('.tool-streaming-preview')"))
        js("window.toolPreview = document.querySelector('.tool-streaming-preview');"
           "window.toolTitle = document.querySelector('.tool-streaming-block .tool-progress-title');")
        assert not js("!!document.querySelector('[data-tool-count]')")
        assert js("toolPreview.hasAttribute('data-awaiting-args')")
        qtbot.waitUntil(lambda: js("getComputedStyle(toolPreview).clipPath") == "none")
        path = "src/rendering/commands/example.txt"
        card.update_tool_streaming("cmd", "write", {"path": path})
        qtbot.waitUntil(lambda: bool(js("toolPreview.textContent.includes('example.txt')")))
        assert js("toolPreview === document.querySelector('.tool-streaming-preview')")
        if not reduced:
            assert js("toolPreview.style.getPropertyValue('--enter-duration')") == "680ms"
            qtbot.wait(200)
            assert js("getComputedStyle(toolPreview).clipPath") != js("getComputedStyle(toolTitle).clipPath")
        card.finish_tool_streaming("cmd", "write", {"path": path})
        name = "getComputedStyle(document.querySelector('.tool-sweep-band')).animationName"
        qtbot.waitUntil(lambda: js("document.querySelector('.tool-streaming-block')?.dataset.streaming") == "false")
        assert js(name) == ("none" if reduced else "tool-preview-sweep")
        title_x = js("toolTitle.getBoundingClientRect().x")
        card.append_tool_result("write", {"path": path}, result="完成", tool_call_id="cmd")
        qtbot.waitUntil(lambda: not js("!!document.querySelector('.tool-streaming-preview')"))
        js("""window.resultRow = document.querySelector('.tool-block[data-tool-call-id="cmd"]')""")
        assert bool(js("resultRow.hasAttribute('data-just-completed')")) == (not reduced)
        assert abs(js("resultRow.querySelector('.tool-result-title').getBoundingClientRect().x") - title_x) <= 1
        assert js("getComputedStyle(resultRow.querySelector('.tool-result-title')).animationName") == "none"
        assert js("getComputedStyle(resultRow.querySelector('.tool-status-badge')).animationName") == (
            "none" if reduced else "tool-badge-appear"
        )
        if not reduced:
            assert js("getComputedStyle(resultRow.querySelector('.tool-preview-outgoing')).animationName") == "tool-preview-depart"
            qtbot.wait(100)
            alpha = float(js("getComputedStyle(resultRow.querySelector('.tool-status-badge')).opacity"))
            assert 0 < alpha < 1
            qtbot.waitUntil(lambda: js("getComputedStyle(resultRow.querySelector('.tool-status-badge')).opacity") == "1")
            qtbot.waitUntil(lambda: not js("!!resultRow.querySelector('.tool-preview-outgoing')"))

            # 真实参数若在左侧标题播放时抵达，右侧仍须等到标题结束。
            card.update_tool_streaming("early", "write", {"_args_len": 5})
            current = """document.querySelector('.tool-streaming-block[data-tool-call-id="early"]')"""
            qtbot.waitUntil(lambda: bool(js(current + "?.querySelector('.tool-streaming-preview')?.textContent")))
            card.update_tool_streaming("early", "write", {"path": path})
            qtbot.waitUntil(lambda: bool(js(current + "?.textContent.includes('example.txt')")))
            assert "100%" in js("getComputedStyle(" + current + ".querySelector('.tool-streaming-preview')).clipPath")
            qtbot.wait(300)
            clips = js("Array.from(" + current + ".querySelectorAll('.tool-progress-title,.tool-streaming-preview'), "
                       "el => getComputedStyle(el).clipPath)")
            assert clips[0] == "none"
            right = re.search(r" ([\d.]+)%", clips[1])
            assert right and 0 < float(right[1]) < 100, clips
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_streaming_text_preserves_chart_and_completed_badge(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(720, 720)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        js("window._toolCompactMode = false")
        card.update_tool_streaming("probe", "read", {"path": "example.txt"})
        qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.tool-streaming-block')")))
        js("""window.badgeStarts = 0;
            document.addEventListener('animationstart', event => {
                if (event.animationName === 'tool-badge-appear') window.badgeStarts++;
            });""")
        card.finish_tool_streaming("probe", "read", {"path": "example.txt"})
        card.append_tool_result("read", {"path": "example.txt"}, result="完成", tool_call_id="probe")
        qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.tool-status-badge')")))
        card.append_text('\n\n```echarts\n{"series":[{"type":"pie","data":[4,6]}]}\n```\n\n')
        qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.echarts-container canvas')")), timeout=15000)
        js("""window.chartNode = document.querySelector('.echarts-container');
            window.chartCanvas = chartNode.querySelector('canvas');
            window.chartInstance = chartNode._chartInstance;""")
        assert js("!!chartInstance")
        text_block = "document.querySelector('.echarts-container').closest('[data-block-wrapper]')"
        for chunk in ("first", "second", "third", "fourth"):
            card.append_text(chunk + " ")
            qtbot.waitUntil(lambda: bool(js(f"{text_block}.textContent.includes('{chunk}')")))
            assert js("""chartNode === document.querySelector('.echarts-container') &&
                chartCanvas === chartNode.querySelector('canvas') &&
                chartInstance === chartNode._chartInstance && !chartInstance.isDisposed()""")
        qtbot.waitUntil(lambda: not js("!!document.querySelector('[data-just-completed]')"))
        assert js("badgeStarts === (matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 1)")
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_parallel_tool_preview_survives_rebuild(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
            pytest.skip("系统设置静态文字")
        card.update_tool_streaming("left", "write", {"path": "left.txt"})
        card.update_tool_streaming("right", "read", {"_path": "right.txt", "_args_len": 124})
        js("""window.rightRow = () => document.querySelector('[data-tool-call-id="right"] .tool-streaming-preview');
            window.rightClip = () => rightRow() && getComputedStyle(rightRow()).clipPath;
            window.rightVisible = () => !!rightRow() && rightClip() === 'none';""")
        js("""window.rightCount = () => document.querySelector('[data-tool-call-id="right"] [data-tool-count]');""")
        qtbot.waitUntil(lambda: bool(js("rightVisible() && rightCount() && getComputedStyle(rightCount()).clipPath === 'none'")))
        card.finish_tool_streaming("left", "write", {"path": "left.txt"})
        card.append_tool_result("write", {"path": "left.txt"}, "完成", tool_call_id="left")
        qtbot.waitUntil(lambda: bool(js("""!!document.querySelector('[data-tool-call-id="left"] .tool-status-badge')""")))
        assert js("rightVisible()")
        js("window.priorRight = rightRow()")
        view._needs_full_render = True
        view._perform_update_v2()
        qtbot.waitUntil(lambda: bool(js("rightRow() && priorRight !== rightRow()")))
        assert js("rightVisible()"), js("rightClip()")
        assert js("getComputedStyle(rightCount()).clipPath") == "none"
        assert js("rightCount().textContent") == "(124字符)"
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_running_tool_elapsed_updates_in_place_and_leaves_result_alone(qtbot):
    import time

    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    card.start_elapsed_tracking()
    card.start_streaming_anim()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        args = {"description": "检查测试"}
        for cid, age in (("slow", 57), ("fast", 4)):
            card.update_tool_streaming(cid, "bash", args)
            card.mark_tool_started(cid, "bash", args, started_at=time.monotonic() - age)
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.tool-elapsed').length") == 2, timeout=5000)
        js("""window.timerRow = document.querySelector('[data-tool-call-id="slow"] .tool-elapsed')""")
        assert int(js("timerRow.textContent.match(/[0-9]+/)[0]")) >= 57
        card.append_tool_result("bash", args, "完成", tool_call_id="fast")
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.tool-elapsed').length") == 1)
        js("window.currentTimer = document.querySelector('.tool-elapsed'); window.priorTime = currentTimer.textContent")
        qtbot.waitUntil(lambda: js("currentTimer.isConnected && currentTimer.textContent !== priorTime"), timeout=3000)
        card.append_tool_result("bash", args, "完成", tool_call_id="slow")
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.tool-status-badge').length") == 2)
        view.update_tool_elapsed({"slow": 80})
        assert js("document.querySelectorAll('.tool-elapsed').length") == 0
        card.update_tool_streaming("stop", "bash", args)
        card.mark_tool_started("stop", "bash", args, started_at=time.monotonic() - 9)
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.tool-elapsed').length") == 1)
        card.finish_streaming(force_dock_off=True)
        qtbot.waitUntil(lambda: js("document.querySelectorAll('.tool-elapsed').length") == 0)
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_expanded_flowcharts_preserve_labels_colors_and_aspect(qtbot, tmp_path):
    chrome = shutil.which("chromium") or shutil.which("google-chrome")
    if not chrome:
        candidates = [
            Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
        chrome = next((str(p) for p in candidates if p.is_file()), None)
    if not chrome:
        pytest.skip("需要 headless Chromium 生成已完成布局的原始聊天图表")

    mermaid = (Path(__file__).resolve().parents[2] / "plugins/qt_frontend/resources/web/vendor/mermaid.min.js").as_uri()
    page = tmp_path / "chat.html"
    write_text_keep_eol(
        page,
        f"""<!doctype html><meta charset="utf-8"><script src="{mermaid}"></script>
<style>:root{{--panel:#aaccdd;--line:#2752ae}} .box{{fill:var(--panel)}} .wire{{stroke:var(--line)}}</style>
<svg id="inline" viewBox="0 0 220 100"><rect class="box" width="220" height="70"/>
<text x="10" y="38">Markdown 正文</text><path class="wire" d="M110 70v25"/></svg>
<div id="diagram"></div><pre id="result"></pre><script>{CHART_SVG_SCRIPT}
mermaid.initialize({{startOnLoad:false,securityLevel:'strict',theme:'base'}});
mermaid.render('flow', 'flowchart TD\\n A[提问] -->|检查| B{{内容有结构吗}}; B --> C[完成]').then(r=>{{
    diagram.innerHTML=r.svg;
    result.textContent=[diagram.firstElementChild, inline].map(el=>
        btoa(unescape(encodeURIComponent(_standaloneChartSvg(el))))).join(' ');
}});
</script>""",
    )
    output = subprocess.run(
        [
            chrome,
            "--headless",
            "--disable-gpu",
            "--disable-extensions",
            "--no-first-run",
            "--user-data-dir=" + str(tmp_path / "profile"),
            "--virtual-time-budget=7000",
            "--dump-dom",
            page.as_uri(),
        ],
        capture_output=True,
        timeout=30,
        check=True,
    )
    match = re.search(rb'<pre id="result">([A-Za-z0-9+/=]+) ([A-Za-z0-9+/=]+)</pre>', output.stdout)
    assert match, "未生成两个放大预览载荷"
    card = ChartViewerCard()
    qtbot.addWidget(card)
    card.resize(520, 260)
    card.show()
    view = card._webview
    for mode, data in zip(("mermaid", "svg"), match.groups(), strict=True):
        with qtbot.waitSignal(view.loadFinished, timeout=30000) as loaded:
            card.load_chart(mode, data.decode())
        assert loaded.args == [True]
        results = []
        view.runJavaScript(
            """(() => {
            const svg = document.querySelector('svg'), r = svg.getBoundingClientRect();
            const [x,y,w,h] = svg.getAttribute('viewBox').trim().split(/[ ,]+/).map(Number);
            return [svg.textContent, svg.querySelectorAll('foreignObject').length,
                    r.width/r.height, w/h, r.top >= 0 && r.bottom <= innerHeight, w, h];
        })()""",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results))
        labels, foreign, ratio, expected_ratio, fitted, w, h = results[0]
        assert foreign == 0 and fitted and ratio == pytest.approx(expected_ratio, abs=0.01)
        exported = []
        card._save_png = lambda name, data: exported.append(QImage.fromData(base64.b64decode(data), "PNG"))
        card._on_export_clicked()
        qtbot.waitUntil(lambda: bool(exported), timeout=10000)
        png = exported[0]
        assert (png.width(), png.height()) == (round(w * 3), round(h * 3))
        if mode == "mermaid":
            assert all(label in labels for label in ["提问", "检查", "内容有结构吗", "完成"])
            # 首个节点内必须有实际暗色字形，DOM 上存在文字不足以证明已绘制。
            top = png.copy(png.width() // 2 - 28, 30, 56, 55)
            assert any(top.pixelColor(x, y).lightness() < 110 for x in range(top.width()) for y in range(top.height()))
        else:
            assert "Markdown 正文" in labels
            assert png.pixelColor(8, 8) == QColor("#aaccdd")
            assert png.pixelColor(330, 240).blue() > png.pixelColor(330, 240).red() + 70


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_chat_chart_toolbar_uses_servo_styles_and_preserves_source(qtbot, qapp):
    from xml.etree import ElementTree
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    chat = CodeWebViewer()
    qtbot.addWidget(chat)
    chat.resize(560, 350)
    chat.show()
    qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
    chat.append_chunk("""正文

```mermaid
flowchart TD
A[提问] -->|检查| B{内容有结构吗}
B --> C[完成]
```

```svg
<svg xmlns="http://www.w3.org/2000/svg" width="300" height="160" viewBox="0 0 300 160">
<style>.wire{stroke:var(--line);stroke-width:4}</style>
<rect width="300" height="80" fill="var(--box)"/><text x="20" y="38">内联图</text>
<foreignObject x="165" y="95" width="95" height="32">
<div xmlns="http://www.w3.org/1999/xhtml" style="text-align:center">流程说明</div></foreignObject>
<path class="wire" d="M150 80v60"/></svg>
```""")
    chat.finish_streaming()
    js = chat._run_js_sync
    qtbot.waitUntil(lambda: bool(js("document.querySelectorAll('#content-placeholder .chart-toolbar').length === 2")))
    preview = ".mermaid-block.mermaid-outlined > .mermaid-preview"
    qtbot.waitUntil(lambda: bool(js(f"document.querySelector('{preview}')?.naturalWidth")), timeout=15000)
    # 用原图节点定位预览中的文字区域，排除边框与箭头。
    center = js("""(() => {
        const block = document.querySelector('.mermaid-block'), svg = block.querySelector('svg');
        block.classList.remove('mermaid-outlined');
        const r = svg.getBoundingClientRect(), n = svg.querySelector('.node rect').getBoundingClientRect();
        block.classList.add('mermaid-outlined');
        const p = block.querySelector('img').getBoundingClientRect();
        return [p.x + (n.x + n.width/2 - r.x) / r.width * p.width,
                p.y + (n.y + n.height/2 - r.y) / r.height * p.height];
    })()""")
    frames = []
    chat.captureFrame(frames.append)
    qtbot.waitUntil(lambda: bool(frames), timeout=5000)
    frame = frames[0]
    scale = chat.devicePixelRatioF()
    cx, cy = (round(v * scale) for v in center)
    glyphs = [frame.pixelColor(x, y)
              for x in range(cx - round(10 * scale), cx + round(10 * scale))
              for y in range(cy - round(5 * scale), cy + round(5 * scale))]
    assert sum(c.alpha() > 200 and c.lightness() < 120 for c in glyphs) >= 7
    # 命中工具栏真实按钮时，聊天 WebView 应显示手形光标。
    chat.resize(560, 850)
    qtbot.wait(150)
    pos = js("""(() => {
        const r = document.querySelector('.mermaid-block .chart-toolbar button').getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2];
    })()""")
    qapp.sendEvent(chat, QMouseEvent(QEvent.MouseMove, QPointF(*pos), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qtbot.waitUntil(lambda: chat.cursor().shape() == Qt.PointingHandCursor)
    expanded = []
    saved = []
    direct_png = []
    chat.chartExpandRequested.connect(lambda kind, payload: expanded.append((kind, payload)))
    chat.saveWidgetFileRequested.connect(lambda _, payload: saved.append(base64.b64decode(payload).decode()))
    chat.saveChartPngRequested.connect(lambda _, data: direct_png.append(QImage.fromData(base64.b64decode(data))))
    card = ChartViewerCard()
    qtbot.addWidget(card)
    card.resize(560, 360)
    card.show()
    for dark, box, line in [(False, "#aaccdd", "#2752ae"), (True, "#304250", "#f88a30")]:
        js(f"document.documentElement.style.setProperty('--box','{box}');"
           f"document.documentElement.style.setProperty('--line','{line}');window._applyChartTheme({str(dark).lower()})")
        js("document.querySelectorAll('.svg-widget-host button').forEach(b => b.click())")
        qtbot.waitUntil(lambda: bool(expanded and saved))
        kind, data = expanded.pop()
        assert kind == "svg"
        assert "var(--box)" in saved.pop()
        diagram = ElementTree.fromstring(base64.b64decode(data))
        assert diagram.find(".//{*}foreignObject") is None
        assert "流程说明" in [el.text for el in diagram.findall(".//{*}text")]
        with qtbot.waitSignal(card._webview.loadFinished, timeout=15000):
            card.load_chart(kind, data)
        images = []
        card._save_png = lambda _, data: images.append(QImage.fromData(base64.b64decode(data)))
        card._on_export_clicked()
        qtbot.waitUntil(lambda: bool(images), timeout=10000)
        assert images[0].pixelColor(18, 18) == QColor(box)
        assert images[0].pixelColor(450, 350) == QColor(line)

    js("document.querySelectorAll('.mermaid-block button').forEach(b => b.click())")
    qtbot.waitUntil(lambda: bool(expanded and direct_png), timeout=15000)
    kind, data = expanded.pop()
    diagram = ElementTree.fromstring(base64.b64decode(data))
    assert kind == "mermaid"
    labels = set(diagram.itertext())
    assert {"提问", "检查", "内容有结构吗", "完成"} <= labels
    png = direct_png[0]
    assert png.width() > 100 and png.height() > png.width()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize("v2", [False, True])
def test_streaming_card_waits_for_inline_svg_and_paints_labels(qtbot, monkeypatch, v2):
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    class Chat(QWidget):
        _shares_chat_servo = True

    owner = Chat()
    qtbot.addWidget(owner)
    owner.resize(720, 600)
    card = MessageCard("assistant", parent=owner)
    card.resize(700, 580)
    owner.show()
    card.show()
    card.ensure_rendered()
    viewer = card.viewer
    qtbot.waitUntil(lambda: viewer._is_js_ready, timeout=15000)
    monkeypatch.setattr(viewer, "_render_v2", v2)
    card.start_streaming_anim()
    prefix = "已收到的正文。" * 40
    card.append_text(prefix + "\n\n")
    js = viewer._run_js_sync
    content = "document.querySelector('#content-placeholder')"
    qtbot.waitUntil(lambda: prefix in (js(content + ".innerText") or ""))
    height = js(content + ".offsetHeight")
    for chunk in ("<sv", 'g width="100%" viewBox="0 0 680 160">\n', '<style>.box{fill:#203040}</style>\n\n',
                  '<rect class="box" width="680" height="160"/><text x="20" y="56" fill="#ee0033">图中文字</text>'):
        card.append_text(chunk)
        qtbot.wait(160)
        assert js(content + ".innerText").strip() == prefix
        assert js(content + ".querySelector('svg') === null")
        assert abs(js(content + ".offsetHeight") - height) < 8
    card.append_text("</svg>\n\n后文")
    def painted():
        rect = js(content + ".querySelector('svg')?.getBoundingClientRect()?.toJSON()")
        if not rect or viewer._image.isNull():
            return False
        scale = viewer.devicePixelRatioF()
        image = viewer._image
        x, y = (round(rect[key] * scale) for key in ("x", "y"))
        if y + 60 * scale >= image.height() or x + 140 * scale >= image.width():
            return False
        box = image.pixelColor(x + round(130 * scale), y + round(38 * scale))
        if box.name() != "#203040":
            return False
        for col in range(x, x + round(130 * scale), 2):
            for row in range(y, y + round(60 * scale), 2):
                color = image.pixelColor(col, row)
                if color.red() > 140 and color.green() < 80:
                    return True
        return False
    qtbot.waitUntil(painted, timeout=10000)
    card.finish_streaming()
    qtbot.waitUntil(lambda: "后文" in js(content + ".innerText") and painted(), timeout=10000)
    card.cleanup()
    assert WebViewPool.get_instance().acquire(chat_owner=chat_servo_owner(owner)) is viewer
    viewer.deleteLater()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize("kind", ["css", "smil", "path"])
def test_animated_svg_moves_pixels_and_keeps_toolbar_source(qtbot, monkeypatch, kind):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    from plugins.qt_frontend.utils.design_tokens import Animations
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    if kind == "smil":
        body = ('<rect x="0" y="18" width="28" height="26" fill="#c24a30">'
                '<animate attributeName="x" from="0" to="150" dur="1s" repeatCount="indefinite"/></rect>')
    elif kind == "path":
        body = ("""<style>.item{animation:travel 1s linear infinite}
        @keyframes travel{from{d:path("M0 18h28v26H0Z")}to{d:path("M150 18h28v26H150Z")}}</style>"""
                '<path class="item" d="M0 18h28v26H0Z" fill="#c24a30"/>')
    else:
        body = ("""<style>@media (prefers-reduced-motion: no-preference){
        .item{animation:travel 1s linear infinite}
        @keyframes travel{from{transform:translateX(0)}to{transform:translateX(150px)}}}</style>"""
                '<rect class="item" y="18" width="28" height="26" fill="#c24a30"/>')
    svg = '<svg width="240" height="80" viewBox="0 0 240 80">' + body + '</svg>'
    chat = CodeWebViewer()
    qtbot.addWidget(chat)
    chat.resize(400, 200)
    chat.show()
    qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
    chat.append_chunk(svg)
    chat.finish_streaming()
    js = chat._run_js_sync
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.svg-widget-host button').length") == 2)
    def moving_positions(view, selector):
        places = set()
        def sample():
            answer = []
            view.runJavaScript(f"document.querySelector('{selector} canvas')?.getBoundingClientRect()?.toJSON()", answer.append)
            qtbot.waitUntil(lambda: bool(answer))
            rect = answer[0]
            if not rect or rect["width"] <= 0:
                return False
            ratio = view.devicePixelRatioF()
            row = round((rect["y"] + rect["height"] * 0.38) * ratio)
            image = view._image
            if not 0 <= row < image.height():
                return False
            left = max(0, round(rect["x"] * ratio))
            right = min(image.width(), round((rect["x"] + rect["width"]) * ratio))
            pixels = [x for x in range(left, right, 2) if image.pixelColor(x, row).name() == "#c24a30"]
            if pixels:
                places.add(pixels[0])
            return len(places) >= 3 and max(places) - min(places) > 12
        qtbot.waitUntil(sample, timeout=8000)
    moving_positions(chat, ".svg-widget-host")
    events = []
    chat.saveWidgetFileRequested.connect(lambda _, data: events.append(base64.b64decode(data).decode()))
    previews = []
    chat.chartExpandRequested.connect(lambda _, data: previews.append(data))
    js("document.querySelectorAll('.svg-widget-host button').forEach(b => b.click())")
    qtbot.waitUntil(lambda: bool(events and previews))
    assert ("<animate " if kind == "smil" else "@keyframes") in events[0]
    assert "<canvas" not in events[0]
    card = ChartViewerCard()
    qtbot.addWidget(card)
    card.resize(400, 220)
    card.show()
    with qtbot.waitSignal(card._webview.loadFinished, timeout=15000):
        card.load_chart("svg", previews[0])
    moving_positions(card._webview, ".chart-body")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_reduced_motion_keeps_static_svg_and_toolbar_after_cache_warmup(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    for enabled in (True, False):
        monkeypatch.setattr(Animations, "motion_enabled", lambda enabled=enabled: enabled)
        viewer = CodeWebViewer()
        qtbot.addWidget(viewer)
        viewer.resize(400, 200)
        viewer.show()
        qtbot.waitUntil(lambda: viewer._is_js_ready, timeout=15000)
        assert viewer._run_js_sync("String(svgMotionEnabled)") == str(enabled).lower()
        if enabled:
            viewer.close()

    viewer.append_chunk(
        '<svg width="160" height="80" viewBox="0 0 160 80">'
        '<rect width="80" height="80" fill="#c24a30">'
        '<animate attributeName="x" from="0" to="80" dur="1s" repeatCount="indefinite"/>'
        '</rect></svg>'
    )
    viewer.finish_streaming()
    js = viewer._run_js_sync
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.svg-widget-host button').length") == 2)

    def painted():
        rect = js("document.querySelector('.svg-widget-host svg')?.getBoundingClientRect()?.toJSON()")
        if not rect:
            return False
        ratio = viewer.devicePixelRatioF()
        x = round((rect["x"] + rect["width"] / 4) * ratio)
        y = round((rect["y"] + rect["height"] / 2) * ratio)
        return viewer._image.rect().contains(x, y) and viewer._image.pixelColor(x, y).name() == "#c24a30"

    qtbot.waitUntil(painted, timeout=8000)
    assert js("document.querySelector('.svg-widget-host canvas') === null")

@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_message_card_streams_with_dialog_covering_it(qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QDialog
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(440, 260)
    card.show()
    card.ensure_rendered()
    viewer = card.viewer
    qtbot.waitUntil(lambda: viewer._is_js_ready)
    card.start_streaming_anim()
    dialog = QDialog(card)
    dialog.setAttribute(Qt.WA_TranslucentBackground)
    dialog.show()
    card.append_text("遮罩期间收到的正文")
    qtbot.waitUntil(lambda: "遮罩期间收到的正文" in (viewer._run_js_sync("document.body.innerText") or ""))
    assert viewer.isVisible()
    dialog.close()
    card.finish_streaming()
    card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize("formatted", [False, True])
def test_streaming_body_reveals_one_burst_across_frames(qtbot, formatted, record_property):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        js("""window.samples = [];
            new MutationObserver(() => {
                const el = document.querySelector('#content-placeholder .v2-live-text');
                if (el) samples.push([Math.round(performance.now()), el.textContent.length]);
            }).observe(document.querySelector('#content-placeholder'),
                       {childList:true, characterData:true, subtree:true});""")
        prefix = "先看**结果**，" if formatted else "先看结果，"
        body = "这是一次同时抵达的长回复🌱。" * (12 if formatted else 160)
        expected = prefix.replace("**", "") + body
        card.append_text(prefix + body, output_phase="final")
        read = "document.querySelector('#content-placeholder .v2-live-text')?.textContent"
        qtbot.waitUntil(lambda: js(read) == expected, timeout=8000)
        if formatted:
            assert js("document.querySelector('.v2-live-text strong')?.textContent") == "结果"
        if not js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
            samples = js("samples")
            distinct = len({n for _, n in samples})
            duration = samples[-1][0] - samples[0][0]
            record_property("distinct_lengths", distinct)
            record_property("reveal_ms", duration)
            assert distinct >= 4 and duration >= 80, samples
        delta = "继续追加🌿。" * (80 if formatted else 1)
        card.append_text(delta, output_phase="final")
        qtbot.waitUntil(lambda: js(read) == expected + delta)
        js("""window.finalLengths = []; new MutationObserver(() => {
            finalLengths.push(document.querySelector('#content-placeholder').textContent.trim().length)
        }).observe(document.querySelector('#content-placeholder'), {subtree:true,childList:true,characterData:true})""")
        card.append_text("最终一批。" * 50, output_phase="final")
        card.finish_streaming()
        final_text = expected + delta + "最终一批。" * 50
        qtbot.waitUntil(lambda: js("document.querySelector('#content-placeholder').textContent.trim()") == final_text)
        assert js("window._v2tw.buf.length === 0")
        if not js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
            assert js("new Set(finalLengths).size") >= 4
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_streaming_prose_continues_in_place_across_markdown_slices(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        js("""window.wrap = () => document.querySelector('[data-block-key="live:0"]');
            window.samples = [];
            new MutationObserver(() => {
                const root = wrap();
                if (root) samples.push(root.textContent);
            }).observe(document.querySelector('#content-placeholder'),
                       {childList:true, characterData:true, subtree:true});""")
        card.append_text("先看**结论**")
        qtbot.waitUntil(lambda: js("wrap()?.querySelector('strong')?.textContent") == "结论")
        card.append_text("，再看依据。")
        qtbot.waitUntil(lambda: "，再看依据。" in (js("wrap()?.textContent") or ""))
        assert js("wrap().querySelector('p').textContent") == "先看结论，再看依据。"
        assert js("wrap().querySelector('strong').textContent") == "结论"

        first = "这是前一段的依据。" * 14
        second = "逐帧出现的后续内容。" * 36
        card.append_text(first + "\n\n**第二段**" + second)
        qtbot.waitUntil(lambda: bool(js("!!wrap()?.querySelector('.v2-live-part')")))
        qtbot.waitUntil(lambda: js("wrap()?.querySelector('.v2-live-text p')?.textContent") == "第二段" + second)
        if not js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
            assert js("samples.filter(s => s.includes('第二段') && !s.endsWith(" + repr(second) + ")).length") >= 2
        assert js("wrap().textContent") == "先看结论，再看依据。" + first + "第二段" + second
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_message_chart_hover_hits_painted_point_after_scrolling(qtbot, qapp):
    import json

    from PIL import Image, ImageChops
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.message_card import MessageCard

    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(640, 460)
    area.setWidgetResizable(True)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
    body = QWidget()
    layout = QVBoxLayout(body)
    layout.setAlignment(Qt.AlignTop)
    area.setWidget(body)
    card = MessageCard("assistant", animate_entry=False)
    layout.addWidget(card)
    area.show()
    option = {
        "animation": False, "tooltip": {"trigger": "item", "formatter": "{b}", "transitionDuration": 0},
        "xAxis": {"min": 0, "max": 10}, "yAxis": {"min": 0, "max": 10},
        "series": [{"type": "scatter", "symbolSize": 20, "itemStyle": {"color": "#fc09be", "opacity": 1},
                    "data": [{"name": "marker", "value": [6, 5]}]}],
    }
    fence = "\n```echarts\n" + json.dumps(option) + "\n```\n"
    card.set_content(fence + "\n\n".join(["间隔段落"] * 90) + "\n" + fence)
    card.ensure_rendered()
    view = card.viewer
    js = view._run_js_sync

    def painted_point():
        image = area.viewport().grab().toImage().convertToFormat(QImage.Format_RGBA8888)
        rgba = Image.frombytes("RGBA", (image.width(), image.height()), image.bits().asstring(image.sizeInBytes()))
        # 从 Qt 已经画出的散点独立取得鼠标位置。
        diff = ImageChops.difference(rgba.convert("RGB"), Image.new("RGB", rgba.size, (252, 9, 190)))
        red, green, blue = diff.split()
        box = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v < 3 else 0).getbbox()
        if box:
            ratio = image.devicePixelRatioF()
            return QPoint(round((box[0] + box[2] - 1) / (2 * ratio)), round((box[1] + box[3] - 1) / (2 * ratio)))

    try:
        qtbot.waitUntil(lambda: view._is_js_ready and js(
            "[...document.querySelectorAll('.echarts-container')].filter(el => el._echartInited).length"
        ) == 2, timeout=20000)
        js("""window.charts = [...document.querySelectorAll('.echarts-container')].map(el => el._chartInstance);
            charts.forEach((chart, index) => {
                chart.getZr().on('mousemove', e => { window.hoverXY = [index, e.offsetX, e.offsetY]; });
                chart.on('mousemove', e => { window.hoverItem = [index, e.name]; });
            });""")
        for index in [0, 1, 0]:
            area.verticalScrollBar().setValue(area.verticalScrollBar().maximum() if index else 0)
            qtbot.waitUntil(lambda: view._band_pending is None and bool(view._paint_y) == bool(index)
                            and painted_point() is not None, timeout=8000)
            frames = []
            view.captureFrame(frames.append)
            qtbot.waitUntil(lambda: bool(frames), timeout=8000)
            point = view.mapFrom(area.viewport(), painted_point())
            js("window.hoverXY = null; window.hoverItem = null")
            qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(point), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
            qtbot.waitUntil(lambda: bool(js("window.hoverXY != null")), timeout=5000)
            expected = js(f"charts[{index}].convertToPixel({{seriesIndex: 0}}, [6, 5])")
            actual = js("window.hoverXY")
            assert actual[0] == index and actual[1:] == pytest.approx(expected, abs=2), (
                actual, expected, point, view._paint_y, view.devicePixelRatioF())
            assert js("window.hoverItem") == [index, "marker"]
            # tooltip 的显示位置也应贴近图上的散点。
            def tooltip_near_point():
                return bool(js(f"""(() => {{
                    const chart = charts[{index}];
                    const tip = [...chart.getDom().children].find(el => el.domBelongToZr);
                    if (!tip || !tip.textContent.includes('marker') || getComputedStyle(tip).visibility !== 'visible')
                        return false;
                    const plot = chart.getZr().painter.getViewportRoot().getBoundingClientRect();
                    const box = tip.getBoundingClientRect();
                    const x = plot.left + {actual[1]}, y = plot.top + {actual[2]};
                    return Math.max(box.left - x, x - box.right, box.top - y, y - box.bottom) <= 22;
                }})()"""))

            qtbot.waitUntil(tooltip_near_point)
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_edit_header_wraps_path_and_stats_together(qtbot, request):
    import json

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.render_helpers import render_tool_block

    view = CodeWebViewer()
    qtbot.addWidget(view)
    request.addfinalizer(view.cleanup)
    view.resize(920, 240)
    view.show()
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    def js(script):
        results = []
        view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results))
        return results[0]

    path = "src/widgets/tab_manager_window.py"
    desc = "给工作台外框 layout 恢复 4px 内边距，避免浏览器内容盖住圆角"
    diff = "--- a/demo\n+++ b/demo\n@@ -1 +1,2 @@\n-old\n+new\n+new2"
    html = render_tool_block("edit", {"path": path, "description": desc}, "完成", True,
                             collapsed=True, tool_call_id="edit-layout", diff=diff)
    js(f"document.getElementById('content-placeholder').innerHTML = {json.dumps(html)}")
    js("""window.measureHeader = width => {
        const block = document.querySelector('.tool-block');
        block.style.width = width + 'px';
        const rect = selector => block.querySelector(selector).getBoundingClientRect();
        const title = rect('.tool-result-title'), path = rect('.tool-result-preview');
        const stats = rect('.tool-diff-stats'), arrow = rect('.cm-collapsible__chevron');
        const badge = block.querySelector('.tool-diff-stats');
        return [title.top, title.bottom, path.top, path.bottom, path.left, path.right,
                stats.top, stats.bottom, stats.left, stats.right, arrow.left,
                badge.scrollWidth, badge.clientWidth];
    };""")
    def measure(width):
        top, bottom, ptop, pbottom, left, right, stop, sbottom, sleft, sright, arrow, scroll, client = js(
            f"measureHeader({width})"
        )
        assert max(ptop, stop) < min(pbottom, sbottom)
        assert left < right <= sleft < sright <= arrow
        assert scroll <= client + 1
        return top, bottom, ptop, pbottom

    for width in (860, 320, 230, 860):
        top, bottom, ptop, pbottom = measure(width)
        if width == 860:
            assert max(top, ptop) < min(bottom, pbottom)
        else:
            assert ptop >= bottom
    assert js("document.querySelector('.tool-path-link').getAttribute('data-open-path')") == path
    assert js("document.querySelector('.tool-status-badge') !== null")
    short = render_tool_block("edit", {"path": "src/ui.py", "description": "修正圆角"}, "完成", True,
                              collapsed=True, tool_call_id="short-edit", diff=diff)
    js(f"document.getElementById('content-placeholder').innerHTML = {json.dumps(short)}")
    top, bottom, ptop, pbottom = measure(320)
    assert max(top, ptop) < min(bottom, pbottom)

@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_echarts_chart_drag_pans_datazoom_and_double_click_resets(qtbot, qapp):
    card = ChartViewerCard()
    qtbot.addWidget(card)
    card.resize(620, 430)
    card.show()
    view = card._webview

    def js(script):
        result = []
        view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=10000)
        return result[0]

    option = ('{"xAxis":{"type":"category","data":["a","b","c","d","e","f"]},'
              '"yAxis":{"type":"value"},"series":[{"type":"line","data":[1,3,2,5,4,6]}]}')
    with qtbot.waitSignal(view.loadFinished, timeout=30000) as signal:
        card.load_chart("echarts", base64.b64encode(option.encode()).decode())
    assert signal.args == [True]
    assert js("typeof window._chartZoomAt") == "function"

    def span():
        return js("(function(){var z=chart.getOption().dataZoom[0];return [z.start,z.end]})()")

    assert js("window._chartZoomAt(1.5, 300, 200)") is True
    qtbot.waitUntil(lambda: span()[1] - span()[0] < 100, timeout=5000)
    before = span()
    center = view.rect().center()
    end = center + QPoint(70, 0)
    qapp.sendEvent(
        view, QMouseEvent(QEvent.MouseButtonPress, QPointF(center), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    )
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(end), Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    qapp.sendEvent(
        view, QMouseEvent(QEvent.MouseButtonRelease, QPointF(end), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    )
    qtbot.waitUntil(lambda: span() != before, timeout=5000)

    for _ in range(2):
        qapp.sendEvent(
            view, QMouseEvent(QEvent.MouseButtonPress, QPointF(center), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        )
        qapp.sendEvent(
            view, QMouseEvent(QEvent.MouseButtonRelease, QPointF(center), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        )
    qtbot.waitUntil(lambda: abs(span()[1] - span()[0] - 100) < 0.01, timeout=5000)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_animated_chart_scroll_keeps_heading_pixels_at_document_position(qtbot, monkeypatch):
    from PIL import Image
    from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.message_card import MessageCard

    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(620, 300)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    area.setWidget(body)
    card = MessageCard("assistant", animate_entry=False)
    layout.addWidget(card)
    area.show()
    sample = Path(__file__).resolve().parents[1] / "fixtures/servo-animated-charts.md"
    card.set_content(sample.read_text(encoding="utf-8"))
    card.ensure_rendered()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready and bool(js("""!!document.querySelector('.echarts-container canvas')
            && parseInt(document.querySelector('iframe')?.style.height) >= 260""")), timeout=20000)
        assert js("document.querySelector('.echarts-container')._chartInstance.getOption().series[0].layout") == "force"
        # 给三段图注正文加不同颜色的左边框，用真实像素读出文字行所在的位置。
        colors = [(248, 19, 71), (19, 177, 81), (27, 89, 249)]
        geometry = js("""window.labels = [...document.querySelectorAll('#content-placeholder strong')]
            .filter(el => /^第[一二三]层/.test(el.textContent)).map(el => el.closest('p'));
            labels.forEach((el,i) => el.style.borderLeft = '4px solid ' + ['#f81347','#13b151','#1b59f9'][i]);
            window.labelGeometry = () => labels.map(el => {
                const r = el.getBoundingClientRect();
                return [r.x, r.top - document.body.getBoundingClientRect().top, r.height];
            });
            labelGeometry()""")
        assert len(geometry) == 3
        qtbot.wait(250)
        bar = area.verticalScrollBar()
        initial_height = view.height()
        observations = set()
        errors = []
        present = view._present_frame

        def sample_frame(*args, **kwargs):
            present(*args, **kwargs)
            image = view._image
            if image.isNull():
                return
            dpr = image.devicePixelRatioF()
            x = round((geometry[0][0] + 2) * dpr)
            stripe = image.copy(x, 0, 1, image.height()).convertToFormat(QImage.Format_RGBA8888)
            raw = stripe.constBits().asstring(stripe.sizeInBytes())
            column = Image.frombytes("RGBA", (1, stripe.height()), raw).convert("RGB")
            for index, color in enumerate(colors):
                top, height = geometry[index][1:]
                for row, pixel in enumerate(column.getdata()):
                    if pixel == color:
                        y = view._image_y + row / dpr
                        observations.add((view._image_y, index))
                        if not top - 2 <= y <= top + height + 2:
                            errors.append((index, round(y), round(top), view._image_y))
                        break

        monkeypatch.setattr(view, "_present_frame", sample_frame)
        for _ in range(5):
            for frac in (0, 0.2, 0.4, 0.6, 0.8, 1, 0.7, 0.5, 0.3):
                bar.setValue(round(frac * bar.maximum()))
                qtbot.wait(22)
        bar.setValue(0)
        qtbot.waitUntil(lambda: view._image_y == 0 and view._band_pending is None)
        assert view.height() == initial_height and bar.value() == 0
        assert js("labelGeometry()") == geometry
        assert {index for _, index in observations} == {0, 1, 2}
        assert len({offset for offset, _ in observations}) >= 3
        assert not errors, errors[:6]
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_streamed_chart_fences_keep_running_while_text_grows(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.resize(680, 600)
    card.show()
    card.ensure_rendered()
    card.start_streaming_anim()
    view = card.viewer
    js = view._run_js_sync
    sample = Path(__file__).resolve().parents[1] / "fixtures/servo-animated-charts.md"
    segments = sample.read_text(encoding="utf-8").split("\n```\n")
    selectors = [".html-widget .dfx-ring", ".drifox-widget iframe", ".echarts-container canvas"]
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        js("window.saved = []; window.loads = 0; document.addEventListener('load', e => {"
           "if (e.target.matches?.('.drifox-widget iframe')) loads++ }, true)")
        for index, selector in enumerate(selectors):
            segment = segments[index]
            closing = "```"
            if index == 1:
                closing += "`"
                segment = segment.replace("```widget", closing + "widget", 1)
                segment += "\n<!--\n```text\n\n    WIDGET_SOURCE_SENTINEL\n\n-->"

            split = segment.rindex("\n")
            card.append_text(segment[:split])
            if index == 1:
                qtbot.waitUntil(lambda: js("!!document.querySelector('.chart-skeleton')") is True, timeout=10000)
            qtbot.wait(130)
            assert not js(f"!!document.querySelector('{selector}')")
            if index == 1:
                assert not js("document.body.innerText.includes('WIDGET_SOURCE_SENTINEL')")
            card.append_text(segment[split:] + f"\n{closing}\n\n")
            qtbot.waitUntil(lambda: bool(js(f"!!document.querySelector('{selector}')")), timeout=10000)
            js(f"saved.push(document.querySelector('{selector}'))")
        assert not js("document.body.innerText.includes('WIDGET_SOURCE_SENTINEL')")
        assert not js("!!document.querySelector('.chart-skeleton')")
        qtbot.waitUntil(lambda: js("parseInt(saved[1].style.height)") == 260)
        assert bool(js("saved.every(el=>el.isConnected) && saved[0] === document.querySelector('.dfx-ring')"))
        for chunk in (segments[-1], "测试继续。", "流式末尾。"):
            card.append_text(chunk)
            qtbot.waitUntil(lambda: chunk.strip() in (js("document.querySelector('#content-placeholder').innerText") or ""))
            assert js("saved.every(el=>el.isConnected) && loads === 1")
        card.finish_streaming()
        qtbot.waitUntil(lambda: bool(js("document.querySelector('#content-placeholder').innerText.includes('流式末尾')")))
        assert js("saved.every(el=>el.isConnected) && loads === 1")
    finally:
        card.cleanup()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_card_copies_only_selected_text(qtbot, qapp):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    view = CodeWebViewer()
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    view._run_js_sync("""(() => {
        const node = document.body.appendChild(document.createTextNode("前缀复制片段后缀"));
        const range = document.createRange();
        range.setStart(node, 2);
        range.setEnd(node, 6);
        getSelection().removeAllRanges();
        getSelection().addRange(range);
    })()""")
    qtbot.waitUntil(lambda: view.page().selectedText() == "复制片段")
    clipboard = qapp.clipboard()
    clipboard.setText("原内容")
    for kind in (QEvent.ShortcutOverride, QEvent.KeyPress):
        event = QKeyEvent(kind, Qt.Key_C, Qt.ControlModifier, "\x03")
        qapp.sendEvent(view, event)
        assert event.isAccepted()
    assert clipboard.text() == "复制片段"
