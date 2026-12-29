"""从真实历史索引写入到侧栏脚本交付，分开测量主线程耗时和发送量。"""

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
    manager._persist_session = lambda _: None
    manager._schedule_save = lambda _: None
    page = _make_page(web)
    page.context = {"embedded": True}
    page._project_names = lambda: []
    page._data = lambda: web.HistoryPage._data(page)
    api = {"session.history": {"list": lambda p, merge: manager.get_history_list(p, merge_team=merge)}}
    monkeypatch.setattr(web, "_api", api.get)
    return web, manager, page


def test_history_refresh_pipeline(monkeypatch, tmp_path):
    bridge_type = import_module("plugins.history-manager.ui.webui.bridge").WebUIBridge
    web, manager, page = _sidebar(monkeypatch, tmp_path)
    scripts = []
    bridge = SimpleNamespace(_ready=True, _queue={}, _flush=SimpleNamespace(start=lambda: None), _page=page)
    page.view = object()
    page.run_js = scripts.append
    page.emit = lambda *args: bridge_type.emit(bridge, *args)
    tick = time()
    monkeypatch.setattr(web, "time", SimpleNamespace(time=lambda: tick))

    def refresh():
        web.HistoryPage.refresh(page)
        bridge_type._flush_events(bridge)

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
