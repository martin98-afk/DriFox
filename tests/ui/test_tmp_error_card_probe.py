# -*- coding: utf-8 -*-
"""临时探针：截图查看重试状态栏显示效果。"""

from __future__ import annotations

import pytest

from tests.ui.test_unified_session_flow import flow  # noqa: F401

pytestmark = pytest.mark.ui


def test_probe_retry_ui_paint(flow, qtbot, monkeypatch):
    mw = flow["mw"]
    backend = flow["backend"]
    engines = flow["engines"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    session = mw.session_manager.get_current_session()
    sid = session.session_id
    flow["history_sids"].add(sid)
    if getattr(backend, "_ui_session_id", "") != sid:
        backend.bind_ui_session(sid, session)
    mw._display_current_session()
    qtbot.wait(120)

    mw._on_send_clicked("hi")
    qtbot.waitUntil(lambda: sid in engines and bool(engines[sid].sent), timeout=5000)
    eng = engines[sid]
    eng.emit("retry_status", "RateLimit", 1, 3, 30.0)
    qtbot.wait(300)
    card = mw._current_assistant_card
    rw = card._retry_status_widget
    print("retry widget:", rw is not None, rw.isVisible() if rw else None,
          rw.geometry() if rw else None, "card", card.size(), "visible", card.isVisible())
    print("ai_state", mw._ai_state, "streaming", mw._is_streaming)
    card.grab().save("/tmp/probe_retry_card.png")
