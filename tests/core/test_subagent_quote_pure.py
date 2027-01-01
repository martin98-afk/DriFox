# -*- coding: utf-8 -*-
"""投递幂等落 session + 实时引用段块落当前卡的纯函数测试（TDD）。"""
from types import SimpleNamespace

from plugins.session_backend.core.conversation.subagent_quote import apply_delivery_to_session
from plugins.qt_frontend.widgets.subagent_mail import append_mail_custom_block


def test_apply_delivery_to_session_writes_once_and_keeps_envelope():
    s = SimpleNamespace(
        session_id="sid-1",
        messages=[],
        add_user_message=None,
        timestamps=[],
    )
    calls = []

    def add_msg(text, **kw):
        m = {"role": "user", "content": text, "timestamp": "2026-12-27 15:00:00"}
        for k, v in kw.items():
            if k == "params":
                continue
            m[k] = v
        calls.append(m)
        s.messages.append(m)

    s.add_user_message = add_msg
    payload = {
        "role": "user",
        "content": "子代理进展 [explore] ...\n正文",
        "_hook_event": "SubAgentMessage",
        "_delivery_id": "del-101",
        "_hook_injected": True,
        "_subagent_mail": {"kind": "report", "label": "explore", "body": "正文", "thread_id": "t1", "turn_id": "u1", "event_id": "del-101"},
    }

    first = apply_delivery_to_session(s, payload)
    second = apply_delivery_to_session(s, payload)
    assert first is True
    assert second is False  # 同一 delivery_id 不重复写
    assert len(s.messages) == 1 and calls[0]["role"] == "user"
    assert calls[0]["_subagent_mail"]["body"] == "正文"


def test_append_mail_custom_block_is_idempotent_and_keeps_order_on_card():
    card = SimpleNamespace()
    card._content_data = [{"type": "text", "text": "先去查一下。"}, {"type": "tool_result", "content": "ok"}]
    meta = {"kind": "question", "label": "代码探索", "body": "需要改接口吗？", "turn_id": "tr1", "thread_id": "th1", "event_id": "q-1"}

    assert append_mail_custom_block(card, meta, delivery_id="q-1") is True
    assert append_mail_custom_block(card, meta, delivery_id="q-1") is False
    assert len(card._content_data) == 3
    last = card._content_data[-1]
    assert last["type"] == "custom" and last["custom_type"] == "subagent_mail"
    # _delivery_id 放在 custom 块顶层，供历史重放与后续流尾快照去重时互认
    assert last["_delivery_id"] == "q-1"


def test_append_reply_quotes_flushes_once_even_when_last_item_repeats(monkeypatch):
    from unittest.mock import Mock

    from plugins.qt_frontend.widgets import subagent_mail

    refresh = Mock()
    monkeypatch.setattr(subagent_mail, "_refresh_mail", refresh)
    anchor = {"type": "tool_result"}
    card = SimpleNamespace(_content_data=[anchor], _solidify_text_blocks=Mock())
    quotes = [({"body": str(i)}, str(i)) for i in range(10)]
    assert subagent_mail.append_reply_quotes(card, [*quotes, quotes[-1]])
    assert not subagent_mail.append_reply_quotes(card, quotes)
    assert card._content_data[0] is anchor
    assert [b["_delivery_id"] for b in card._content_data[1:]] == [str(i) for i in range(10)]
    card._solidify_text_blocks.assert_called_once()
    refresh.assert_called_once_with(card, card._content_data, False)
