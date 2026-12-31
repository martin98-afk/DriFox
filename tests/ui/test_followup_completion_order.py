"""排队操作与服务回执、首轮终态交错时，保留发送顺序和输入。"""

import pytest
from tests.ui.test_unified_session_flow import _start_first_turn, flow as flow

pytestmark = pytest.mark.ui


def send_queue(mw, text):
    from plugins.qt_frontend.dependencies import base_settings

    mw.input_area.setPlainText(text)
    mw._on_send_clicked(inverse=base_settings().busy_enter_behavior.value != "queue")


@pytest.mark.parametrize("terminal", ["error", "stream_finished"])
def test_finish_between_enter_and_dispatch(flow, monkeypatch, terminal):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    send_queue(mw, "第二条")
    engine.emit(terminal, "第一轮终态")
    qtbot.wait(220)
    actual = [text for text, _ in engine.sent]
    draft = mw.input_area.toPlainText()
    if engine.is_streaming:
        engine.emit("stream_finished", "结束")
    if terminal == "error":
        assert actual == ["第一问"], (actual, draft)
        assert_failed_entry(mw, session.session_id, "第二条")
    else:
        assert (actual, draft) == (["第一问", "第二条"], "")


@pytest.mark.parametrize("terminal", ["error", "stop", "stream_finished"])
def test_late_followup(flow, monkeypatch, terminal):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    original = mw.backend.queue_message
    pending = []
    monkeypatch.setattr(mw.backend, "queue_message", lambda *a, **k: pending.append((a, k)))
    send_queue(mw, "迟到的续发")
    qtbot.waitUntil(lambda: len(pending) == 1)
    if terminal == "stop":
        mw._on_stop_clicked()
    else:
        engine.emit(terminal, "终态")
    qtbot.waitUntil(lambda: not mw.backend.session_snapshot(sid)["running"])
    qtbot.wait(50)
    args, kwargs = pending.pop()
    original(*args, **kwargs)
    qtbot.wait(180)
    actual = [text for text, _ in engine.sent]
    if engine.is_streaming:
        engine.emit("stream_finished", "结束")
    expected = ["第一问", "迟到的续发"] if terminal == "stream_finished" else ["第一问"]
    assert actual == expected
    if terminal != "stream_finished":
        assert_failed_entry(mw, sid, "迟到的续发")


@pytest.mark.parametrize("terminal", ["error", "stream_finished"])
def test_finish_before_acceptance_callback(flow, monkeypatch, terminal):
    mw, qtbot = flow["mw"], flow["qtbot"]
    receipts = []
    original = mw.backend.send_message_to_engine

    def defer_receipt(*args, _settled, **kwargs):
        def hold(*values):
            receipts.append(lambda: _settled(*values))

        return original(*args, _settled=hold, **kwargs)

    monkeypatch.setattr(mw.backend, "send_message_to_engine", defer_receipt)
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    qtbot.waitUntil(lambda: len(receipts) == 1)
    send_queue(mw, "回执之前排队")
    qtbot.waitUntil(lambda: bool(mw._pending_entries_for(sid)))
    engine.emit(terminal, "第一轮终态")
    qtbot.waitUntil(lambda: not mw.backend.session_snapshot(sid)["running"] or len(engine.sent) == 2)
    receipts.pop()()
    qtbot.wait(160)
    actual = [text for text, _ in engine.sent]
    if engine.is_streaming:
        engine.emit("stream_finished", "结束")
    expected = ["第一问", "回执之前排队"] if terminal == "stream_finished" else ["第一问"]
    assert actual == expected
    if terminal == "error":
        assert_failed_entry(mw, sid, "回执之前排队")


def assert_failed_entry(mw, sid, text):
    entries = mw._pending_entries_for(sid)
    assert [(entry["text"], entry["state"]) for entry in entries] == [(text, "failed")]


def test_finish_does_not_consume_new_draft_and_attachment(flow, monkeypatch, tmp_path):
    mw, qtbot = flow["mw"], flow["qtbot"]
    _, engine = _start_first_turn(flow, monkeypatch)
    send_queue(mw, "第二条")
    mw.input_area.setPlainText("新草稿")
    attachment = tmp_path / "下一问.txt"
    attachment.touch()
    assert mw._add_attachment(str(attachment))
    engine.emit("stream_finished", "第一轮终态")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    assert [text for text, _ in engine.sent] == ["第一问", "第二条"]
    assert mw.input_area.toPlainText() == "新草稿"
    assert str(attachment) in mw._attachments
    mw._clear_attachments()
    engine.emit("stream_finished", "结束")
