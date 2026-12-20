"""临时：欢迎页 Qt 页签/空态/消失 + 简洁模式分组与工具框展开验证。"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.ui


def _js(view, expr: str, qtbot) -> str:
    box: dict = {}
    view.runJavaScript(expr, lambda value: box.setdefault("v", value))
    qtbot.waitUntil(lambda: "v" in box, timeout=8000)
    return str(box.get("v", ""))


@pytest.mark.ui
def test_welcome_qt_tabs_empty_style_and_disappear(ui_app, qtbot, monkeypatch):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    tm.resize(1280, 820)
    tm.set_workbench_visible(False, animate=False)
    qtbot.wait(200)

    registry = UIPluginRegistry.get_instance()
    owner = "test-welcome-tmp"
    registry.register_welcome_tab(owner, "long-page", "长页", lambda ctx: "<p>插件正文</p>")
    monkeypatch.setattr(mw, "_collect_welcome_sessions", lambda: ([], []))
    try:
        mw._create_new_session()
        mw._invalidate_welcome_card()
        mw._show_initial_welcome()
        card = mw._welcome_card_cache[mw._window_id]
        html = card._welcome_html or ""
        assert "welcome-empty-root" in html
        assert "welcome-empty-title" in html
        assert 'data-action="welcome_mode"' not in html
        bar = mw._welcome_tabs_bar
        assert bar is not None and bar.isVisible()
        assert "long-page" in bar._ids

        # 开始对话：欢迎卡必须从单页 store 消失，页签条隐藏，迟到欢迎渲染不得补回
        mw._append_user_message("你好", scroll=False)
        view = mw._transcript_view
        assert not any(
            c.role == "welcome" for store in view._stores.values() for c in store.cards()
        )
        assert not bar.isVisible()
        mw._show_initial_welcome()
        assert not any(
            c.role == "welcome" for store in view._stores.values() for c in store.cards()
        )
    finally:
        registry.unload_plugin(owner)


@pytest.mark.ui
def test_compact_grouping_and_tool_expand(ui_app, qtbot, monkeypatch):
    from app.plugins.contracts import message_layout
    from app.plugins.contracts.message_layout import OutputMode

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    tm.resize(1280, 820)
    tm.set_workbench_visible(False, animate=False)
    qtbot.wait(200)

    def grouped_runs(kinds, *, streaming):
        start = None
        for index, kind in enumerate(kinds):
            if kind in ("reasoning", "tool"):
                if start is None:
                    start = index
            elif kind != "blank" and start is not None:
                yield start, index, False
                start = None
        if start is not None:
            yield start, len(kinds), streaming

    compact = OutputMode("compact", "简洁", "x", groups=grouped_runs)
    monkeypatch.setattr(message_layout, "selected_mode", lambda: compact)

    session = mw.session_manager.get_current_session()
    session.messages = [{"role": "user", "content": "查一下 README"}]
    mw._display_current_session()
    view = mw._transcript_view
    qtbot.waitUntil(lambda: view._page_ready, timeout=30000)
    view.refresh_all_cards()
    qtbot.wait(300)

    card = mw._append_assistant_message(scroll=False)
    mw._current_assistant_card = card
    mw._on_stream_started()
    mw._on_thinking_started()
    mw._on_reasoning_content_received("先读取 README。")
    mw._on_tool_args_updated("t1", "bash", {"command": "cat README.md"})
    mw._on_tool_call_started("t1", "bash", {"command": "cat README.md"})
    mw._on_tool_result_received(
        "t1", "bash", {"command": "cat README.md"}, {"success": True, "content": "# DriFox\n详细说明内容"}
    )
    mw._on_content_received("README 说明了启动方式。")
    qtbot.wait(600)

    stats = _js(
        view,
        "JSON.stringify({groups:document.querySelectorAll('.tsession.is-active .dfx-group-button').length,"
        "panels:document.querySelectorAll('.tsession.is-active .dfx-group-body').length,"
        "tools:document.querySelectorAll('.tsession.is-active .tool-block').length,"
        "compact:document.documentElement.classList.contains('compact-reading'),"
        "grouped:document.body.classList.contains('dfx-grouped'),"
        "hidden:document.querySelectorAll('.tsession.is-active .dfx-group-body[data-group-hidden]').length})",
        qtbot,
    )
    print("COMPACT_STATS", stats)
    data = json.loads(stats)
    assert data["groups"] >= 1 and data["panels"] >= 1 and data["tools"] >= 1
    assert data["compact"] and data["grouped"]

    # 点击工具完成框摘要：应展开 body（高度 > 0）
    before = _js(
        view,
        "JSON.stringify((function(){var b=document.querySelector('.tsession.is-active .tool-block.cm-collapsible');"
        "if(!b)return null;var body=b.querySelector('.cm-collapsible__body');"
        "return {exp:b.getAttribute('data-expanded'),h:body?body.getBoundingClientRect().height:0};})())",
        qtbot,
    )
    print("TOOL_BEFORE", before)
    _js(
        view,
        "(function(){var s=document.querySelector('.tsession.is-active .tool-block .cm-collapsible__summary');"
        "if(s)s.click();return 1;})()",
        qtbot,
    )
    qtbot.wait(400)
    after = _js(
        view,
        "JSON.stringify((function(){var b=document.querySelector('.tsession.is-active .tool-block.cm-collapsible');"
        "if(!b)return null;var body=b.querySelector('.cm-collapsible__body');"
        "return {exp:b.getAttribute('data-expanded'),h:body?body.getBoundingClientRect().height:0};})())",
        qtbot,
    )
    print("TOOL_AFTER", after)
    after_data = json.loads(after)
    assert after_data["exp"] == "true"
    assert after_data["h"] > 0

    # 点击分组标题：应切换 data-group-hidden
    _js(
        view,
        "(function(){var b=document.querySelector('.tsession.is-active .dfx-group-button');if(b)b.click();return 1;})()",
        qtbot,
    )
    qtbot.wait(300)
    toggled = _js(
        view,
        "JSON.stringify({expanded:document.querySelector('.tsession.is-active .dfx-group-button').getAttribute('aria-expanded'),"
        "hidden:document.querySelectorAll('.tsession.is-active .dfx-group-body[data-group-hidden]').length})",
        qtbot,
    )
    print("GROUP_TOGGLED", toggled)
