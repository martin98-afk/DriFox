"""一次性复现：消息卡片内联 SVG 用 var(--text) 着色的文字是否隐形。跑完即删或转正。"""
import pytest
from PyQt5.QtGui import QImage

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")

SVG = '''先看结构：

<svg xmlns="http://www.w3.org/2000/svg" width="600" height="160" viewBox="0 0 600 160">
  <rect x="10" y="10" width="580" height="48" rx="8" fill="var(--panel)" stroke="var(--border)" stroke-width="0.5"/>
  <text x="30" y="40" fill="var(--text)" font-family="sans-serif" font-size="20">变量文字白色</text>
  <rect x="10" y="70" width="580" height="48" rx="8" fill="#101820" stroke="#888888" stroke-width="0.5"/>
  <text x="30" y="100" fill="#ffffff" font-family="sans-serif" font-size="20">写死文字白色</text>
</svg>

尾部继续文字'''


def test_inline_svg_var_text(qtbot, qapp):
    chat = CodeWebViewer()
    qtbot.addWidget(chat)
    chat.resize(640, 320)
    chat.show()
    qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
    chat.append_chunk(SVG)
    chat.finish_streaming()

    js = chat._run_js_sync
    # 等 widget toolbar 挂完、resolve 完成
    qtbot.waitUntil(lambda: bool(js("document.querySelectorAll('.svg-widget-host > svg').length")), timeout=15000)
    info = js("""(() => {
        const svg = document.querySelector('.svg-widget-host > svg');
        const t = svg.querySelectorAll('text');
        const cs = getComputedStyle(document.documentElement);
        return {
            count: t.length,
            wrapped: !!svg.closest('.svg-widget-host'),
            fill0: getComputedStyle(t[0]).fill,
            fill1: getComputedStyle(t[1]).fill,
            attr0: t[0].getAttribute('fill'),
            root_text: cs.getPropertyValue('--text'),
            root_panel: cs.getPropertyValue('--panel'),
            root_bg: cs.getPropertyValue('--bg'),
            rect_fill: getComputedStyle(svg.querySelector('rect')).fill,
            chart_dark: document.documentElement.classList.contains('chart-dark'),
        };
    })()""")
    print("SVG_INFO", info, flush=True)

    frames = []
    chat.captureFrame(frames.append)
    qtbot.waitUntil(lambda: bool(frames), timeout=10000)
    img = frames[0] if isinstance(frames[0], QImage) else QImage.fromData(frames[0], "PNG")
    img.save("/tmp/drifox_inline_svg_probe.png")
    # 第一行文字区（y≈30-42，x 30-260）找白像素；第二行（y≈88-102）作对照
    def white_count(y0, y1):
        n = 0
        for x in range(30, 260):
            for y in range(y0, y1):
                c = img.pixelColor(x, y)
                if c.red() > 200 and c.green() > 200 and c.blue() > 200:
                    n += 1
        return n
    print("WHITE_PIXELS", {"var_text": white_count(28, 44), "hex_text": white_count(86, 104)}, flush=True)
    assert True
