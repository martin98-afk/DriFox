"""用实际 Servo 页面检查历史标题两端停留、改宽和禁用动效。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_history_caption_reads_once_and_resets(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    titles = ["工作区历史记录与跨会话切换的滚动位置恢复验证", "搜索结果高亮", "检查主题切换"]
    records = [{"session_id": str(i), "project": "DriFox", "title": title} for i, title in enumerate(titles)]
    apis = {"session.history": {"list": lambda *args: records}}
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 480)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')") is True, timeout=10000)
    js("""
        state.motion = true;
        window.testRow = [...host.querySelectorAll('.history')].find(row => row.textContent.includes('工作区'));
        window.captionBox = testRow.querySelector('.caption');
        window.captionText = testRow.querySelector('.caption-text');
        startCaptionSlide(testRow);
    """)
    assert js("testRow._slide.text === null") is True
    js("stopCaptionSlide(testRow); startCaptionSlide(testRow)")
    qtbot.waitUntil(lambda: js("captionBox.hasAttribute('data-slide')") is True)
    qtbot.waitUntil(lambda: js("captionBox.style.getPropertyValue('--read-position')") == "300%", timeout=6000)
    expected = "'translateX(-' + (captionText.scrollWidth - captionBox.clientWidth) + 'px)'"
    assert js("captionText.style.transform === " + expected) is True
    qtbot.waitUntil(lambda: js("slidingRow === null") is True, timeout=6000)
    reset = "!testRow._slide && !captionBox.hasAttribute('data-slide') && !captionText.style.transform"
    assert js(reset) is True
    js("startCaptionSlide(testRow)")
    qtbot.waitUntil(lambda: js("captionBox.hasAttribute('data-slide')") is True)
    page.resize(540, 480)
    qtbot.waitUntil(lambda: js(reset) is True)
    js("startCaptionSlide(testRow)")
    qtbot.waitUntil(lambda: js("slidingRow === null") is True)
    assert js(reset) is True
    js("state.motion = false; startCaptionSlide(testRow)")
    assert js(reset) is True
