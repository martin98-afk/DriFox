"""设置页真实 Servo 排版与键盘交互，使用合成配置，避免写用户设置。"""

import json
import sys

import pytest

from app.widgets.cards.settings.web_settings_page import _document
from app.widgets.servo_view import ServoView, servo_host_path


@pytest.fixture
def settings_dom(qtbot):
    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    options = [{"label": f"选项 {i}", "value": str(i)} for i in range(6)]
    rows = [
        {"type": "switch", "key": "flag", "title": "开关"},
        {"type": "select", "key": "mode", "title": "模式", "options": options},
        {"type": "swatch", "key": "theme", "title": "主题", "options": options},
    ]
    state = {"sections": [{"rows": rows}], "values": {"mode": "0", "theme": "1"}}
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(950, 620)
    view.show()
    script = "Object.assign(state, " + json.dumps(state) + "); render();"
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(_document(state, extra_script=script, auto_connect=False))

    def js(code):
        response = []
        view.runJavaScript(code, response.append)
        qtbot.waitUntil(lambda: bool(response), timeout=5000)
        return response[0]

    qtbot.waitUntil(lambda: js("document.querySelectorAll('.swatch').length") == 6)
    yield view, js
    view.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="只在 macOS 开启设置页映射短暂保留")
def test_quick_resume_reuses_only_own_mapping_then_releases(settings_dom, qtbot):
    view, js = settings_dom
    view.enable_quick_resume()
    qtbot.waitUntil(lambda: view._frame_capacity > 0 and not view._image.isNull())
    mapping = view._frame_mapping
    generation = view._frame_generation
    view.hide()
    assert view._frames_paused and view._frame_expiry.isActive()
    view.show()
    assert view._frame_mapping is mapping and view._frame_generation > generation
    assert not view._frame_expiry.isActive()
    js("document.querySelector('.switch').click()")
    qtbot.waitUntil(lambda: view._image_generation == view._frame_generation)
    assert js("state.values.flag")
    view.hide()
    qtbot.waitUntil(lambda: view._frame_capacity == 0, timeout=2500)
    assert mapping.closed and view._frame_file is None
    view.show()
    qtbot.waitUntil(lambda: view._image_generation == view._frame_generation)
    assert view._frame_mapping is not mapping
    assert js("state.values.flag")


def test_collapsed_viewport_does_not_publish_wrapped_height(settings_dom, qtbot):
    view, js = settings_dom
    js("window.heights = []; bridge = {reportHeight: h => window.heights.push(h)}; window.__reportHeightNow()")
    assert js("window.heights.length") == 1
    view.resize(1, 1)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 1)
    js("window.__reportHeightNow()")
    assert js("window.heights.length") == 1
    view.resize(600, 620)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 600)
    js("window.__reportHeightNow()")
    assert js("window.heights.length") >= 2


def test_theme_grid_and_grouped_rows_reflow(settings_dom, qtbot):
    view, js = settings_dom
    assert js("document.querySelector('.group-next').nextElementSibling.classList.contains('group-prev')")
    assert js("document.querySelector('.switch').getBoundingClientRect().width") == 38
    for width, lines in [(950, 1), (600, 2), (350, 3), (950, 1)]:
        view.resize(width, 620)
        qtbot.waitUntil(
            lambda: js("new Set(Array.from(document.querySelectorAll('.swatch'),s=>s.offsetTop)).size") == lines
        )
        assert js("document.body.scrollWidth <= window.innerWidth + 1")
    assert js("state.values.theme") == "1"


def test_dropdown_keyboard_and_anchor(settings_dom, qtbot):
    view, js = settings_dom
    view.resize(350, 620)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 350)
    js("document.querySelector('.select').click()")
    assert js("!document.querySelector('.menu').hidden")
    assert js("""(() => {
        const rect = document.querySelector('.menu').getBoundingClientRect();
        const btn = document.querySelector('.select').getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && Math.abs(rect.top - btn.bottom - 6) < 2;
    })()""")
    for key in ["End", "Enter"]:
        js(f"document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {{key: '{key}'}}))")
    assert js("state.values.mode") == "5"
    assert js("document.querySelector('.menu').hidden")
    js("document.querySelector('.select').click()")
    for key in ["Home", "Escape"]:
        js(f"document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {{key: '{key}'}}))")
    assert js("state.values.mode") == "5"
    assert js("document.activeElement === document.querySelector('.select')")
