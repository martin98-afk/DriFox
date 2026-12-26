# -*- coding: utf-8 -*-
"""临时探针：复现后台报错切回报错卡片不显示 / 当前会话报错卡片。"""

from __future__ import annotations

import pytest

from tests.ui.test_unified_session_flow import _seed_session, flow  # noqa: F401

pytestmark = pytest.mark.ui


def _dump(mw, tag):
    card = mw._current_assistant_card
    ec = card.__dict__.get("_error_card") if card else None
    print(
        f"[{tag}] card={card is not None} hidden={card.isHidden() if card else None} "
        f"h={card.height() if card else None} ec={ec is not None} "
        f"ec_hidden={ec.isHidden() if ec else None} ec_visible={ec.isVisible() if ec else None} "
        f"ec_geo={ec.geometry() if ec else None} streaming={mw._is_streaming} "
        f"ai_state={getattr(mw, '_ai_state', None)!r}"
    )


def test_probe_background_error_restore(flow, qtbot, monkeypatch):
    mw = flow["mw"]
    backend = flow["backend"]
    engines = flow["engines"]
    svc = flow["svc"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(120)
    if getattr(backend, "_ui_session_id", "") != sid_a:
        backend.bind_ui_session(sid_a, sa)
    mw._display_current_session()
    qtbot.wait(120)

    mw._on_send_clicked("hi")
    qtbot.waitUntil(lambda: sid_a in engines and bool(engines[sid_a].sent), timeout=5000)
    eng_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})

    _seed_session(mw, "ui-flow-b", "会话B", [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}])
    flow["seeded"].add("ui-flow-b")
    mw._switch_to_session_by_id("ui-flow-b")
    qtbot.wait(80)
    print("switched to B: ui_sid=", backend._ui_session_id, "streaming=", mw._is_streaming)

    eng_a.emit("error", "[速率限制] 服务商请求过于频繁（HTTP 429），请稍后再试。")
    qtbot.wait(150)
    print("after bg error activity=", svc.activity(sid_a))
    print("after bg error snapshot=", backend.session_snapshot(sid_a))

    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(200)
    print("after switch back ui_sid=", backend._ui_session_id, "streaming=", mw._is_streaming)
    _dump(mw, "after switch back")
    from app.widgets.error_card import ErrorCard

    print("ErrorCards:", [(e.isVisible(), e.geometry()) for e in mw.findChildren(ErrorCard)])
