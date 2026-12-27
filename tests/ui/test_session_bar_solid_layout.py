# -*- coding: utf-8 -*-
"""会话标题条实心化后的布局契约（真实主窗）。

旧版标题条是两层独立顶层窗（渐变 backdrop + 透明 surface），靠遮罩与
WebEngine 表面持有浮在滚动视口上，验证手段是抓桌面合成像素。
改成布局内普通控件后，只需锁住两条：

- 紧贴滚动区上方，与视口不重叠（网页内容不可能盖住标题）；
- 窗口 resize 时跟随布局（不存在浮层跟帧延迟）。
"""

import pytest

from plugins.qt_frontend.widgets.modules.title_bar_module import SessionBar


@pytest.mark.ui
def test_session_bar_is_layout_row_above_viewport(ui_session, qtbot):
    window = ui_session
    tm = window.window()
    header = window._session_bar
    assert isinstance(header, SessionBar)
    qtbot.waitUntil(lambda: header.isVisible(), timeout=10000)

    layout = window.layout()
    scroll = window.chat_scroll_area
    top_cards = window._top_card_container
    assert header.parentWidget() is window
    # 标题行钉在对话页最顶，TOP 卡片容器与滚动区都排在它下方
    assert layout.indexOf(header) == layout.indexOf(top_cards) - 1
    assert layout.indexOf(scroll) == layout.indexOf(top_cards) + 1
    assert header.geometry().bottom() < scroll.geometry().top()
    viewport_rect = scroll.viewport().geometry().translated(scroll.pos())
    assert not header.geometry().intersects(viewport_rect)

    # 会话页 chatFrame 顶边距归零：标题行要贴住面板顶部，图标中线才与右上
    # 窗口按钮同带（18~19）。标题条一行高与 sizeHint 一致，右端恒让开按钮组。
    bar = tm.titleBar
    frame = tm._chat_frame
    assert frame.layout().contentsMargins().top() == 0
    assert header.height() == header.sizeHint().height()
    if not bar._is_mac:
        assert header.title_row.layout().contentsMargins().right() > 0


@pytest.mark.ui
def test_session_bar_follows_window_resize(ui_session, qtbot):
    window = ui_session
    tm = window.window()
    header = window._session_bar
    scroll = window.chat_scroll_area
    qtbot.waitUntil(lambda: header.isVisible(), timeout=10000)

    tm.resize(tm.width() + 160, tm.height())
    qtbot.waitUntil(
        lambda: header.width() == scroll.width() and header.geometry().left() == scroll.geometry().left(),
        timeout=5000,
    )
    assert header.geometry().bottom() < scroll.geometry().top()
