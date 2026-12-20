"""单页消息列表：数据模型与卡片 HTML 生成。"""

from app.widgets.transcript.cards import render_card_html, render_markdown_body
from app.widgets.transcript.store import TranscriptCard, TranscriptStore, new_card_id


def test_store_upsert_and_remove():
    store = TranscriptStore()
    a = TranscriptCard(card_id="a", role="user", markdown="hello")
    b = TranscriptCard(card_id="b", role="assistant", markdown="world")
    store.upsert(a)
    store.upsert(b)
    assert [card.card_id for card in store] == ["a", "b"]
    assert store.get("a") is a
    assert store.remove("a") is True
    assert [card.card_id for card in store] == ["b"]
    assert store.get("a") is None
    assert store.remove("a") is False


def test_store_upsert_replaces_in_place():
    store = TranscriptStore()
    store.upsert(TranscriptCard(card_id="x", role="assistant", markdown="v1"))
    store.upsert(TranscriptCard(card_id="y", role="user", markdown="u"))
    new = TranscriptCard(card_id="x", role="assistant", markdown="v2")
    store.upsert(new)
    assert [card.card_id for card in store] == ["x", "y"]
    assert store.get("x") is new


def test_store_insert_at_index_and_clear():
    store = TranscriptStore()
    store.upsert(TranscriptCard(card_id="b"))
    store.upsert(TranscriptCard(card_id="a"), index=0)
    assert [card.card_id for card in store] == ["a", "b"]
    store.clear()
    assert len(store) == 0
    assert store.get("a") is None


def test_new_card_id_is_unique_and_prefixed():
    first = new_card_id("user")
    second = new_card_id("user")
    assert first != second
    assert first.startswith("user-")


def test_render_markdown_body_produces_html():
    html = render_markdown_body("**hi**")
    assert "<strong>hi</strong>" in html
    assert render_markdown_body("") == ""


def test_render_card_html_assistant_contains_card_id_and_actions():
    card = TranscriptCard(card_id="asst-1", role="assistant", markdown="hello", model_name="gpt-4o")
    html = render_card_html(card)
    assert 'data-card-id="asst-1"' in html
    assert 'data-role="assistant"' in html
    assert 'data-action="copy_card"' in html
    assert 'data-action="model_click"' in html
    assert "gpt-4o" in html
    assert "hello" in html


def test_render_card_html_user_uses_user_bubble():
    card = TranscriptCard(card_id="u1", role="user", markdown="question")
    html = render_card_html(card)
    assert "tcard--user" in html
    assert 'data-card-id="u1"' in html
    assert 'data-action="edit_card"' in html
    assert "question" in html


def test_render_card_html_streaming_and_error_flags():
    card = TranscriptCard(
        card_id="c1",
        role="assistant",
        streaming=True,
        error=True,
        error_message="boom",
    )
    html = render_card_html(card)
    assert "is-streaming" in html
    assert "is-error" in html
    assert "boom" in html


def test_render_card_html_caches_body_html():
    card = TranscriptCard(card_id="c2", role="assistant", markdown="ignored", html="<p>cached</p>")
    html = render_card_html(card)
    assert "<p>cached</p>" in html
    assert "ignored" not in html
