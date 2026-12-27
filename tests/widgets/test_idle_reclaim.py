def test_pool_clear_disposes_idle_views_in_both_buckets(monkeypatch):
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    pool = WebViewPool.get_instance()
    pool.clear()
    first, second = object(), object()
    pool._bucket("chat", False).append(first)
    pool._bucket("chat", True).append(second)
    disposed = []
    monkeypatch.setattr(pool, "_safe_delete", disposed.append)
    pool.clear()
    assert set(disposed) == {first, second}
    assert not any(pool._idle.values())
