"""页面模板淘汰与插件资源热替换回归。"""

import os
from collections import OrderedDict

from plugins.qt_frontend.widgets.render.web_skeleton import WebSkeleton, cache_skeleton, navigation_html


def test_template_budget_keeps_active_fallback():
    html = '<div id="content-placeholder"></div><script>window.message = "你好";</script>'
    pages = [WebSkeleton(html) for _ in range(3)]
    cache = OrderedDict()
    budget = sum(p.payload_bytes for p in pages[:2])
    for i in range(2):
        cache_skeleton(cache, (i,), pages[i], 48, budget)
    cache.move_to_end((0,))
    cache_skeleton(cache, (2,), pages[2], 48, budget)
    assert list(cache) == [(0,), (2,)]
    assert pages[1].inline_html == html
    large = WebSkeleton(html.replace("你好", "好" * budget))
    cache_skeleton(cache, (3,), large, 48, budget)
    assert list(cache) == [(0,), (2,)]
    cache_skeleton(cache, (4,), pages[1], 1, budget)
    assert list(cache) == [(4,)]


def test_fence_metadata_is_fresh(tmp_path, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.card_viewers import _fence_assets_for_skeleton

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    registry._plugin_paths["test"] = str(tmp_path)
    registry.register_fence_renderer("test", "chart", lambda c, ctx: "", assets={"js": "r.js"})
    path = tmp_path / "r.js"
    path.touch()
    initial = _fence_assets_for_skeleton()
    assert initial[2] == (("chart", "js", str(path), int(path.stat().st_mtime)),)
    stamp = path.stat().st_mtime + 10
    os.utime(path, (stamp, stamp))
    updated = _fence_assets_for_skeleton()
    assert initial[:2] == updated[:2]
    assert initial[2] != updated[2]
    path.write_bytes(b"123")
    monkeypatch.setattr(registry, "FENCE_ASSET_MAX_BYTES", 2)
    assert not _fence_assets_for_skeleton()[2]
    path.unlink()
    path.mkdir()
    assert not _fence_assets_for_skeleton()[2]


def test_navigation_reuses_encoded_page_but_never_the_previous_script():
    head = '<!doctype html><html lang="中文"><HeAD data-label="🦊">'
    script = 'console.log("多语言🦊");\n' * 4000
    original = head + '<title>标题</title></head><body><div id="content-placeholder"></div>'
    original += f"<script>{script}</script></body></html>"
    doc = WebSkeleton(original)
    assert doc.payload_bytes < len(script.encode()) // 2
    for marker in ("一", "二"):
        bootstrap = f'<base href="file:///"><script>window.token="{marker}"</script>'
        expected = doc.page_html.replace(head, head + bootstrap, 1)
        assert navigation_html(doc, bootstrap) == expected.encode()
        assert navigation_html(doc.page_html, bootstrap) == expected.encode()
    # 浏览器无法读取外部文件后必须能逐字符恢复完整的内联脚本。
    doc._directory.cleanup()
    assert doc.inline_html == original


def test_navigation_without_head_keeps_doctype_and_html_attributes():
    prefix = ' \n<!doctype HTML>  <html lang="zh">\n'
    body = '<div id="content-placeholder"></div><script>window.ready=true;</script>'
    doc = WebSkeleton(prefix + body)
    assert navigation_html(doc, "脚本") == doc.page_html.replace(prefix, prefix + "<head>脚本</head>").encode()
    assert doc.inline_html == prefix + body
