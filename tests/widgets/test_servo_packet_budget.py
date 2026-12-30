"""Servo 管道的分帧调度、像素所有权和退出顺序。"""

import pytest
from PyQt5.QtCore import QObject, QProcess

from plugins.qt_frontend.widgets import servo_view


def _wire(view, payload, width=0, height=0):
    args = (len(payload), width, height)
    if view._view_id:
        return view._process._header.pack(view._view_id, *args) + payload
    return view._header.pack(*args) + payload


@pytest.fixture(params=[False, True], ids=["standalone", "shared"])
def receiver(request, qtbot, monkeypatch):
    owner = QObject() if request.param else None
    view = servo_view.ServoView(chat_owner=owner, transparent=True)
    qtbot.addWidget(view)
    pending = []
    process = view._process

    def read():
        data = b"".join(pending)
        pending.clear()
        return data

    monkeypatch.setattr(process, "readAllStandardOutput", read)
    monkeypatch.setattr(servo_view, "_PACKET_BUDGET_NS", 0)
    if isinstance(process, servo_view._ChatServoProcess):
        receive, finish = process._route_packets, process._on_finished
    else:
        receive, finish = view._read, view._finished
    yield view, pending, receive, finish
    view.shutdownRenderer()


def test_packet_burst_resumes_in_order_with_fragment_and_new_arrival(receiver, qtbot, monkeypatch):
    view, pending, receive, _ = receiver
    events = []
    monkeypatch.setattr(view, "_dispatch", lambda event: events.append(event["n"]))
    packets = [_wire(view, b'{"n":%d}' % i) for i in range(5)]
    pending.append(b"".join(packets[:3]) + packets[3][:-2])
    receive()
    assert events == [0]
    pending.append(packets[3][-2:] + packets[4])
    receive()
    assert events == [0]
    qtbot.waitUntil(lambda: events == list(range(5)))


def test_partial_packet_waits_for_data_without_scheduling_a_timer(receiver, monkeypatch):
    view, pending, receive, _ = receiver
    events = []
    monkeypatch.setattr(view, "_dispatch", lambda event: events.append(event["n"]))
    last = _wire(view, b'{"n":1}')
    pending.append(_wire(view, b'{"n":0}') + last[:-1])
    receive()
    assert events == [0]
    owner = view._process if view._view_id else view
    assert "_packet_timer" not in owner.__dict__
    pending.append(last[-1:])
    receive()
    assert events == [0, 1]


def test_finish_drains_queued_packets_before_failure(receiver, monkeypatch):
    view, pending, receive, finish = receiver
    events = []
    monkeypatch.setattr(view, "_dispatch", lambda event: events.append(event["n"]))
    monkeypatch.setattr(view, "_fail", lambda error: events.append("exit"))
    pending.append(_wire(view, b'{"n":0}') + _wire(view, b'{"n":1}'))
    receive()
    assert events == [0]
    finish(1, QProcess.ExitStatus.NormalExit)
    assert events == [0, 1, "exit"]


def test_shutdown_cancels_pending_delivery(receiver, qtbot, monkeypatch):
    view, pending, receive, _ = receiver
    seen = []
    monkeypatch.setattr(view, "_dispatch", seen.append)
    pending.append(_wire(view, b'{"n":1}') * 3)
    receive()
    view.shutdownRenderer()
    qtbot.wait(15)
    assert seen == [{"n": 1}]


def test_large_frame_handoff_keeps_qimage_and_next_packet(receiver, qtbot, monkeypatch):
    view, pending, receive, _ = receiver
    sent = []
    monkeypatch.setattr(view, "_send", sent.append)
    pixels = bytes((12, 34, 56, 255)) * 512 * 256
    pending.append(_wire(view, pixels, 512, 256) + _wire(view, b'{"event":"title","title":"ok"}'))
    receive()
    assert sent == ["presented"]
    assert view.title() == ""
    qtbot.waitUntil(lambda: view.title() == "ok")
    assert view._image.constBits().asstring(len(pixels)) == pixels


def test_take_packet_only_copies_short_tail():
    frame = bytes(1024 * 1024)
    buffer = bytearray(b"HEAD" + frame + b"partial")
    payload, tail = servo_view._take_packet(buffer, 4, len(frame) + 4, True)
    assert isinstance(payload, memoryview) and payload.obj is buffer
    assert payload == frame
    tail.extend(b"data")
    assert tail == b"partialdata" and payload == frame
