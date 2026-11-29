# -*- coding: utf-8 -*-
"""团队邮件正文注入限长（_clip_team_mail_desc）。

口径：超 _TEAM_MAIL_INJECT_MAX 时保留头 3200 + 尾 800，中间给出全文落盘路径，
模型可用 read 查证；0 = 不截断。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import app.main_widget as mw

MAIL = {"id": "mail_42", "team_name": "default"}

def _tm(path: Path):
    return SimpleNamespace(_mailbox_dir=lambda team, window: path / team / window)

def test_short_body_untouched():
    body = "短邮件" * 100
    assert mw._clip_team_mail_desc(body, MAIL, _tm(Path("M")), "w1") == body

def test_body_at_limit_untouched():
    body = "a" * mw._TEAM_MAIL_INJECT_MAX
    assert mw._clip_team_mail_desc(body, MAIL, _tm(Path("M")), "w1") == body

def test_long_body_clipped_with_head_tail_and_path():
    head = "H" * 3200
    tail = "T" * 800
    body = head + "M" * 5000 + tail
    out = mw._clip_team_mail_desc(body, MAIL, _tm(Path("mailboxes")), "win_9")
    assert out.startswith(head)
    assert out.endswith(tail)
    assert "邮件正文已截断" in out
    assert "mail_42.json" in out
    assert "mailboxes" in out and "win_9" in out
    assert len(out) < len(body)

def test_zero_limit_disables_clip(monkeypatch):
    monkeypatch.setattr(mw, "_TEAM_MAIL_INJECT_MAX", 0)
    body = "x" * 20_000
    assert mw._clip_team_mail_desc(body, MAIL, _tm(Path("M")), "w1") == body

def test_path_failure_keeps_full_body():
    def boom(team, window):
        raise RuntimeError("no mailbox")

    body = "y" * 10_000
    out = mw._clip_team_mail_desc(body, MAIL, SimpleNamespace(_mailbox_dir=boom), "w1")
    assert out == body

def test_missing_team_name_defaults(monkeypatch):
    seen = {}

    def rec(team, window):
        seen["team"] = team
        return Path("M")

    body = "z" * 10_000
    mw._clip_team_mail_desc(body, {"id": "mail_7"}, SimpleNamespace(_mailbox_dir=rec), "w1")
    assert seen["team"] == "default"