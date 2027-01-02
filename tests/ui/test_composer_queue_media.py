"""用真实窗口、队列服务和合成图片检查异步续发；只替换模型执行器。"""

import threading

import pytest
from PyQt5.QtGui import QImage

from plugins.qt_frontend.dependencies import base_settings
from tests.ui.test_unified_session_flow import flow as flow

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("action", ["edit", "remove", "downgrade", "stop", "fail"])
def test_busy_media_send(flow, tmp_path, monkeypatch, action):
    window, qtbot = flow["mw"], flow["qtbot"]
    window._create_new_session(force_in_place=True)
    sid = window._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    model = {"模型名称": "fixture", "声明_支持图像": True}
    monkeypatch.setattr(window, "_get_session_model_config", lambda _: model)
    path = str(tmp_path / "synthetic.png")
    image = QImage(8, 8, QImage.Format_RGB32)
    image.fill(0xFFFFFF00)
    assert image.save(path)
    window._on_send_clicked("首条")
    qtbot.waitUntil(lambda: bool(engine.sent))
    entered, release = threading.Event(), threading.Event()
    calls = []
    encode = window._encode_image_attachments_to_multimodal

    def delayed(**kwargs):
        calls.append((threading.current_thread() is threading.main_thread(), kwargs["session_id"]))
        entered.set()
        if not release.wait(5) or action == "fail":
            raise ValueError("synthetic failure")
        return encode(**kwargs)

    monkeypatch.setattr(window, "_encode_image_attachments_to_multimodal", delayed)
    try:
        window.input_area.setPlainText("看图")
        window.input_area.insert_attachments([path])
        window._on_send_clicked(inverse=base_settings().busy_enter_behavior.value != "queue")
        qtbot.waitUntil(entered.is_set)
        assert calls == [(False, sid)]
        first, = window._pending_entries_for(sid)
        window._on_queue_edit_requested(first["id"], "已改")
        window._schedule_busy_send("尾条", [], "queue", False)
        qtbot.waitUntil(lambda: len(window._pending_entries_for(sid)) == 2)
        last = window._pending_entries_for(sid)[1]
        assert not flow["svc"].snapshot(sid)["pending_turn_ids"]
        if action == "remove":
            window._on_queue_remove_requested(first["id"])
        elif action == "downgrade":
            model["声明_支持图像"] = False
        elif action == "stop":
            window._on_stop_clicked()
    finally:
        release.set()
    qtbot.waitUntil(lambda: sid not in window._queue_encoding)
    if action == "stop":
        assert not flow["svc"].snapshot(sid)["pending_turn_ids"]
        assert first["state"] == last["state"] == "failed"
        return
    if action == "fail":
        assert first["state"] == "failed" and first["text"] == "已改"
    expected = [last["id"]] if action in ("remove", "fail") else [first["id"], last["id"]]
    qtbot.waitUntil(lambda: flow["svc"].snapshot(sid)["pending_turn_ids"] == expected)
    if action == "edit":
        window._on_queue_edit_requested(first["id"], "复改")
    engine.emit("stream_finished", "完成")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    text, options = engine.sent[-1]
    if action == "edit":
        assert text == "复改"
        assert options["_user_content"][0] == {"type": "text", "text": text}
        assert options["_user_content"][1]["type"] == "image_ref"
    elif action == "downgrade":
        assert text == "已改\n" + path and not options.get("_user_content")
    else:
        assert text == "尾条"
    assert calls == [(False, sid)]
    engine.emit("stream_finished", "完成")
    if len(expected) == 2:
        qtbot.waitUntil(lambda: len(engine.sent) == 3)
        assert engine.sent[-1][0] == "尾条"
        engine.emit("stream_finished", "完成")


def test_mixed_media_edit_keeps_only_selected_files(flow, monkeypatch):
    window = flow["mw"]
    sid = "synthetic-background"
    calls = []

    def encode(**kwargs):
        calls.append(kwargs)
        return [{"type": "text", "text": "fake"}]

    from plugins.qt_frontend.dependencies import window_actions
    from plugins.qt_frontend.widgets.bottom_input_area import session_spans

    monkeypatch.setattr(window, "_encode_image_attachments_to_multimodal", encode)
    model = {"声明_支持图像": True}
    monkeypatch.setattr(window, "_get_session_model_config", lambda _: model)
    entry = {
        "text": "旧\nfile.txt",
        "session_id": sid,
        "image_paths": ["image.png"],
        "input_meta": {"_raw_input_text": "旧", "_input_attachments": ["image.png", "file.txt"]},
        "_prepared_media": ("foreign", ("image.png",), [{"type": "text", "text": "foreign"}]),
    }
    candidate = window_actions.edit_draft(entry, "新\nfile.txt", session_spans=session_spans)
    assert candidate["input_meta"]["_raw_input_text"] == "新"
    assert entry["input_meta"]["_raw_input_text"] == "旧"
    candidate = window_actions.edit_draft(candidate, "新", session_spans=session_spans)
    text, options = window._queue_payload(candidate)
    assert calls == [{"image_paths": ["image.png"], "session_id": sid, "model_name": "", "user_text": "新"}]
    assert options["_input_attachments"] == ["image.png"]
    model["声明_支持图像"] = False
    text, options = window._queue_payload(candidate)
    assert text == "新\nimage.png" and "_user_content" not in options and len(calls) == 1
