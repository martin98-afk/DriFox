"""验证脚本传输的消息边界和共享帧的物理像素。"""

import json
import math

import pytest
from PyQt5.QtCore import QProcess
from PyQt5.QtGui import QImage

from plugins.qt_frontend.widgets.servo_view import ServoView


@pytest.mark.parametrize("view_id", [0, 57])
def test_commands_keep_one_line_and_flush_history_before_callbacks(qtbot, monkeypatch, view_id):
    view = ServoView()
    qtbot.addWidget(view)
    packets = []
    scripts = ['render("🦊", "<em>消息</em>");\n', '\u2028\r\n\t\x00\\"']
    with monkeypatch.context() as patch:
        patch.setattr(view._process, "state", lambda: QProcess.ProcessState.Running)
        patch.setattr(view._process, "write", packets.append)
        patch.setattr(view, "_view_id", view_id)
        view._history_scripts = scripts.copy()
        view._send("evaluate", id=11, script="return 42")
        view._send("user_content", scripts=scripts, styles=["body { color: red }"])
        view._send("presented")
        view._send("evaluate", id=2**80, script="1")
        view._send("focus", focused=True)
    expected = [
        dict(command="evaluate_batch", scripts=scripts),
        dict(command="evaluate", id=11, script="return 42"),
        dict(command="user_content", scripts=scripts, styles=["body { color: red }"]),
        dict(command="presented"),
        dict(command="evaluate", id=2**80, script="1"),
        dict(command="focus", focused=True),
    ]
    if view_id:
        for packet in expected:
            packet["view_id"] = view_id
    assert all(data.endswith(b"\n") and data.count(b"\n") == 1 for data in packets)
    assert [json.loads(data) for data in packets] == expected


@pytest.mark.parametrize("ratio", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("native", [False, True])
def test_row_copy_preserves_previous_frame_and_pixel_format(qtbot, monkeypatch, ratio, native):
    view = ServoView()
    qtbot.addWidget(view)
    updates, sent = [], []
    monkeypatch.setattr(view, "devicePixelRatioF", lambda: ratio)
    monkeypatch.setattr(view, "_send", sent.append)
    monkeypatch.setattr(view, "update", lambda *args: updates.append(args))
    width, height = 11, 8
    stride = width * 4
    first, end = 2, 5
    initial = bytes([27, 38, 41, 255]) * width * height
    pixels = bytearray(initial)
    with monkeypatch.context() as patch:
        patch.setattr(view, "_frame_mapping", pixels)
        patch.setattr(view, "_native_rows", native, raising=False)
        view._present_frame(pixels, width, height, generation=2)
        previous = QImage(view._image)
        changes = bytes([10, 20, 30, 80]) * width * height
        pixels[:] = changes
        updates.clear()
        view._present_frame(pixels, width, height, first, end, 2)
        pixels[:] = bytes(len(pixels))
    top = math.floor(first / ratio)
    assert updates == [(0, top, math.ceil(width / ratio), math.ceil(end / ratio) - top)]
    assert sent == ["presented", "presented"]
    assert view._image.devicePixelRatioF() == ratio
    old_bits, new_bits = previous.constBits(), view._image.constBits()
    assert old_bits is not None and new_bits is not None
    assert old_bits.asstring(len(initial)) == initial
    expected = initial[: first * stride] + changes[first * stride : end * stride] + initial[end * stride :]
    assert new_bits.asstring(len(initial)) == expected


def test_precise_input_keeps_packet_boundaries_and_order(qtbot, monkeypatch):
    from PyQt5.QtCore import QPointF

    view = ServoView()
    qtbot.addWidget(view)
    packets = []
    with monkeypatch.context() as patch:
        patch.setattr(view._process, "state", lambda: QProcess.Running)
        patch.setattr(view._process, "write", packets.append)
        patch.setattr(view, "_view_id", 9)
        patch.setattr(view, "devicePixelRatioF", lambda: 1.25)
        patch.setattr(view, "_paint_y", 170)
        point = QPointF(20.5, 205.75)
        view._send_pointer("move", point)
        view._send_pointer("wheel", point, dx=-0.5, dy=1.5)
        view._send("composition", state="Update", data="中文🦊\n输入")
        view._send("key", key="v", paste_text="多行\r\n内容")
        view._send("resize", width=1200, height=800, scale=1.25)
    assert all(packet.endswith(b"\n") and packet.count(b"\n") == 1 for packet in packets)
    assert [json.loads(packet) for packet in packets] == [
        dict(view_id=9, command="move", x=25.625, y=44.6875),
        dict(view_id=9, command="wheel", x=25.625, y=44.6875, dx=-0.5, dy=1.5),
        dict(view_id=9, command="composition", state="Update", data="中文🦊\n输入"),
        dict(view_id=9, command="key", key="v", paste_text="多行\r\n内容"),
        dict(view_id=9, command="resize", width=1200, height=800, scale=1.25),
    ]


def test_retired_view_skips_pixels_before_next_packet(qtbot):
    from types import SimpleNamespace
    from weakref import ref

    from plugins.qt_frontend.widgets.servo_view import _ChatServoProcess

    copied = []

    class Buffer(bytearray):
        def __getitem__(self, key):
            data = super().__getitem__(key)
            copied.append(len(data))
            return data

    view = ServoView()
    qtbot.addWidget(view)
    header = _ChatServoProcess._header
    frame = bytes(4 * 256 * 256)
    title = b'{"event":"title","title":"next"}'
    stream = header.pack(1, len(frame), 256, 256) + frame + header.pack(2, len(title), 0, 0) + title
    pending = iter((stream[:-4], stream[-4:]))
    host = SimpleNamespace(
        _header=header, buffer=Buffer(), views={2: ref(view)}, readAllStandardOutput=lambda: next(pending)
    )
    _ChatServoProcess._route_packets(host)
    assert not copied
    _ChatServoProcess._route_packets(host)
    assert copied == [len(title)]
    assert not host.buffer and view.title() == "next"
