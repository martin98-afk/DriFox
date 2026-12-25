"""单视图多会话切换、关闭与交接回归。"""

from threading import Thread

import pytest

from tests.ui.test_unified_session_flow import flow  # noqa: F401

pytestmark = pytest.mark.ui

SCENARIOS = [
    "temp_branch",
    "temp_close",
    "handoff",
    "stash",
    "dismiss",
    "close",
    "archive",
    "queued",
    "binding",
    "missing",
    "new_session",
    "bg_error",
    "cooldown",
]


@pytest.mark.parametrize("mode", SCENARIOS)
def test_session_lifecycle(flow, mode, monkeypatch):
    from app.core.infra.ui_event_bus import EV_SESSION_BOUND, UIEventBus
    from tests.ui.test_unified_session_flow import _seed_session

    mw, tm, svc, engines, qt, be = [flow[k] for k in ("mw", "tm", "svc", "engines", "qtbot", "backend")]
    a, b = mode + "-A", mode + "-B"
    for sid in (a, b):
        _seed_session(mw, sid, sid, [{"role": "user", "content": "start"}, {"role": "assistant", "content": "reply"}])
        flow["seeded"].add(sid)
    mw._switch_to_session_by_id(a)
    qt.wait(100)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    if mode == "queued":
        monkeypatch.setattr(svc.policy, "max_parallel_runs", 1)
    assert be.send_message_to_engine("first")
    eng = engines[a]
    if mode in ("close", "dismiss"):
        mw._enqueue_pending_message("queued-A", [], None, None)
    if mode == "stash":
        from app.core.conversation.backend import _put_hook_message

        _put_hook_message(
            be._hook_message_queue,
            {"_interject": True, "_delivery_session_id": a, "_interject_text": "A-only", "_turn_id": "test-a"},
        )
        # 模拟停止 A 后，等待异步回调期间切到 B。
        mw._on_stop_clicked(finalize_in_background=False)
    bound, errors = [], []
    bus = UIEventBus.get_instance()

    def observe(payload):
        bound.append(payload["session_id"])

    def observe_error(payload):
        errors.append(payload["session_id"])

    bus.subscribe(EV_SESSION_BOUND, observe)
    bus.subscribe("conversation_error", observe_error)
    try:
        tm._bind_session(b)
        qt.wait(100)
        assert mw._current_session_id == b
        if mode == "binding":
            assert bound == [b], bound
        if mode == "missing":
            bound.clear()
            ok = tm.activate_session_window("missing-xyz")
            assert not ok and not bound, (ok, bound, mw._current_session_id)
        if mode == "new_session":
            bound.clear()
            tm.enter_new_chat()
            qt.wait(150)
            flow["history_sids"].add(mw._current_session_id)
            assert bound == [mw._current_session_id], bound
        if mode in ("close", "dismiss"):
            if mode == "dismiss":
                eng.emit("error", "probe failure")
                qt.wait(100)
            idx = tm._activity_strip.index_of(a)
            assert idx >= 0
            tm._on_tab_close_requested(idx)
            qt.wait(250)
            assert len(eng.sent) == 1, ([x[0] for x in eng.sent], svc.snapshot(a), eng.stop_calls)
        if mode == "archive":
            if mw._archive_session_by_id(a):
                qt.waitUntil(lambda: mw.history_manager.find_index_by_session_id(a) is None, timeout=5000)
                if eng.is_streaming:
                    eng.emit(
                        "messages_updated",
                        [{"role": "user", "content": "start"}, {"role": "assistant", "content": "late reply"}],
                    )
                    eng.emit("stream_finished", "late reply")
                qt.wait(600)
                assert mw.history_manager.find_index_by_session_id(a) is None, "归档记录回到主历史"
        if mode == "stash":
            mw.input_area.clear()
            mw._on_send_clicked("B-test")
            qt.wait(150)
            assert engines[b].sent
            mw._on_stop_clicked()
            qt.wait(500)
            assert "A-only" not in mw.input_area.toPlainText(), mw.input_area.toPlainText()
        if mode == "queued":
            mw._on_send_clicked("queued-B")
            qt.wait(200)
            assert svc.pending_count(b) == 1
            mw._create_new_session(close_history=True, force_in_place=True)
            flow["history_sids"].add(mw._current_session_id)
            eng.emit("stream_finished", "ok")
            qt.wait(200)
            assert [x[0] for x in engines[b].sent] == ["queued-B"], svc.snapshot(b)
        if mode == "cooldown":
            mw._schedule_pending_recheck(a)
            mw._schedule_pending_recheck(b)
            assert {a, b} <= mw._team_pending_recheck, mw._team_pending_recheck
        if mode == "bg_error":
            eng.emit("error", "test-error")
            qt.wait(120)
            assert a in errors, (errors, svc.snapshot(a))
        if mode.startswith("temp_"):
            tm.enter_new_chat(temp_scope=True)
            qt.wait(100)
            temp = mw.session_manager.get_current_session()
            assert temp.is_temp
            temp.messages = [{"role": "user", "content": "temporary"}]
            tsid = temp.session_id
            flow["seeded"].add(tsid)
            assert be.send_message_to_engine("temp-run")
            mw._switch_to_session_by_id(b)
            qt.wait(100)
            if mode == "temp_close":
                if mw._close_temp_session(tsid):
                    assert not svc.snapshot(tsid)["running"], svc.snapshot(tsid)
            else:
                idx = tm._activity_strip.index_of(tsid)
                assert idx >= 0
                tm._on_tab_branch_requested(idx)
                qt.wait(200)
                new = mw.session_manager.get_current_session()
                flow["history_sids"].add(new.session_id)
                mw.history_manager.flush()
                record = mw.history_manager.get_session_by_session_id(new.session_id, cache_messages=False)
                assert not any(m.get("content") == "temporary" for m in (record or {}).get("messages", [])), (
                    mw._is_temp_scope,
                    new.is_temp,
                    "临时文本已进入普通历史",
                )
        if mode == "handoff":
            from app.core.conversation.action_queue import get_action_queue

            q = get_action_queue()
            wid = mw._window_id
            q.clear(wid)

            def enqueue_bundle():
                for act in ["interrupt", "new", "send"]:
                    q.enqueue(wid, act, {"expected_session_id": a, "text": "handoff-send", "ephemeral": False})

            job = Thread(target=enqueue_bundle)
            job.start()
            job.join()
            mw._drain_action_queue()
            qt.wait(200)
            c = mw._current_session_id
            flow["history_sids"].add(c)
            assert c not in (a, b) and engines[c].sent
            engines[c].emit("stream_finished", "ok")
            qt.wait(200)
            mw._handle_action_send({"expected_session_id": a, "text": "for-A-only", "ephemeral": False})
            qt.wait(200)
            assert "for-A-only" not in [x[0] for x in engines[c].sent], [x[0] for x in engines[c].sent]
    finally:
        mw._pending_message_queue = []
        bus.unsubscribe(EV_SESSION_BOUND, observe)
        bus.unsubscribe("conversation_error", observe_error)
        if eng.is_streaming:
            eng.emit("stream_finished", "ok")
        qt.wait(100)
