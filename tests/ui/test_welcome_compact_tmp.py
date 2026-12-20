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
        assert not any(c.role == "welcome" for store in view._stores.values() for c in store.cards())
        assert not bar.isVisible()
        mw._show_initial_welcome()
        assert not any(c.role == "welcome" for store in view._stores.values() for c in store.cards())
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
    card.append_tool_result("bash", {"command": "cat README.md"}, "# DriFox\n详细说明内容", True, "ui-test-result")
    card.finish_streaming()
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

    # 用 Qt 视口坐标按下/松开，避免 JS click 绕过遮挡、错位或鼠标按下时重绘。
    from PyQt5.QtCore import QPoint, Qt

    target = "document.querySelector('.tsession.is-active .tool-block[data-tool-call-id=ui-test-result]')"
    group = target + ".closest('.dfx-group-body').previousElementSibling"
    summary = target + ".querySelector('.cm-collapsible__summary')"

    def click(expression):
        rect = json.loads(_js(view, f"JSON.stringify(({expression}).getBoundingClientRect())", qtbot))
        assert rect["height"] > 0
        point = QPoint(round(rect["x"] + 20), round(rect["y"] + rect["height"] / 2))
        assert view.rect().contains(point)
        assert view.childAt(point) is None
        qtbot.mouseClick(view, Qt.LeftButton, pos=point)
        qtbot.wait(520)

    assert _js(view, group + ".getAttribute('aria-expanded')", qtbot) == "false"
    click(group)
    assert _js(view, group + ".getAttribute('aria-expanded')", qtbot) == "true"
    body = target + ".querySelector('.cm-collapsible__body').getBoundingClientRect().height"
    assert float(_js(view, body, qtbot)) == 0
    click(summary)
    assert float(_js(view, body, qtbot)) > 0
    card._push()
    qtbot.wait(180)
    assert float(_js(view, body, qtbot)) > 0
    click(summary)
    assert float(_js(view, body, qtbot)) == 0
    click(group)
    assert _js(view, group + ".getAttribute('aria-expanded')", qtbot) == "false"
    assert float(_js(view, summary + ".getBoundingClientRect().height", qtbot)) == 0


@pytest.mark.ui
def test_live_process_group_follows_stream_and_keeps_manual_scroll(ui_app, qtbot):
    from app.widgets.transcript.store import TranscriptCard

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    qtbot.waitUntil(lambda: view._page_ready, timeout=30000)
    sid = mw._displayed_session_id

    def live_card(row_count):
        rows = "".join(f'<div style="height:30px">过程 {index}</div>' for index in range(row_count))
        return TranscriptCard(
            card_id="live-process-scroll-test",
            role="assistant",
            html=(
                '<article class="tcard tcard--assistant" data-card-id="live-process-scroll-test">'
                '<button class="dfx-group-button" data-group-start="0" aria-expanded="true">执行过程</button>'
                f'<div class="dfx-group-body" data-live><div class="dfx-group-items">{rows}</div></div>'
                "</article>"
            ),
            streaming=True,
        )

    view.upsert_card(live_card(60), session_id=sid)
    qtbot.wait(100)
    metrics = json.loads(
        _js(
            view,
            "JSON.stringify((function(){var p=document.querySelector("
            "'[data-card-id=live-process-scroll-test] .dfx-group-body');"
            "return {top:p.scrollTop,height:p.clientHeight,scroll:p.scrollHeight};})())",
            qtbot,
        )
    )
    assert metrics["scroll"] > metrics["height"]
    assert metrics["scroll"] - metrics["height"] - metrics["top"] <= 24

    _js(
        view,
        "document.querySelector('[data-card-id=live-process-scroll-test] .dfx-group-body').scrollTop=0;1",
        qtbot,
    )
    qtbot.wait(100)
    view.upsert_card(live_card(80), session_id=sid)
    qtbot.wait(100)
    top = _js(
        view,
        "document.querySelector('[data-card-id=live-process-scroll-test] .dfx-group-body').scrollTop",
        qtbot,
    )
    assert int(float(top)) == 0


@pytest.mark.ui
def test_streaming_tool_section_keeps_manual_scroll(ui_app, qtbot):
    from app.widgets.transcript.store import TranscriptCard

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    qtbot.waitUntil(lambda: view._page_ready, timeout=30000)
    sid = mw._displayed_session_id

    def live_card(row_count):
        rows = "".join(f'<div style="height:30px">工具结果 {index}</div>' for index in range(row_count))
        return TranscriptCard(
            card_id="live-tool-scroll-test",
            role="assistant",
            html=(
                '<article class="tcard tcard--assistant" data-card-id="live-tool-scroll-test">'
                '<div class="tcard__tool-section" data-collapsed="false">'
                '<div class="tcard__tool-separator" aria-expanded="true">工具与思考</div>'
                f'<div class="tcard__tools" style="max-height:120px;overflow-y:scroll">{rows}</div>'
                "</div></article>"
            ),
            streaming=True,
        )

    view.upsert_card(live_card(60), session_id=sid)
    qtbot.wait(100)
    _js(
        view,
        "(function(){var p=document.querySelector('[data-card-id=live-tool-scroll-test] .tcard__tools');"
        "p.scrollTop=240;return p.scrollTop;})()",
        qtbot,
    )
    view.upsert_card(live_card(80), session_id=sid)
    qtbot.wait(100)
    top = _js(
        view,
        "document.querySelector('[data-card-id=live-tool-scroll-test] .tcard__tools').scrollTop",
        qtbot,
    )
    assert int(float(top)) == 240


@pytest.mark.ui
def test_inline_panels_render_and_toggle_in_single_webview(ui_app, qtbot):
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    qtbot.waitUntil(lambda: view._page_ready, timeout=30000)

    from pathlib import Path

    from PyQt5.QtCore import Qt

    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    for name, key in (
        ("artifacts-manager", "artifacts"),
        ("system-file-changes", "file-changes"),
        ("system-subagent", "subagent_run"),
    ):
        if registry.get_card_inline_panel(key) is None:
            registry.ensure_plugin_loaded(name, Path(__file__).resolve().parents[2] / "plugins" / name)

    card = mw._append_assistant_message(scroll=False)
    card.update_todo_list(
        [{"content": "完成单测", "status": "completed"}, {"content": "核对结果", "status": "pending"}]
    )
    assert card.push_inline_items("artifacts", [{"path": "out/report.txt", "name": "测试报告"}]) == 1
    changes = card.ensure_inline_panel("file-changes")
    changes.set_changes(
        [{"path": f"src/example_{i}.py", "additions": i + 1, "deletions": i} for i in range(5)],
        mw,
        mw._displayed_session_id,
    )
    agents = card.ensure_inline_panel("subagent_run")
    agents.add_task("inline-panel-ui-task", "测试代理", "验证面板展开", "test-model", 4)
    agents.set_task_tool_count("inline-panel-ui-task", 2)
    qtbot.wait(350)
    shell = card._shell
    assert shell.isVisible() and shell.viewer is None
    assert changes.files.count() == 3
    qtbot.mouseClick(changes.more, Qt.LeftButton)
    qtbot.wait(220)
    assert changes.files.count() == 5
    card.append_text("继续更新")
    qtbot.wait(120)
    assert changes.files.count() == 5
    todo = shell._todo_panel
    artifacts = shell._inline_panels["artifacts"]
    assert todo.is_collapsed() and not agents.is_collapsed()
    for header in (todo._header, artifacts._header, agents._header, shell._inline_panels["file-changes"].header):
        qtbot.mouseClick(header, Qt.LeftButton)
    qtbot.wait(350)
    assert not todo.is_collapsed() and agents.is_collapsed()
    assert shell._inline_panels["file-changes"].collapsed
    assert not changes.isVisible() and not artifacts._collapsed
    assert shell.height() == shell.sizeHint().height()
    card.cleanup()


def test_repeated_thinking_and_live_text_are_independent(ui_app, qtbot, monkeypatch):
    from app.plugins.contracts import message_layout
    from app.widgets.transcript.adapter import TranscriptCardWidget

    monkeypatch.setattr(message_layout, "selected_mode", lambda: message_layout.ORIGINAL)
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    card = TranscriptCardWidget(chat_host=mw)
    root = f"document.querySelector('[data-card-id={card.card_id}]')"
    thought = "相同的思考内容。"
    try:
        card.start_new_thinking_block()
        card.append_reasoning(thought)
        card.append_tool_result("read", {"path": "example.py"}, "ok", True, "sep")
        card.start_new_thinking_block()
        card.append_reasoning(thought[:3])
        qtbot.wait(100)
        card.append_reasoning(thought[3:])
        qtbot.wait(420)
        assert _js(view, root + ".querySelector('.v2-live-text.think-compact').textContent", qtbot) == thought
        card.append_text(thought)
        qtbot.wait(400)
        assert _js(view, root + ".querySelector('.v2-live-text').textContent", qtbot) == thought
        card.finish_streaming()
        qtbot.wait(160)
        assert float(_js(view, root + ".querySelectorAll('.think-block').length", qtbot)) == 2
        _js(view, root + ".querySelector('.think-block__summary').click();1", qtbot)
        qtbot.wait(230)
        card._push()
        qtbot.wait(170)
        values = json.loads(
            _js(
                view,
                "JSON.stringify(Array.from("
                + root
                + ".querySelectorAll('.think-block'),b=>[b.getAttribute('data-expanded'),b.querySelector('.think-content').textContent]))",
                qtbot,
            )
        )
        assert values == [["true", thought], ["false", thought]]
        assert _js(view, root + ".querySelector('p').textContent", qtbot) == thought
    finally:
        card.cleanup()


def test_mermaid_produces_visible_preview(ui_app, qtbot):
    from app.widgets.transcript.adapter import TranscriptCardWidget

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    card = TranscriptCardWidget(chat_host=mw)
    root = f"document.querySelector('[data-card-id={card.card_id}]')"
    try:
        card.append_text("```mermaid\nflowchart TD\nA[开始] --> B[完成]\n```")
        card.finish_streaming()
        qtbot.waitUntil(
            lambda: "mermaid-outlined" in _js(view, root + ".querySelector('.mermaid-block')?.className", qtbot),
            timeout=12000,
        )
        info = _js(view, root + ".querySelector('.mermaid-block')?.outerHTML.slice(0,300)", qtbot)
        assert "mermaid-outlined" in info, info
        assert float(_js(view, root + ".querySelector('.mermaid-preview').getBoundingClientRect().height", qtbot)) > 0
    finally:
        card.cleanup()


def test_echarts_resizes_and_exposes_export_actions(ui_app, qtbot, monkeypatch):
    from app.widgets.transcript.adapter import TranscriptCardWidget

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    card = TranscriptCardWidget(chat_host=mw)
    root = f"document.querySelector('[data-card-id={card.card_id}]')"
    option = {
        "xAxis": {"type": "category", "data": ["空闲", "睡眠", "工作"]},
        "yAxis": {"type": "value"},
        "series": [{"type": "bar", "data": [1753, 2920, 2080]}],
    }
    try:
        card.append_text("```echarts\n" + json.dumps(option, ensure_ascii=False) + "\n```")
        card.finish_streaming()
        qtbot.waitUntil(
            lambda: (
                _js(
                    view,
                    root + ".querySelector('.echarts-container[data-dfx-rendered=true]') ? 'yes' : ''",
                    qtbot,
                )
                == "yes"
            ),
            timeout=12000,
        )
        qtbot.wait(200)
        size = json.loads(
            _js(
                view,
                "JSON.stringify((function(){var e="
                + root
                + ".querySelector('.echarts-container'),c=e.querySelector('canvas');return [e.clientWidth,e.clientHeight,c&&c.width,c&&c.height,e.querySelectorAll('.chart-toolbar button').length]})())",
                qtbot,
            )
        )
        assert size[0] > 250 and size[1] >= 390, size
        assert size[2] > 250 and size[3] >= 390, size
        assert size[4] == 2, size
        events = json.loads(
            _js(
                view,
                "(function(){var out=[],old=console.log;console.log=function(x){out.push(String(x))};"
                + root
                + ".querySelectorAll('.chart-toolbar button')[0].click();"
                + root
                + ".querySelectorAll('.chart-toolbar button')[1].click();console.log=old;return JSON.stringify(out)})()",
                qtbot,
            )
        )
        assert len(events) == 2, events
        assert '"action":"chart_expand"' in events[0]
        assert '"action":"save_chart_png"' in events[1]
        assert '"payload":"' in events[0] and '"png":"' in events[1]
        import app.widgets.ui_helpers as ui_helpers

        routed = []
        monkeypatch.setattr(ui_helpers, "show_chart_viewer", lambda parent, chart_type, payload: routed.append(chart_type))
        monkeypatch.setattr(
            ui_helpers,
            "save_png_from_b64",
            lambda parent, png, name: routed.append((name, bool(png))),
        )
        mw._on_transcript_action(card.card_id, "chart_expand", events[0].removeprefix("dfx_event:"))
        mw._on_transcript_action(card.card_id, "save_chart_png", events[1].removeprefix("dfx_event:"))
        assert routed == ["echarts", ("chart", True)], routed
    finally:
        card.cleanup()


def test_focus_live_wheel_and_write_result(ui_app, qtbot, monkeypatch):
    from pathlib import Path

    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication

    from app.plugins.contracts import message_layout
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.widgets.transcript.adapter import TranscriptCardWidget

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    view = mw._transcript_view
    registry = UIPluginRegistry.get_instance()
    if not registry.get_ui_module("message_output:focus-summary"):
        registry.ensure_plugin_loaded(
            "system-message-output", Path(__file__).resolve().parents[2] / "plugins" / "system-message-output"
        )
    mode = registry.get_ui_module("message_output:focus-summary")
    assert mode
    monkeypatch.setattr(message_layout, "selected_mode", lambda: mode)
    card = TranscriptCardWidget(chat_host=mw)
    view.set_cards([card.card])
    root = f"document.querySelector('[data-card-id={card.card_id}]')"

    def scroll():
        return json.loads(
            _js(
                view,
                "JSON.stringify((function(){var s=document.querySelector('.tsession.is-active');return [s.scrollTop,s.scrollHeight-s.clientHeight]})())",
                qtbot,
            )
        )

    def wheel(delta):
        pos = QPointF(view.rect().center())
        event = QWheelEvent(pos, pos, QPoint(), QPoint(0, delta), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        QApplication.sendEvent(view, event)
        qtbot.wait(220)

    try:
        card.append_text("准备写入")
        card.finish_output_phase("process")
        card.append_history_blocks([{"type": "reasoning", "content": f"步骤 {i}"} for i in range(48)])
        card.update_tool_streaming("shell-1", "bash", {"command": "echo hello"})
        qtbot.wait(550)
        top, maximum = scroll()
        print(
            "SCROLLPROBE",
            top,
            maximum,
            _js(
                view,
                "JSON.stringify(Array.from(document.querySelectorAll('.tsession.is-active, .is-active .tcard,.is-active .tcard__body,.is-active .dfx-group-body,.is-active .dfx-group-items')).map(e=>[e.className,e.clientHeight,e.scrollHeight,e.getBoundingClientRect().y,e.children.length,e.getAttribute('data-group-hidden'),getComputedStyle(e).maxHeight]))",
                qtbot,
            ),
        )
        assert maximum > 100 and abs(top - maximum) <= 1
        wheel(600)
        away = scroll()[0]
        assert away < top - 64
        card.append_tool_result("bash", {"command": "echo hello"}, "hello", True, "shell-1")
        qtbot.wait(360)
        assert abs(scroll()[0] - away) <= 1
        wheel(-1200)
        assert scroll()[0] > away
        card.append_tool_result(
            "write",
            {"path": "hello.txt", "description": "写一个测试文件验证写入"},
            "ok",
            True,
            "write-1",
            diff="--- hello.txt\n+++ hello.txt\n@@ -0,0 +1 @@\n+hello",
        )
        card.append_text("写入完成")
        card.finish_output_phase("final")
        card.finish_streaming()
        qtbot.wait(350)
        assert _js(view, root + ".querySelector('.dfx-group-button').textContent", qtbot) == "执行过程 · 2 次工具调用"
        assert _js(view, root + ".querySelector('.dfx-group-button').getAttribute('aria-expanded')", qtbot) == "false"
        assert _js(view, root + ".querySelector('.dfx-group-body').textContent.includes('准备写入')", qtbot) == "True"
        _js(view, root + ".querySelector('.dfx-group-button').click();1", qtbot)
        qtbot.wait(450)
        view.scroll_to_bottom()
        qtbot.wait(180)
        selector = root + ".querySelector('[data-tool-call-id=write-1] .cm-collapsible__summary')"
        rect = json.loads(_js(view, "JSON.stringify(" + selector + ".getBoundingClientRect())", qtbot))
        point = QPoint(round(rect["right"] - 25), round(rect["y"] + rect["height"] / 2))
        assert view.rect().contains(point) and view.childAt(point) is None
        qtbot.mouseClick(view, Qt.LeftButton, pos=point)
        qtbot.wait(400)
        assert float(_js(view, selector + ".nextElementSibling.getBoundingClientRect().height", qtbot)) > 0
    finally:
        card.cleanup()
