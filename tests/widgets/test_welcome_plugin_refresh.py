# -*- coding: utf-8 -*-
"""欢迎卡片插件 tab 增量刷新（防整页重建闪动）。

口径：插件 tab 的数据刷新（切助手 / 开关 / 采集完成）只替换
``#welcome-plugin-root`` 的 innerHTML，问候语与 tab 栏原地保留；viewer
未就绪、不可见或非插件 tab 时回退整页渲染。
"""

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import plugins.qt_frontend.widgets.message_card as mc


class _FakePage:
    def __init__(self):
        self.scripts = []

    def runJavaScript(self, script):
        self.scripts.append(script)


class _FakeViewer:
    def __init__(self, visible=True, ready=True):
        self._visible = visible
        self._is_js_ready = ready
        self._page = _FakePage()

    def isVisible(self):  # noqa: N802 - 模拟 QWidget 接口
        return self._visible

    def page(self):
        return self._page


def _card(viewer):
    return SimpleNamespace(
        viewer=viewer,
        _lazy_rendered=True,
        _get_welcome_window_context=lambda: {},
    )


def test_plugin_body_is_wrapped_with_anchor(monkeypatch):
    monkeypatch.setattr(mc, "_render_plugin_tab_html", lambda mode, ctx=None: '<div class="ah2">X</div>')
    body = mc._render_welcome_body("assistants", [], [], {})
    assert body.startswith('<div id="welcome-plugin-root">')
    assert '<div class="ah2">X</div>' in body


def test_incremental_refresh_swaps_anchor_only(monkeypatch):
    monkeypatch.setattr(mc, "_render_plugin_tab_html", lambda mode, ctx=None: '<div class="ah2">NEW</div>')
    viewer = _FakeViewer()
    ok = mc.MessageCard._refresh_welcome_plugin_incremental(_card(viewer), "assistants")
    assert ok is True
    assert len(viewer._page.scripts) == 1
    js = viewer._page.scripts[0]
    assert "welcome-plugin-root" in js
    assert "NEW" in js
    assert "minHeight" not in js
    assert "innerHTML" in js





def test_fallback_when_not_refreshable(monkeypatch):
    monkeypatch.setattr(mc, "_render_plugin_tab_html", lambda mode, ctx=None: "<div>x</div>")
    assert mc.MessageCard._refresh_welcome_plugin_incremental(_card(_FakeViewer(visible=False)), "assistants") is False
    assert mc.MessageCard._refresh_welcome_plugin_incremental(_card(_FakeViewer(ready=False)), "assistants") is False

    monkeypatch.setattr(mc, "_render_plugin_tab_html", lambda mode, ctx=None: None)
    assert mc.MessageCard._refresh_welcome_plugin_incremental(_card(_FakeViewer()), "sessions") is False
