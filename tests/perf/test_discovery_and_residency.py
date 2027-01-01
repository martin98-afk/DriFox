"""离屏测量候选目录之间的派发机会、卡片改写常驻量和大量在途会话的访问成本。"""

import sys
from statistics import median
from time import perf_counter
from timeit import repeat

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager
from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message
from plugins.storage_backend.utils.history_manager import HistoryManager
from tests.utils.test_history_manager import _FakeSessionStore
from tests.plugins.test_plugin_discovery_cache import _Env, _make_plugin, _make_pm

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("warm,count", [(False, 120), (True, 360)])
def test_discovery_slices(tmp_path, monkeypatch, warm, count):
    env = _Env(tmp_path)
    for i in range(count):
        _make_plugin(env.system, f"sample-{i:03d}")

    def manager():
        pm = _make_pm(env, monkeypatch)
        pm._safe_mode = False
        monkeypatch.setattr(pm, "_prepare_mcp_imports", lambda: None)
        monkeypatch.setattr(pm, "_schedule_preload_plugin_tools", lambda: None)
        return pm

    if warm:
        manager().initialize(env.data)
    results = {False: [], True: []}
    for _ in range(5):
        for desktop, spans in results.items():
            pm = manager()
            if warm:
                monkeypatch.setattr(pm, "_scan_one_plugin_dir", lambda *a, **k: pytest.fail("未命中发现缓存"))
            else:
                path = env.data / f"{desktop}-{len(spans)}.json"
                monkeypatch.setattr(pm, "_discovery_cache_path", lambda path=path: path)
            current = []
            start = perf_counter()
            if desktop:
                for _ in pm.initialize_steps(env.data):
                    elapsed = perf_counter() - start
                    if elapsed >= 0.006:
                        current.append(elapsed)
                        start = perf_counter()
            else:
                pm.initialize(env.data)
            current.append(perf_counter() - start)
            spans.append(max(current) * 1000)
            assert len(pm._plugins) == count
    print(
        f"{count} plugins, warm={warm}, median max slice {median(results[False]):.2f} -> {median(results[True]):.2f} ms"
    )


def test_completed_html_residency():
    class KeepHistory(BlockCache):
        def retain_rendered(self, rendered):
            pass

    ctx = RenderCtx()
    before, after = KeepHistory(), BlockCache()
    for i in range(100):
        blocks = [{"type": "text", "text": "中文🦊" + "x" * 50_000 + str(i)}]
        assert render_message(blocks, ctx, cache=before) == render_message(blocks, ctx, cache=after)

    def payload(cache):
        return sum(sys.getsizeof(item.html) for item in cache._items.values())

    print(f"100 revisions, cached HTML {payload(before):,} -> {payload(after):,} B")
    assert len(before) == 100 and len(after) == 1
    assert payload(after) * 90 < payload(before)


def test_pinned_session_access():
    manager = SessionManager(max_cached=32)
    manager.sessions = [ChatSession() for _ in range(512)]
    manager.current_index = 0
    manager._last_access = {session.session_id: 0.0 for session in manager.sessions}
    manager.set_pin_predicate(lambda sid: True)
    manager._evict_if_needed()
    assert len(manager.sessions) == 512
    samples = repeat(manager.get_current_session, number=100, repeat=9)
    print(f"512 pinned sessions, current session lookup {median(samples) * 10000:.3f} us")


def test_bulk_session_release(monkeypatch):
    history = HistoryManager.__new__(HistoryManager)
    history._use_sqlite = True
    history._session_store = _FakeSessionStore([])
    monkeypatch.setattr(history, "_ensure_history_loaded", lambda: None)
    history._pending_save_session_id = None
    archived = [{"session_id": str(i), "messages": []} for i in range(10_000)]
    results = {False: [], True: []}
    for _ in range(7):
        for batch, samples in results.items():
            manager = SessionManager(max_cached=32)
            manager.sessions = [ChatSession() for _ in range(64)]
            manager.current_index = 20
            manager._last_access = {s.session_id: float(i) for i, s in enumerate(manager.sessions)}
            active = [{"session_id": s.session_id, "messages": ["消息"], "preview": "消息"} for s in manager.sessions]
            history._history_sessions = active + archived
            if batch:
                manager.set_history_release(history.release_messages_except)
            else:

                def release_one(_sid, sm=manager) -> None:
                    history.release_messages_except({s.session_id for s in sm.sessions})

                manager.set_on_evict(release_one)
            start = perf_counter()
            manager._evict_if_needed()
            samples.append((perf_counter() - start) * 1000)
            assert len(manager.sessions) == 32
            assert {row["session_id"] for row in active if row["messages"]} == {s.session_id for s in manager.sessions}
    print(f"32 evictions, 10k history rows, median {median(results[False]):.3f} -> {median(results[True]):.3f} ms")
