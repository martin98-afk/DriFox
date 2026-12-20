"""TranscriptCardWidget 适配层：与 MessageCard 同面的行为（不启动 Servo）。"""

import pytest

from app.widgets.transcript import adapter
from app.widgets.transcript.adapter import TranscriptCardWidget


class FakeView:
    def __init__(self):
        self.upserts = []
        self.removed = []

    def upsert_card(self, card, index=None):
        self.upserts.append((card.card_id, card.markdown, card.streaming, card.error))
        self.cards = {card.card_id: card}

    def remove_card(self, card_id):
        self.removed.append(card_id)
        return True


@pytest.fixture
def fake_view(monkeypatch):
    view = FakeView()
    monkeypatch.setattr(adapter, "_resolve_view", lambda host: view)
    return view


def test_assistant_card_append_text_and_finish(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.append_text("hello ")
    card.append_text("world")
    card.finish_streaming()
    assert fake_view.upserts[-1][1] == "hello world"
    assert fake_view.upserts[-1][2] is False
    assert card.card.streaming is False


def test_reasoning_block_rendered_as_think(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.start_new_thinking_block()
    card.append_reasoning("思考一下")
    markdown = card.card.markdown
    assert "思考一下" in markdown
    assert "<think>" in markdown


def test_update_content_appends_text(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.update_content("abc")
    card.update_content("def")
    assert fake_view.upserts[-1][1] == "abcdef"


def test_update_content_list_calls_set_content(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.update_content([{"type": "text", "text": "直接替换"}])
    assert fake_view.upserts[-1][1] == "直接替换"


def test_tool_result_appends_block(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.append_tool_result(
        tool_name="read",
        arguments={"path": "a.py"},
        result="ok",
        success=True,
        tool_call_id="t1",
    )
    assert len(card._content_data) == 1
    assert card._content_data[0].get("tool_call_id") == "t1"


def test_tool_streaming_shows_preview(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.update_tool_streaming("t2", "read", {"path": "b.py"})
    assert "b.py" in card.card.markdown
    card.append_tool_result(tool_name="read", result="done", tool_call_id="t2")
    assert "t2" not in card._streaming_tools


def test_error_state_and_cleanup(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.set_error_state(True, "boom")
    assert card.card.error is True
    assert card.card.error_message == "boom"
    card.cleanup()
    assert fake_view.removed == [card.card_id]


def test_set_meta_info_and_model_name(fake_view):
    card = TranscriptCardWidget(role="assistant")
    card.set_meta_info(elapsed=1.5, token_usage={"total_tokens": 12})
    card.set_model_name("gpt-4o", "OpenAI", "cfg-1")
    assert card.card.meta.get("elapsed") == 1.5
    assert card.card.meta["token_usage"]["total_tokens"] == 12
    assert card.card.model_name == "gpt-4o"


def test_user_card_set_content_and_attachments(fake_view):
    card = TranscriptCardWidget(role="user")
    card.set_image_attachments(["/tmp/a.png"])
    card.set_content("hello user")
    assert card.card.attachments == [{"path": "/tmp/a.png"}]
    assert fake_view.upserts[-1][1] == "hello user"


def test_widget_compat_surface(fake_view):
    card = TranscriptCardWidget(role="assistant")
    assert card.height() == 0
    assert card.isVisible() is True
    assert card.isHidden() is False
    card.hide()
    card.show()
    card.deleteLater()
    assert card.parentWidget() is None


def test_plugin_footer_action_and_stat_render(fake_view):
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.widgets.transcript.cards import render_card_html

    reg = UIPluginRegistry.get_instance()
    old_actions = dict(reg._footer_actions)
    old_stats = dict(reg._footer_stats)
    clicked = []
    try:
        reg.register_footer_action(
            "test-plugin", "act-test", tooltip="测试动作", on_click=lambda ctx: clicked.append(ctx)
        )
        reg.register_footer_stat(
            "test-plugin", "stat-test", provider=lambda ctx: {"text": "12 tok/s", "color": "#123456"}
        )
        card = TranscriptCardWidget(role="assistant")
        card.set_model_name("gpt-4o")
        card._footer_stats_ts = 0.0
        card._push()
        html = render_card_html(card.card)
        assert 'data-action="plugin_footer"' in html
        assert 'data-action-id="act-test"' in html
        assert "12 tok/s" in html
        card._on_footer_plugin_action_by_id("act-test")
        assert clicked and clicked[0]["card"] is card
        assert clicked[0]["role"] == "assistant"
    finally:
        reg._footer_actions = old_actions
        reg._footer_stats = old_stats


def test_assistant_tool_result_rendered_via_block_pipeline(fake_view):
    from app.widgets.transcript.cards import render_card_html

    card = TranscriptCardWidget(role="assistant")
    card.append_text("先看看文件")
    card.append_tool_result(tool_name="read", arguments={"path": "a.py"}, result="ok", success=True, tool_call_id="t1")
    html = render_card_html(card.card)
    assert "tool-block" in html
    assert "先看看文件" in html


def test_compact_output_mode_renders_tool_section(fake_view, monkeypatch):
    from app.plugins.contracts import message_layout
    from app.plugins.contracts.message_layout import OutputMode
    from app.widgets.transcript.cards import render_card_html

    compact = OutputMode("compact", "简洁", "x", groups=lambda kinds, *, streaming: [(0, len(kinds), streaming)])
    monkeypatch.setattr(message_layout, "selected_mode", lambda: compact)
    card = TranscriptCardWidget(role="assistant")
    card.append_text("正文")
    card.append_tool_result(tool_name="read", arguments={"path": "a.py"}, result="ok", success=True, tool_call_id="t1")
    html = render_card_html(card.card)
    assert "dfx-group-button" in html
    assert "dfx-group-body" in html
    assert "工具 1 次" in html
    assert "tool-block" in html


def test_output_mode_is_captured_per_assistant_card(fake_view, monkeypatch):
    from app.plugins.contracts import message_layout
    from app.plugins.contracts.message_layout import OutputMode
    from app.widgets.transcript.cards import render_card_html

    compact = OutputMode("compact", "简洁", "x", groups=lambda kinds, *, streaming: [(0, len(kinds), streaming)])
    original = OutputMode("original", "原始", "x")
    monkeypatch.setattr(message_layout, "selected_mode", lambda: compact)
    card = TranscriptCardWidget(role="assistant")
    card.append_text("正文")
    card.append_tool_result(tool_name="read", result="ok", tool_call_id="t1")

    monkeypatch.setattr(message_layout, "selected_mode", lambda: original)
    card.finish_streaming()

    html = render_card_html(card.card)
    assert "dfx-group-button" in html
    assert "tcard--compact" in html


def test_focus_summary_keeps_its_own_finished_layout(fake_view, monkeypatch):
    from app.plugins.contracts import message_layout
    from app.plugins.contracts.message_layout import OutputMode
    from app.widgets.transcript.cards import render_card_html

    compact = OutputMode("compact", "简洁", "x", groups=lambda kinds, *, streaming: [(0, len(kinds), streaming)])

    def focus_plan(items, *, streaming):
        kinds = [item.kind for item in items]
        if "reasoning" not in kinds and "tool" not in kinds:
            return []
        stop = next((i for i, kind in enumerate(kinds) if kind == "text"), len(kinds))
        return [(0, stop, False)] if stop else []

    focused = OutputMode(
        "focus-summary",
        "聚焦总结",
        "x",
        summary=lambda items: "执行过程 · 1 次工具调用",
        plan=focus_plan,
        streaming_layout=compact,
    )
    monkeypatch.setattr(message_layout, "selected_mode", lambda: focused)
    card = TranscriptCardWidget(role="assistant")
    card.append_reasoning("先检查文件。")
    card.append_tool_result("read", {"path": "a.py"}, "内容", True, "focus-tool")
    card.append_text("总结内容。")
    card.finish_streaming()

    html = render_card_html(card.card)
    assert "执行过程 · 1 次工具调用" in html
    assert 'class="dfx-group-button"' in html
    assert 'aria-expanded="false"' in html
    assert "总结内容。" in html
