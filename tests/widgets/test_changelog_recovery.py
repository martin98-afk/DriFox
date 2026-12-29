"""欢迎页更新日志的错误恢复和缓存续期。"""

from threading import Event

import pytest
from PyQt5.QtCore import QThread

from plugins.welcome_changelog.ui import _fetcher, _render


def test_stale_releases_stay_readable_and_retry_once(monkeypatch):
    old = {"tag_name": "v1", "body_html": "上次的版本说明"}
    cache = {"releases": [old], "fetched_at": 1, "etag": "old"}
    events = []
    monkeypatch.setattr(_fetcher, "_cache", cache)
    monkeypatch.setattr(_fetcher, "_active_fetcher", None)
    monkeypatch.setattr(_fetcher, "_publish_refresh", lambda: events.append("refresh"))
    monkeypatch.setattr(_fetcher, "_ensure_fetcher", lambda: events.append("request"))
    _fetcher._on_error_main("连接失败")
    html = _render.render_changelog({})
    assert "上次的版本说明" in html and "重新加载" in html
    _fetcher.retry_fetch("retry", {})
    _fetcher.retry_fetch("retry", {})
    assert events == ["refresh", "request", "refresh"]
    _fetcher._on_finished_main([])  # 304
    assert _fetcher.get_cached_releases() == [old]
    assert cache["etag"] == "old"
    assert "重新加载" not in _render.render_changelog({})
    assert events == ["refresh", "request", "refresh", "refresh"]


def test_refresh_same_version_and_empty_list(monkeypatch):
    cache = {"releases": [{"tag_name": "v1", "body_html": "旧说明"}], "last_error": "超时"}
    monkeypatch.setattr(_fetcher, "_cache", cache)
    monkeypatch.setattr(_fetcher, "_active_fetcher", None)
    monkeypatch.setattr(_fetcher, "_publish_refresh", lambda: None)
    calls = []
    monkeypatch.setattr(_fetcher, "start_fetch", lambda: calls.append("request"))
    updated = {"tag_name": "v1", "body_html": "修订版说明"}
    _fetcher._on_finished_main([{"releases": [updated], "etag": "new"}])
    assert "修订版说明" in _render.render_changelog({})
    assert "last_error" not in cache and cache["etag"] == "new"
    _fetcher._on_finished_main([{"releases": []}])
    assert "暂时还没有发布记录" in _render.render_changelog({})
    assert not calls


@pytest.mark.parametrize("status", [200, 304, 429])
def test_refresh_waits_for_worker_exit(monkeypatch, qtbot, qapp, status):
    """网络返回与线程退出之间仍有清理工作，期间不应释放线程或开始下一次请求。"""
    ready, release = Event(), Event()
    requests, refreshes = [], []
    run = _fetcher.ChangelogFetcher.run

    def request(url, **kwargs):
        requests.append(url)
        return {"ok": True, "status": status, "text": '[{"tag_name":"v2"}]'}

    def delay_exit(self):
        run(self)
        ready.set()
        release.wait(5)

    monkeypatch.setattr(_fetcher, "_cache", {"releases": [{"tag_name": "v1"}], "etag": "previous"})
    monkeypatch.setattr(_fetcher, "_caps", lambda cap: request)
    monkeypatch.setattr(_fetcher, "_publish_refresh", lambda: refreshes.append(QThread.currentThread()))
    monkeypatch.setattr(_fetcher.ChangelogFetcher, "run", delay_exit)
    _fetcher.start_fetch()
    worker = _fetcher._active_fetcher
    try:
        qtbot.waitUntil(ready.is_set)
        qapp.processEvents()
        assert _fetcher.get_cached_state()["loading"] and not refreshes
        _fetcher.start_fetch()
        assert _fetcher._active_fetcher is worker and len(requests) == 1
    finally:
        release.set()
        assert worker.wait(2000)
        qapp.processEvents()
    assert refreshes == [qapp.thread()]
    state = _fetcher.get_cached_state()
    assert not state["loading"]
    if status == 429:
        assert state["last_error"] and state["previous"][0]["tag_name"] == "v1"
    else:
        assert state["releases"][0]["tag_name"] == ("v2" if status == 200 else "v1")
