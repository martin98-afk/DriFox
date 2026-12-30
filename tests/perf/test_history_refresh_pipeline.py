"""从真实历史索引写入到侧栏脚本交付，分开测量主线程耗时和发送量。"""

import gc
import tracemalloc
from datetime import datetime, timedelta
from importlib import import_module
from statistics import median
from time import perf_counter, time
from types import SimpleNamespace

import pytest

from tests.plugins.test_history_web_incremental import _make_page
from tests.utils.test_history_manager import _make_manager

pytestmark = pytest.mark.perf


def _records(count):
    start = datetime.now() - timedelta(days=14)
    return [
        {
            "session_id": f"s{i}",
            "title": f"会话 {i} 开发讨论与进度检查",
            "preview": "历史消息预览，中文和 English 文本。" * 2,
            "project": f"项目{i % 16}",
            "last_time": (start - timedelta(minutes=17 * i)).strftime("%Y-%m-%d %H:%M:%S"),
            "messages": [],
        }
        for i in range(count)
    ]


def _sidebar(monkeypatch, tmp_path):
    web = import_module("plugins.history-manager.ui.history_web_page")
    manager = _make_manager(monkeypatch, tmp_path)
    manager._history_loaded = True
    manager._history_limit = 5000
    manager._history_sessions = _records(5000)
    monkeypatch.setattr(manager, "_persist_session", lambda _: None)
    monkeypatch.setattr(manager, "_schedule_save", lambda _: None)
    page = _make_page(web)
    page.context = {"embedded": True}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    api = {"session.history": {"list": lambda p, merge: manager.get_history_list(p, merge_team=merge)}}
    monkeypatch.setattr(web, "_api", api.get)
    return web, manager, page


def _pipeline(monkeypatch, tmp_path):
    bridge_type = import_module("plugins.history-manager.ui.webui.bridge").WebUIBridge
    web, manager, page = _sidebar(monkeypatch, tmp_path)
    scripts = []
    bridge = SimpleNamespace(_ready=True, _queue={}, _flush=SimpleNamespace(start=lambda: None), _page=page)
    page.view = object()
    page.run_js = scripts.append
    page.emit = lambda *args: bridge_type.emit(bridge, *args)

    def refresh():
        web.HistoryPage.refresh(page)
        bridge_type._flush_events(bridge)

    return web, manager, page, scripts, refresh


def test_history_snapshot_rpc(monkeypatch, tmp_path):
    """完整 RPC 从已预热的历史索引到返回字符串。项目筛选、重取和从归档返回共用它。"""
    import json

    bridge = import_module("plugins.history-manager.ui.webui.bridge").WebUIBridge
    web, _manager, page = _sidebar(monkeypatch, tmp_path)
    page.rpc = lambda method, args: getattr(web.HistoryPage, "rpc_" + method)(page, **args)
    stub = SimpleNamespace(_page=page)
    page._data()
    for method in ("filter_project", "switch_tab", "data"):
        times = []
        reply = ""
        for i in range(13):
            if method == "switch_tab":
                page._tab = "archived"
            args = json.dumps({"value": f"项目{i}"} if method == "filter_project" else {})
            start = perf_counter()
            reply = bridge.call(stub, method, args)
            times.append((perf_counter() - start) * 1000)
            envelope = json.loads(reply)
            assert envelope["ok"]
            snapshot = envelope["value"]
            assert snapshot["rev"] == page._ui_rev and snapshot["tab"] == "history"
            if method == "filter_project":
                assert snapshot["filter"] == f"项目{i}"
            rows = snapshot["rows"]
            assert len(rows) == 5000
            assert rows[0]["id"] == "s0" and rows[0]["selected"]
            assert (rows[-1][0] if isinstance(rows[-1], list) else rows[-1]["id"]) == "s4999"
        print(f"rpc {method} median_ms={median(times[2:]):.3f} bytes={len(reply.encode())}")


def test_history_refresh_pipeline(monkeypatch, tmp_path):
    web, manager, page, scripts, refresh = _pipeline(monkeypatch, tmp_path)
    tick = time()
    monkeypatch.setattr(web, "time", SimpleNamespace(time=lambda: tick))
    refresh()
    assert len(page._rows_cache[0]) == 5000
    print(f"initial bytes={len(scripts.pop().encode())}")
    for action in ("rename", "continue", "new", "minute"):
        elapsed, sizes = [], []
        for i in range(13):
            stamp = (datetime.now() + timedelta(seconds=i + 60 * (action == "new"))).strftime("%Y-%m-%d %H:%M:%S")
            messages = [{"role": "user", "timestamp": stamp, "content": f"新问题 {i}"}]
            start = perf_counter()
            if action == "rename":
                assert manager.update_session_title_by_id("s0", f"修改 {i}")
            elif action == "continue":
                assert manager.update_session_by_id(f"s{4500 - i}", messages, system_prompt="")
            elif action == "new":
                manager.save_session(messages, session_id=f"new{i}", project="项目0")
            else:
                tick += 60
            refresh()
            elapsed.append((perf_counter() - start) * 1000)
            sizes.append(sum(len(script.encode()) for script in scripts))
            scripts.clear()
            rows = page._rows_cache[0]
            assert len(rows) == 5000
            if action == "rename":
                assert rows[0]["title"] == f"修改 {i}"
            elif action in ("continue", "new"):
                assert rows[0]["id"] == (f"s{4500 - i}" if action == "continue" else f"new{i}")
        print(f"history {action} median_ms={median(elapsed[2:]):.3f} median_bytes={median(sizes[2:])}")


def test_history_refresh_python_allocations(monkeypatch, tmp_path):
    """单独测量 Python 侧的列表投影和发送缓冲，不计浏览器或原始 5,000 条数据。"""
    web, manager, page, scripts, refresh = _pipeline(monkeypatch, tmp_path)
    owns_trace = not tracemalloc.is_tracing()
    if not owns_trace:
        pytest.skip("已有外部跟踪，不能重置其峰值")
    web._RELATIVE_TIME_CACHE.clear()
    gc.collect()
    tracemalloc.start()
    try:
        refresh()
        scripts.clear()
        gc.collect()
        retained, initial_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        messages = [{"role": "user", "content": "继续", "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}]
        assert manager.update_session_by_id("s4500", messages, system_prompt="")
        refresh()
        assert scripts and page._rows_cache[0][0]["id"] == "s4500"
        _, peak = tracemalloc.get_traced_memory()
        print(f"history bytes retained={retained} initial_peak={initial_peak} continue_extra_peak={peak - retained}")
    finally:
        tracemalloc.stop()


def test_history_refresh_servo(monkeypatch, tmp_path, qtbot):
    """同步刷新至真实网页读取布局结束，排除测试轮询等待。"""
    from PyQt5.QtCore import QEventLoop, QTimer

    from plugins.qt_frontend.widgets.servo_view import servo_host_path
    from tests.plugins.test_history_web_switcher import _reader

    if not servo_host_path():
        pytest.skip("需要本地 Servo 宿主")
    web, manager, _ = _sidebar(monkeypatch, tmp_path)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_runtime_states", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(310, 680)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("state.rows.length === 5000"), timeout=10000)
    for action in ("snapshot", "continue", "new"):
        samples = []
        for i in range(9):
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            values = []

            def done(value):
                values.append(value)
                loop.quit()

            stamp = (datetime.now() + timedelta(seconds=i + 60 * (action == "new"))).strftime("%Y-%m-%d %H:%M:%S")
            messages = [{"role": "user", "timestamp": stamp, "content": f"新问题 {i}"}]
            start = perf_counter()
            if action == "continue":
                sid = f"s{4500 - i}"
                assert manager.update_session_by_id(sid, messages, system_prompt="")
            elif action == "new":
                sid = f"new{i}"
                manager.save_session(messages, session_id=sid, project="项目0")
            else:
                sid = "s0"
                web._mark_rows_changed(page)
            page.refresh()
            page._bridge._flush_events()
            page.view.page().runJavaScript(
                "[state.rows[0].id, state.rows.length, stateRowById.size, host.scrollHeight, state.rev]", done
            )
            if not values:
                timer.start(5000)
                loop.exec_()
            timer.stop()
            samples.append((perf_counter() - start) * 1000)
            assert values and values[0][:3] == [sid, 5000, 5000]
            assert values[0][3] > 680 and values[0][4] == page._ui_rev
        print(f"servo {action} median_ms={median(samples[2:]):.3f} max_ms={max(samples[2:]):.3f}")
    # 按每次四行往返，记录被挪动的仍在视口内的旧节点，验证操作按钮目标和实际行序。
    for direction in (1, -1):
        timings = []
        result = None
        for _ in range(5):
            result = js(
                """(() => {
                const dir = DIRECTION;
                const view = host.querySelector('.viewport');
                const insert = view.insertBefore;
                const start = dir > 0 ? 100 : 260;
                list.scrollToIndex(start);
                let moves = 0, retained = 0, misses = 0;
                view.insertBefore = function(node, next) {
                    if (node.parentNode === view) retained++;
                    moves++;
                    return insert.call(this, node, next);
                };
                const begin = performance.now();
                try {
                    for (let i=1; i<=40; i++) {
                        const index = start + i * dir * 4;
                        list.scrollToIndex(index);
                        const box = host.getBoundingClientRect();
                        const node = document.elementFromPoint(box.left+60, box.top+box.height/2)?.closest('.list-item');
                        if (!node || node._item.id !== list.items[index].id) misses++;
                    }
                } finally {
                    view.insertBefore = insert;
                }
                return [performance.now()-begin, moves, retained, misses];
            })()""".replace("DIRECTION", str(direction))
            )
            assert result[3] == 0
            timings.append(result[0])
        assert result is not None
        print(f"servo scroll {direction} median_ms={median(timings):.3f} moves={result[1]} retained={result[2]}")
