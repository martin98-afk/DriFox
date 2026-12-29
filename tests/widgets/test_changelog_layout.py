"""在实际的 Servo 文档上核对更新记录的窄屏、可聚焦性和动效开关。"""

import pytest

from plugins.welcome_changelog.ui import _render


@pytest.mark.parametrize("width, reduced", [(340, True), (660, False)])
def test_release_picker(qtbot, width, reduced):
    from plugins.qt_frontend.widgets.plugin_webview import WebView
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    view = WebView()
    qtbot.addWidget(view)
    view.resize(width, 420)
    view.show()
    releases = [
        {"tag_name": "v1.4.0", "published_at": "2026-03-16", "body_html": "<p>第一版更新说明</p>"},
        {"tag_name": "v1.2.0-" + "beta" * 10, "body_html": "<p>第二版更新说明</p>"},
    ]
    text = _render._render_body(releases)
    mode = " data-reduce-motion" if reduced else ""
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(f'<!doctype html><html{mode}><meta charset="utf-8"><body>{text}</body></html>')

    def js(source):
        result = []
        view.page().runJavaScript(source, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    assert js("document.querySelector('.changelog-shell').offsetHeight") < 180
    assert js("document.querySelector('.changelog-detail').clientWidth") >= width - (35 if width < 400 else 210)
    assert js("document.body.scrollWidth <= window.innerWidth")
    assert js("document.getElementById('cl-r0').focus();document.activeElement.id") == "cl-r0"
    assert js("document.querySelector('label[for=cl-r1]').click(); document.getElementById('cl-r1').checked")
    assert js(
        "document.querySelector('.cl-b0').offsetHeight === 0 && document.querySelector('.cl-b1').offsetHeight > 0"
    )
    if reduced:
        assert js("getComputedStyle(document.querySelector('label')).transitionDuration") == "0s"

    # 连续读两份长说明时，后一版应从开头显示，不能继承前一版的滚动位置。
    assert js("""
        document.querySelectorAll('.changelog-body').forEach(el => {
            el.innerHTML = '<p>长版本说明</p>'.repeat(100);
        });
        const detail = document.querySelector('.changelog-detail');
        const current = document.querySelector('.cl-b1');
        const scroller = current.scrollHeight > current.clientHeight ? current : detail;
        scroller.scrollTop = 320;
        scroller.scrollTop > 200
    """)
    assert js("""
        document.querySelector('label[for=cl-r0]').click();
        document.querySelector('.cl-b0 p').getBoundingClientRect().top >=
            document.querySelector('.changelog-detail').getBoundingClientRect().top
    """)
