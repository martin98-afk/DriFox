# -*- coding: utf-8 -*-
"""回归测试：欢迎卡片会话列表不做进入动画

历史（2026-08-24）：其他标签页对话完成 → `_notify_history_data_changed(broadcast=True)`
跨窗口广播 → 本窗口软更新 `refresh_welcome_data()` → `set_content` 整体重设 innerHTML
→ 所有 `.session-item` 重新插入 DOM → CSS `session-item-in` 进入动画重播。当时的修法是
软刷新时内联 `animation:none` 压掉重播，首次进入仍播 stagger fade-in。

现状（2026-11-29）：用户认为逐条错峰淡入本身就是干扰，动画整体摘除——CSS keyframes
与逐条 `animation-delay` 内联全部删除，渲染函数不再有 `suppress_anim` 开关。
本文件锁定「插入即定态」，防止动画被重新引入。
"""

import pytest

from app.widgets.message_card import _render_sessions_body, _render_welcome_body

_S1 = {"title": "会话一", "session_id": "id-1", "last_time": "刚刚", "message_count": 3}
_S2 = {"title": "会话二", "session_id": "id-2", "last_time": "昨天", "message_count": 10}

def _count_session_items(html: str) -> int:
    return html.count('data-type="session"')

def test_render_sessions_body_has_no_enter_anim():
    """首次渲染同样不写动画延迟（进入动画已整体摘除）。"""
    html = _render_sessions_body([_S1], [_S2])
    assert _count_session_items(html) == 2
    assert "animation-delay" not in html, "会话项不应再有 stagger 延迟"
    assert "animation:" not in html, "会话项不应再带任何 animation 内联"

def test_render_sessions_body_has_no_style_attr():
    """会话项根节点不带 style（原动画内联已删干净）。"""
    html = _render_sessions_body([_S1], [_S2])
    assert 'data-action="session" style=' not in html

def test_suppress_anim_param_removed():
    """渲染入口不再提供 suppress_anim 开关——动画已无，无需抑制。"""
    with pytest.raises(TypeError):
        _render_sessions_body([_S1], [_S2], suppress_anim=True)
    with pytest.raises(TypeError):
        _render_welcome_body("sessions", [_S1], [_S2], suppress_anim=True)

def test_render_sessions_body_empty_no_crash():
    html = _render_sessions_body([], [])
    assert "welcome-empty" in html

def test_render_welcome_body_keeps_click_chain():
    """点击链（data-type/session-id）必须保留。"""
    html = _render_welcome_body("sessions", [_S1], [_S2])
    assert 'data-type="session"' in html
    assert 'data-session-id="id-1"' in html

def test_render_sessions_body_wraps_root_anchor():
    """sessions body 必须包 #welcome-sessions-root 根锚点（空态同样包）。"""
    html = _render_sessions_body([_S1], [_S2])
    assert 'id="welcome-sessions-root"' in html, "有内容态应包根锚点供增量替换定位"
    empty = _render_sessions_body([], [])
    assert 'id="welcome-sessions-root"' in empty, "空态也应包根锚点"

class _FakePage:
    def __init__(self):
        self.calls = []

    def runJavaScript(self, js):
        self.calls.append(js)

class _FakeViewer:
    def __init__(self, visible=True, js_ready=True, with_page=True):
        self._visible = visible
        self._is_js_ready = js_ready
        self.page_obj = _FakePage() if with_page else None

    def isVisible(self):
        return self._visible

    def page(self):
        return self.page_obj

def _make_card(viewer, lazy_rendered=True):
    from app.widgets import message_card as mc

    card = mc.MessageCard.__new__(mc.MessageCard)
    card._welcome_mode = "sessions"
    card._welcome_recent = []
    card._welcome_top = []
    card._get_welcome_window_context = lambda: {}
    if viewer is not None:
        card.viewer = viewer
    card._lazy_rendered = lazy_rendered
    return card

def test_refresh_welcome_data_prefers_incremental(monkeypatch):
    """可见且 JS 就绪的窗口软刷新走增量替换，不落整页渲染。"""
    from app.widgets import message_card as mc

    viewer = _FakeViewer(visible=True, js_ready=True)
    card = _make_card(viewer)

    def _boom(body_html):
        raise AssertionError("增量路径生效时不应回退整页渲染")

    card._render_welcome_with_body = _boom
    monkeypatch.setattr(
        mc,
        "_render_welcome_body",
        lambda mode, recent, top, window_context=None: "<div>x</div>",
    )
    mc.MessageCard.refresh_welcome_data(card, [_S1], [_S2])
    assert len(viewer.page_obj.calls) == 1, "应恰好发出一次增量替换 JS"
    js = viewer.page_obj.calls[0]
    assert "welcome-sessions-root" in js and "innerHTML" in js
    assert "<div>x</div>" in js

def test_incremental_refresh_falls_back_when_viewer_not_ready():
    """viewer 缺失 / 懒渲染未完成 / JS 未就绪 / 不可见 → 回退整页（返回 False）。"""
    from app.widgets import message_card as mc

    # 无 viewer 属性（__new__ 绕过 __init__ 的 stub 场景）
    assert mc.MessageCard._refresh_welcome_body_incremental(_make_card(None), "<div>x</div>") is False
    # 懒渲染未完成
    assert (
        mc.MessageCard._refresh_welcome_body_incremental(
            _make_card(_FakeViewer(visible=True, js_ready=True), lazy_rendered=False), "<div>x</div>"
        )
        is False
    )
    # JS 未就绪
    assert (
        mc.MessageCard._refresh_welcome_body_incremental(_FakeViewerCase.js_not_ready_card(), "<div>x</div>") is False
    )
    # 窗口不可见（后台 tab，切回时整页补渲拿新数据）
    assert mc.MessageCard._refresh_welcome_body_incremental(_FakeViewerCase.hidden_card(), "<div>x</div>") is False

class _FakeViewerCase:
    @staticmethod
    def js_not_ready_card():
        return _make_card(_FakeViewer(visible=True, js_ready=False))

    @staticmethod
    def hidden_card():
        return _make_card(_FakeViewer(visible=False, js_ready=True))
