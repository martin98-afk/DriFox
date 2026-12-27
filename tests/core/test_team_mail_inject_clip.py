# -*- coding: utf-8 -*-
"""团队邮件正文限长，并为截断内容提供成员可用的分页读取入口。"""

from plugins.conversation_engine.core.conversation import message_content

MAIL = {"id": "mail_42", "team_name": "default"}


def test_short_body_untouched():
    body = "短邮件" * 100
    assert message_content._clip_team_mail_desc(body, MAIL) == body


def test_body_at_limit_untouched():
    body = "a" * message_content._TEAM_MAIL_INJECT_MAX
    assert message_content._clip_team_mail_desc(body, MAIL) == body


def test_long_body_clipped_with_head_tail_and_read_hint():
    head = "H" * 3200
    tail = "T" * 800
    body = head + "M" * 5000 + tail
    out = message_content._clip_team_mail_desc(body, MAIL)
    assert out.startswith(head)
    assert out.endswith(tail)
    assert "邮件正文已截断" in out
    assert 'team_task(action="read_mail", task_id="mail_42")' in out
    assert "read 工具读取" not in out
    assert len(out) < len(body)


def test_zero_limit_disables_clip(monkeypatch):
    monkeypatch.setattr(message_content, "_TEAM_MAIL_INJECT_MAX", 0)
    body = "x" * 20_000
    assert message_content._clip_team_mail_desc(body, MAIL) == body
