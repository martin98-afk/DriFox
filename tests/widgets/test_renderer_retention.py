"""窗口压力回收、工具缓存预算和重复归还的边界。"""

import sys
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from importlib import import_module
from threading import Event
from types import SimpleNamespace
from weakref import ref

import orjson
import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils import memory_governor as governor
from plugins.qt_frontend.utils.render_cache import render_cache
from plugins.qt_frontend.widgets import _bounded_caches as caches
from plugins.qt_frontend.widgets import webview_pool


def test_pressure_finds_settled_batches_after_unsettled_tail():
    cards: list[list[int] | None] = [[i] for i in range(60)]
    stalled = governor._MAX_PRESSURE_BATCHES
    removed = []

    def unload(index):
        if index >= stalled:
            removed.append(index)
            cards[index] = None

    host = SimpleNamespace(
        _batch_cards=cards,
        _resolve_viewport_range=lambda: (59, 59),
        _batch_distance=lambda i, vp: max(0, vp[0] - i - 1),
        _batch_must_stay_loaded=lambda i: i == stalled,
        _unload_batch=unload,
    )
    assert governor._gate_soft_unload(host, True) == stalled
    assert removed == list(range(stalled + 1, 2 * stalled + 1))


@pytest.mark.parametrize(("active", "gap"), [(True, 4), (False, 2)])
@pytest.mark.parametrize("viewport", [(0, 0), (13, 16), (40, 40), (-2, -1), (50, 50)])
def test_pressure_keeps_original_distance_order_and_guards(active, gap, viewport):
    cards = [None if i % 4 == 2 else [i] for i in range(41)]
    removed = []

    def distance(i, vp):
        return max(0, vp[0] - i - 1, i - vp[1] - 1)

    def unload(i):
        removed.append(i)
        cards[i] = None

    host = SimpleNamespace(
        _batch_cards=cards,
        _resolve_viewport_range=lambda: viewport,
        _batch_distance=distance,
        _batch_must_stay_loaded=lambda i: i % 7 == 0,
        _unload_batch=unload,
    )
    candidates = [(distance(i, viewport), i) for i, batch in enumerate(cards) if batch and i % 7]
    expected = [i for dist, i in sorted(candidates, reverse=True) if dist >= gap][: governor._MAX_PRESSURE_BATCHES]
    assert governor._gate_soft_unload(host, active) == len(expected)
    assert removed == expected


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 10**400], ids=["nan", "inf", "overflow"])
def test_invalid_pixel_ratios_leave_quota_unchanged(bad):
    assert governor.effective_render_quota(12, bad) == 12


class _Page(QWidget):
    def page(self):
        return self

    def reset_for_reuse(self):
        pass


@pytest.fixture
def pool(qapp, monkeypatch):
    monkeypatch.setattr(webview_pool, "_ENABLED", True)
    monkeypatch.setattr(webview_pool, "_STATS_LOG_ENABLED", False)
    pool = webview_pool.WebViewPool()
    yield pool
    pool.clear()


def test_duplicate_return_cannot_lend_one_page_twice(pool):
    page = _Page()
    assert pool.release(page)
    assert pool.release(page, light=True)
    assert pool.stats["release"] == 1
    assert pool.acquire() is page
    assert pool.acquire(light=True) is None
    assert not pool._idle_gc_timer.isActive()
    # 插件视图自行 reset_for_reuse 后也可能有时间戳，此时仍处于借出状态。
    page._pool_idle_since = 1.0
    assert pool.release(page, kind="plugin")
    assert pool.acquire(kind="plugin") is page


@pytest.mark.parametrize("retirement", ["closed", "deleted"])
def test_retired_page_never_lent(pool, retirement):
    old = _Page()
    assert pool.release(old)
    if retirement == "closed":
        old._closed = True
    else:
        sip.delete(old)
    assert not pool.can_reuse_chat(None)
    assert pool.acquire() is None
    assert not pool._idle_gc_timer.isActive()
    assert pool.stats["evicted"] == 1


def test_empty_bucket_probes_do_not_retain_plugin_keys(pool):
    for i in range(100):
        assert pool.size(kind=str(i)) == 0
        assert pool.acquire(kind=str(i)) is None
    assert not pool._idle


def test_tool_cache_all_writes_obey_budget(monkeypatch):
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_ENTRIES", 3)
    cache = caches._BoundedToolMdCache({str(i): str(i) for i in range(6)})
    assert list(cache) == ["3", "4", "5"]
    cache.update(a="1", b="2")
    cache.setdefault("c", "3")
    assert list(cache) == ["a", "b", "c"]
    cache |= {"d": "4"}
    assert list(cache) == ["b", "c", "d"]
    cache.update(c="🦊" * (caches._MAX_TOOL_MD_BYTES // 4))
    assert list(cache) == ["b", "d"]


def test_tool_cache_frees_budget_after_each_mutation(monkeypatch):
    cache = caches._BoundedToolMdCache()
    wide = "🦊" * 100
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", 2 * (sys.getsizeof("a") + sys.getsizeof(wide)))
    for key in "abcd":
        cache[key] = wide
    assert list(cache) == ["c", "d"]
    cache.pop("c")
    caches.remember_tool_markdown(cache, "e", wide)
    assert list(cache) == ["d", "e"]
    del cache["d"]
    caches.remember_tool_markdown(cache, "f", wide)
    assert list(cache) == ["e", "f"]
    assert cache.popitem() == ("f", wide)
    caches.remember_tool_markdown(cache, "g", wide)
    assert list(cache) == ["e", "g"]
    cache.clear()
    caches.remember_tool_markdown(cache, "h", wide)
    caches.remember_tool_markdown(cache, "i", wide)
    assert list(cache) == ["h", "i"]


def test_zero_capacity_lru_does_not_store_or_raise():
    cache = caches._BoundedLRUCache(0)
    cache["unused"] = object()
    assert not cache


@pytest.mark.parametrize("clone", [copy, deepcopy])
def test_cloned_tool_cache_keeps_available_budget(monkeypatch, clone):
    item_bytes = sys.getsizeof("a") + sys.getsizeof("b")
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", 2 * item_bytes)
    original = caches._BoundedToolMdCache()
    original["a"] = "b"
    cache = clone(original)
    caches.remember_tool_markdown(cache, "c", "d")
    assert cache == {"a": "b", "c": "d"}


def test_cleaner_releases_renderer_and_estimator_caches(qapp):
    from plugins.foundation.infra import token_estimator
    from plugins.qt_frontend.widgets import card_render_core as core
    from plugins.qt_frontend.widgets import render_helpers

    scanner = import_module("plugins.system-cleaner.ui.scanner")
    core._render_inline_tail("**缓存清理**")
    token_estimator._estimate_tokens_cached(123, 456, "cache-probe")
    render_helpers._QRC_ICON_EXISTS_CACHE["cache-probe"] = True
    assert core._render_inline_tail.cache_info().currsize
    assert token_estimator._estimate_tokens_cached.cache_info().currsize
    try:
        scanner._release_memory_light()
        assert not core._render_inline_tail.cache_info().currsize
        assert not token_estimator._estimate_tokens_cached.cache_info().currsize
        assert "cache-probe" not in render_helpers._QRC_ICON_EXISTS_CACHE
    finally:
        governor._cleanup_global_lru_caches()


def test_purge_without_frontend_still_clears_tokens(monkeypatch):
    from plugins.foundation import dependencies
    from plugins.foundation.capabilities.ui_core import _cache_purge
    from plugins.foundation.infra import token_estimator

    monkeypatch.setattr(dependencies, "appearance", None)
    token_estimator._estimate_tokens_cached(111, 222, "cache-probe")
    assert _cache_purge(None)()
    assert not token_estimator._estimate_tokens_cached.cache_info().currsize


def test_retired_pool_does_not_leave_app_timer_running(qapp, monkeypatch):
    monkeypatch.setattr(webview_pool, "_STATS_LOG_ENABLED", True)
    pool = webview_pool.WebViewPool()
    pool._ensure_stats_timer()
    assert pool._stats_timer is not None and pool._stats_timer.isActive()
    timer = ref(pool._stats_timer)
    del pool
    remaining = timer()
    assert remaining is None or sip.isdeleted(remaining) or not remaining.isActive()


def test_expiring_pages_drops_empty_buckets(pool):
    for i in range(10):
        page = _Page()
        assert pool.release(page, kind=str(i))
        page._pool_idle_since = 0
    pool._idle_gc()
    assert not pool._idle


@pytest.mark.parametrize("operation", ["clear", "evict", "hash"])
def test_slow_formatter_does_not_block_independent_rendering(operation):
    blocked, resume = Event(), Event()

    class Formatter:
        def __hash__(self):
            if operation == "hash":
                blocked.set()
                resume.wait(10)
            return 7

        def __del__(self):
            if operation != "hash":
                blocked.set()
                resume.wait(10)

    @render_cache(maxsize=1, max_bytes=4096)
    def render(text, formatter=None):
        return text.upper()

    with ThreadPoolExecutor(max_workers=2) as workers:
        if operation == "hash":
            render("ready")
            pending = workers.submit(render, "old", Formatter())
        else:
            render("old", Formatter())
            pending = workers.submit(render.cache_clear if operation == "clear" else lambda: render("ready"))
        try:
            assert blocked.wait(5)
            assert workers.submit(render, "ready").result(timeout=2) == "READY"
        finally:
            resume.set()
        pending.result(timeout=5)
    assert render.cache_info().currsize == 1


def test_negative_render_capacity_disables_cache():
    @render_cache(maxsize=-1, max_bytes=1024)
    def render(text):
        return text.upper()

    assert render("test") == "TEST"
    assert render.cache_info().currsize == 0


def test_tool_cache_rechecks_unicode_growth_after_serialization(monkeypatch):
    entries = {"a": "🦊" * 100, "b": "b" * 100, "c": "c" * 100}

    def size(mapping):
        return sum(sys.getsizeof(k) + sys.getsizeof(v) for k, v in mapping.items())

    budget = size(entries)
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", budget)
    cache = caches._BoundedToolMdCache()
    cache["a"] = entries["a"]
    cache["b"] = entries["b"]
    orjson.dumps(cache["a"])
    cache["c"] = entries["c"]
    assert cache["c"] == entries["c"]
    assert size(cache) <= budget


def test_unicode_replacement_accounts_for_the_stored_key(monkeypatch):
    # dict 对相等键更新时保留原键，而原键可能已缓存 UTF-8 字节。
    key = "🦊" * 30
    replacement = key.encode().decode()
    text = "x" * 300
    budget = sys.getsizeof(replacement) + sys.getsizeof(text)
    monkeypatch.setattr(caches, "_MAX_TOOL_MD_BYTES", budget)
    cache = caches._BoundedToolMdCache({key: "x"})
    orjson.dumps(key)
    cache[replacement] = text
    assert sum(sys.getsizeof(k) + sys.getsizeof(v) for k, v in cache.items()) <= budget


@pytest.mark.parametrize("capacity", [2, 128])
def test_lru_copy_preserves_capacity_and_order(capacity):
    cache = caches._BoundedLRUCache(capacity)
    for i in range(capacity):
        cache[i] = i
    cache.get(0)
    clone = cache.copy()
    assert list(clone) == list(cache)
    clone[capacity] = capacity
    assert len(clone) == capacity and 1 not in clone and 1 in cache


def test_reentrant_and_failed_returns_are_retryable(pool):
    page = _Page()
    attempts = []

    def reset():
        attempts.append(None)
        if len(attempts) == 1:
            raise RuntimeError("reset failed")
        if len(attempts) == 2:
            assert pool.release(page, light=True)

    page.reset_for_reuse = reset
    assert not pool.release(page)
    assert pool.release(page)
    assert len(attempts) == 2 and pool.size() == 1 and pool.size(light=True) == 0
    assert pool.acquire() is page
