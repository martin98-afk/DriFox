"""历史列表在真实 Servo 文档中的同步筛选和列表提交耗时。"""

from importlib import import_module
from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_history_search_input(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {
            "session_id": f"s{i}",
            "title": f"会话 {i} 开发讨论与进度检查",
            "preview": f"序号 {i} " + "历史消息预览，中文和 English 文本。" * 4,
            "project": f"项目{i % 16}",
        }
        for i in range(5000)
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    page.open_search()
    qtbot.waitUntil(lambda: js("!!host.querySelector('.key-active')"))
    # 在已有搜索结果中组字，候选阶段不能清空列表或启动正文请求。
    samples = []
    for _ in range(9):
        elapsed, changes, submitted, size = js("""(() => {
            const field = search.input;
            const update = text => {
                field.value = text;
                field.dispatchEvent(new Event('input'));
            };
            update('99');
            const before = contentSearchSeq, start = performance.now();
            field.dispatchEvent(new Event('compositionstart'));
            for (const value of ['h', 'hu', 'hui', 'huih', 'huihu', 'huihua']) update(value);
            const changes = contentSearchSeq - before;
            field.value = '会话';
            field.dispatchEvent(new Event('compositionend'));
            update('会话');
            fitAll(host);
            void host.scrollHeight;
            return [performance.now() - start, changes, contentSearchSeq - before, list.items.length];
        })()""")
        samples.append(elapsed)
    print(f"5000 行，拼音六次预编辑再上屏，中位 {median(samples):.2f} ms，预编辑刷新 {changes} 次，合计 {submitted} 次")
    assert (changes, submitted, size) == (0, 1, 5000)

    for term, count in (("会话", 5000), ("en", 5000), ("99", 95), ("", 5000)):
        samples = []
        for _ in range(9):
            result = js(f"""(() => {{
                const input = term => {{
                    search.input.value = term;
                    search.input.dispatchEvent(new Event('input'));
                }};
                input('5');
                const start = performance.now();
                input('{term}');
                return [performance.now() - start, list.items.length, !!host.querySelector('.result-detail')];
            }})()""")
            assert result[1:] == [count, True]
            samples.append(result[0])
        print(f"5000 条历史，{term!r} 中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms")

    # 单独测入列、摘要省略和高亮后的布局，避免把 90 ms 的防抖等待计入渲染。
    for term, count in (("99", 95), ("en", 5000)):
        samples = []
        for _ in range(9):
            result = js(f"""(() => {{
                const input = term => {{
                    search.input.value = term;
                    search.input.dispatchEvent(new Event('input'));
                }};
                input('5');
                fitAll(host);
                const start = performance.now();
                input('{term}');
                fitAll(host);
                const height = host.scrollHeight;
                return [performance.now() - start, list.items.length, host.querySelectorAll('.result-detail').length];
            }})()""")
            assert result[1] == count and 0 < result[2] < 40
            samples.append(result[0])
        print(f"含排版 {term!r} 中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms，挂载 {result[2]} 行")

    # 筛选未读后，其他状态仍会持续推送。采样包含一次实际可见行徽标的更新。
    unread_count = js("""(() => {
        applyStatePatch({unreadRows:Object.fromEntries(state.rows.map(row => [row.id, true]))});
        setStatusFilter('unread');
        return list.items.length;
    })()""")
    assert unread_count == 5000
    samples = []
    for _ in range(9):
        elapsed, size, state = js("""(() => {
            const start = performance.now();
            for (let i = 0; i < 10; ++i) {
                applyStatePatch({rows:{s0:i % 2 ? 'question' : 'thinking'}});
            }
            return [performance.now() - start, list.items.length, list.items[0].state];
        })()""")
        assert (size, state) == (5000, "question")
        samples.append(elapsed)
    print(f"未读筛选 5000 行，10 次状态推送中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms")
