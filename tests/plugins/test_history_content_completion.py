"""正文查询完成时保留搜索列表、滚动位置和键盘目标，使用离屏 Servo。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def history_search(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    rows = [{"session_id": f"s{i}", "project": "DriFox", "title": f"Report {i}"} for i in range(250)]
    calls = []

    def search(self, query="", request_id=""):
        calls.append(query or request_id)
        if query == "report":
            return {"done": False, "request_id": "poll"}
        if query == "other":
            return {"done": True, "results": [{"session_id": "s42", "message_id": "m", "snippet": "Other"}]}
        return {"done": True, "failed": query == "retry", "results": []}

    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: rows}}.get)
    monkeypatch.setattr(web.HistoryPage, "rpc_search_content", search)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 440)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    js("""openSearch();
        window.typeTerm = value => {
            search.input.value = value;
            search.input.dispatchEvent(new Event('input'));
        };
    """)
    return js, calls


def test_equivalent_input_retains_pending_search_and_cursor(history_search, qtbot):
    js, calls = history_search
    js("""typeTerm('Report');
        for (let i = 0; i < 24; ++i)
            search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
        window.beforeRows = list.items;
        window.beforeTop = host.scrollTop;
    """)
    qtbot.waitUntil(lambda: js("host.querySelector('.key-active')?._item.id === 's24'"))
    assert js("""(() => {
        typeTerm(' REPORT ');
        return [list.items === beforeRows, activePosition, beforeTop > 0 && beforeTop === host.scrollTop];
    })()""") == [True, 24, True]
    qtbot.waitUntil(lambda: js("contentStatus === ''"))
    assert calls == ["report", "poll"]
    assert js("""[list.items === beforeRows, resultCount.textContent, shortcuts.hidden, resultContext.textContent,
        host.querySelector('.key-active')?._item.id, beforeTop === host.scrollTop]""") == [
        True,
        "25 / 250",
        False,
        "",
        "s24",
        True,
    ]


def test_content_result_refreshes_empty_state_and_retries_failure(history_search, qtbot):
    js, calls = history_search
    for term, text in (("nothing", "没有匹配的会话"), ("retry", "正文搜索失败"), ("RETRY", "正文搜索失败")):
        assert js(f"typeTerm('{term}'); host.querySelector('.empty-message').textContent") == "正在搜索正文…"
        qtbot.waitUntil(lambda: js("host.querySelector('.empty-message')?.textContent") == text)
        assert js("searchInfo.querySelector('[role=status]').textContent").endswith(text)
    assert calls == ["nothing", "retry", "retry"]
    assert js("searchInfo.classList.contains('failed')")
    js("typeTerm('Other')")
    qtbot.waitUntil(lambda: js("host.querySelector('.key-active')?._item.id === 's42'"))
    assert js("!summary.textContent.includes('正文搜索失败')")
    assert js("[list.items.length, list.items[0].bodyHit, contentHits.get('s42').message_id]") == [1, True, "m"]


def test_search_feedback_keeps_the_count_in_place(history_search):
    js, _ = history_search
    assert (
        js("""(() => {
        // 固定测试 token，不受全局减弱动效设置和自定义主题影响。
        searchInfo.style.setProperty('--dur-hover', '120ms');
        searchInfo.style.setProperty('--hover', '#232326');
        searchInfo.style.setProperty('--selected', '#353540');
        searchInfo.classList.remove('motion');
        const rect = () => resultCount.getBoundingClientRect();
        const color = () => getComputedStyle(resultCount).backgroundColor;
        const before = rect(), plain = color();
        typeTerm('Report');
        const pending = color();
        const geometry = [rect().x === before.x, rect().width === before.width, rect().height === before.height];
        const reduced = getComputedStyle(resultCount).transitionDuration;
        searchInfo.classList.add('motion');
        const enabled = getComputedStyle(resultCount).transitionDuration;
        typeTerm('re');
        return [pending !== plain, ...geometry, reduced === '0s', enabled !== reduced,
            !searchInfo.classList.contains('pending')];
    })()""")
        == [True] * 7
    )
