"""欢迎页更新日志的错误恢复和缓存续期。"""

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
