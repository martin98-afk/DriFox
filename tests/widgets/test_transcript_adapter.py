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
