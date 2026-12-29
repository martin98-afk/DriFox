"""真实 Servo 上量左侧列表本身的开销，切换正文的全窗口路径另测。"""

from datetime import datetime, timedelta
from importlib import import_module
from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


@pytest.mark.parametrize(("layout", "size"), [("group", 2000), ("merged", 5000)])
def test_history_sidebar_interactions(qtbot, monkeypatch, layout, size):
    web = import_module("plugins.history-manager.ui.history_web_page")
    anchor = datetime.now() - timedelta(days=14)
    records = [
        {
            "session_id": f"s{i}",
            "title": f"会话 {i} 开发讨论与进度检查",
            "preview": "历史消息预览，中文和 English 文本。" * 3,
            "project": f"项目{i % 16}",
            "last_time": (anchor - timedelta(minutes=17 * i)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        for i in range(size)
    ]
    snapshot = {"window_id": "w", "session_id": "s0"}
    states = {}

    def select(sid, **kwargs):
        snapshot["session_id"] = sid
        page.refresh()  # 宿主加载会话时也会同步刷新侧栏
        return True

    apis = {"session.history": {"list": lambda *a: list(records)}, "session.manage": {"select": select}}
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(snapshot.copy))
    monkeypatch.setattr(web.HistoryPage, "_runtime_states", staticmethod(states.copy))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": layout}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    assert js("state.rows.length") == size

    for op in ("不变刷新", "单行状态", "单行摘要"):
        samples = []
        for i in range(30):
            if op == "单行状态":
                states["s6"] = "streaming" if i % 2 else "question"
            if op == "单行摘要":
                records[0] = dict(records[0], preview=f"第 {i} 次更新")
            start = perf_counter()
            if op == "单行状态":
                page._emit_state_refresh()
            else:
                page.refresh()
            samples.append((perf_counter() - start) * 1000)
        print(f"{size} 条 {op}，宿主调用中位数 {median(samples):.3f} ms")
    qtbot.waitUntil(lambda: js("stateRowById.get('s0').desc === '第 29 次更新'"))
    # 每次请求都核对前端选中状态，避免只量到 RPC 返回或丢掉动作。
    page.run_js("""
        window.timings = [];
        window.initialRows = state.rows;
        (async () => {
            for (let i=0; i<12; ++i) {
                const id = 's' + (i % 4 + 1);
                const start = performance.now();
                await act('select', {session_id:id});
                timings.push(stateRowById.get(id).selected ? performance.now()-start : -1);
            }
        })()
    """)
    qtbot.waitUntil(lambda: js("window.timings?.length === 12"), timeout=15000)
    times = js("timings")
    assert min(times) >= 0
    assert js("state.rows === initialRows")
    print(f"{size} 条，选中往返中位数 {median(times):.2f} ms，最大 {max(times):.2f} ms")

    _drag_bursts(page, js, qtbot)
    if layout == "merged":
        for step in (11, 72, 187):
            _scroll_round_trip(page, js, qtbot, step)


def _scroll_round_trip(page, js, qtbot, step):
    """只在测试文档中统计滚动期间的元素创建，逐帧验证视口两端命中行。"""
    page.run_js(
        """
        (() => {
            const step = STEP;
            const create = document.createElement;
            let made = 0, gaps = 0, frame = 0;
            const intervals = [];
            let stamp = performance.now();
            document.createElement = function(...args) {
                made++;
                return create.apply(this, args);
            };
            function tick() {
                const now = performance.now();
                intervals.push(now - stamp);
                stamp = now;
                const rect = host.getBoundingClientRect();
                const covered = y => document.elementFromPoint(rect.left + 62, y)?.closest('.list-item');
                if (!covered(rect.top + 6) || !covered(rect.bottom - 6)) gaps++;
                host.scrollTop = Math.min(frame, 120 - frame) * step;
                if (++frame <= 120) {
                    requestAnimationFrame(tick);
                } else {
                    document.createElement = create;
                    window.scrollProbe = {step, made, gaps, intervals};
                }
            }
            requestAnimationFrame(tick);
        })()
    """.replace("STEP", str(step))
    )
    qtbot.waitUntil(lambda: js("window.scrollProbe?.step") == step, timeout=15000)
    result = js("window.scrollProbe")
    assert result["gaps"] == 0
    intervals = sorted(result["intervals"][1:])
    assert len(intervals) == 120
    print(
        f"滚动 {step}px/步，createElement {result['made']} 次，"
        f"rAF 间隔中位数 {median(intervals):.2f} ms，P95 {intervals[113]:.2f} ms"
    )


def _drag_bursts(page, js, qtbot):
    """每帧派发 10 次指针移动，计入提交后最后一个坐标的指示线排版。"""
    page.run_js("""
        (() => {
            const node = host.querySelector('.history');
            const box = node.getBoundingClientRect();
            const send = (target, type, y) => target.dispatchEvent(new PointerEvent(type, {
                bubbles:true, pointerId:41, button:0, buttons:1, clientX:box.left+64, clientY:y
            }));
            const hit = document.elementFromPoint;
            let hits = 0;
            document.elementFromPoint = function(...args) {
                ++hits;
                return hit.apply(document, args);
            };
            const times = [];
            const errors = [];
            send(node, 'pointerdown', box.top+16);
            function frame() {
                const end = box.top + (times.length % 5 + 2) * box.height;
                const start = performance.now();
                for (let i=0; i<10; ++i) send(document, 'pointermove', end+i-2);
                const dispatch = performance.now()-start;
                requestAnimationFrame(() => {
                    const line = drag.indicator.getBoundingClientRect();
                    const now = performance.now();
                    times.push([dispatch, now-start]);
                    if (!line.width || Math.abs(line.top+1-end) > 1) errors.push([line.top, end]);
                    if (times.length < 20) return frame();
                    document.elementFromPoint = hit;
                    send(document, 'pointercancel', end);
                    window.dragProbe = {times, hits, errors};
                });
            }
            requestAnimationFrame(frame);
        })()
    """)
    qtbot.waitUntil(lambda: js("!!window.dragProbe"), timeout=15000)
    result = js("dragProbe")
    assert result["errors"] == []
    dispatch, elapsed = zip(*result["times"])
    print(
        f"20 组每组 10 次移动，DOM 命中 {result['hits']} 次，"
        f"每组同步中位 {median(dispatch):.2f} ms，至下一帧读回插入线中位 {median(elapsed):.2f} ms"
    )
