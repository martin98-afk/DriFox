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


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_branch_suffix_stays_outside_clipped_title(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    title = "请给一份本周工作总结的示例并列出后续安排"
    records = [
        {"session_id": "original", "project": "示例", "title": title},
        {"session_id": "fork", "project": "示例", "title": title + " [分支]"},
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(240, 460)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.branch-caption')") is True, timeout=10000)
    js("window.forkButton = host.querySelector('.branch-caption'); window.forkRow = forkButton.parentNode")
    assert js("forkButton.getAttribute('aria-label')") == records[1]["title"]
    assert js("forkButton.querySelector('.caption-text').textContent") == title
    assert js("forkButton.clientWidth - forkButton.querySelector('.caption').clientWidth") > 25
    assert js("host.querySelectorAll('.pick:not(.branch-caption)').length") >= 1
    js("updateRow(forkRow, {...forkRow._item, title:'已重命名'})")
    assert js("forkButton.classList.contains('branch-caption')") is False
    assert js("forkButton.querySelector('.caption-text').textContent") == "已重命名"


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_history_title_reserves_space_only_while_hovered(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    title = "检查侧栏长会话标题是否延伸到右边缘，悬停才给操作按钮让位"
    records = [{"session_id": "s1", "project": "示例", "title": title}]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 360)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history .caption-text')") is True, timeout=10000)
    js("""
        window.titleRow = host.querySelector('.history');
        window.titleBox = titleRow.querySelector('.caption');
        window.actionBox = titleRow.querySelector('.chat-actions');
    """)
    assert js("titleRow.querySelector('.time') === null") is True
    assert js("titleRow.querySelector('.caption-text').textContent") == title
    assert js("actionBox.getBoundingClientRect().width") == 0
    full_width = js("titleBox.clientWidth")
    assert js("titleBox.firstElementChild.scrollWidth > titleBox.clientWidth") is True
    no_title_background = """(() => {
        const overlay = getComputedStyle(titleBox, '::before').backgroundImage;
        return getComputedStyle(titleBox).backgroundColor === 'rgba(0, 0, 0, 0)' &&
            (overlay === '' || overlay === 'none');
    })()"""
    assert js(no_title_background) is True
    fade_levels = "[...titleBox.querySelectorAll('.caption-fade')].map(n => Number(getComputedStyle(n).opacity))"
    qtbot.waitUntil(lambda: len(js(fade_levels)) >= 2)
    levels = js(fade_levels)
    assert levels == sorted(set(levels), reverse=True)
    assert 0 < min(levels) < max(levels) < 1
    assert js("titleBox.textContent") == title
    js("titleBox.dataset.slide = ''")
    assert all(level == 1 for level in js(fade_levels))
    js("titleBox.removeAttribute('data-slide')")
    assert js(fade_levels) == levels
    initial_faded = js("titleBox.querySelector('.caption-fade').textContent")
    js("titleRow.classList.add('pointer-hover', 'current')")
    assert js("actionBox.getBoundingClientRect().width") > 0
    assert js("titleBox.clientWidth") < full_width
    assert js(no_title_background) is True
    faded_text = "titleBox.querySelector('.caption-fade')?.textContent || ''"
    qtbot.waitUntil(lambda: js(faded_text) not in ('', initial_faded))
    js("titleRow.classList.remove('pointer-hover', 'current')")
    assert js("titleBox.clientWidth") == full_width
    qtbot.waitUntil(lambda: js(faded_text) == initial_faded)
    page.resize(700, 360)
    qtbot.waitUntil(lambda: js(fade_levels) == [])
    page.resize(300, 360)
    qtbot.waitUntil(lambda: js(faded_text) == initial_faded)
    js("updateRow(titleRow, {...titleRow._item, title: '短标题'})")
    assert js("titleBox.firstElementChild.scrollWidth < titleBox.clientWidth") is True
    assert js(fade_levels) == []
    assert js(no_title_background) is True
