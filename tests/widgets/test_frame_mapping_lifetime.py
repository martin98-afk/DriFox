"""共享帧读取、局部更新及切页释放，使用宿主相同的文件写入方式。"""

import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QProcess

from plugins.qt_frontend.widgets import servo_view

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS 共享帧映射")


def _view(qtbot, monkeypatch):
    view = servo_view.ServoView()
    qtbot.addWidget(view)
    commands = []
    monkeypatch.setattr(view._process, "state", lambda: QProcess.Running)
    monkeypatch.setattr(view, "_send", lambda command, **kwargs: commands.append((command, kwargs)))
    view._frames_paused = False
    return view, commands


def test_frame_map_lifetime_and_native_dirty_columns(qtbot, monkeypatch):
    view, commands = _view(qtbot, monkeypatch)
    view._resize_frame_mapping(24)
    mapping = view._frame_mapping
    path = Path(view._frame_name)
    frame = dict(event="frame", width=3, height=2, generation=view._frame_generation, canvas=True, native_rows=True)
    red = bytes((0, 0, 255, 255))
    green = bytes((0, 255, 0, 255))
    with path.open("r+b", buffering=0) as writer:
        writer.write(red * 6)
        view._dispatch(frame)
        writer.seek(0)
        writer.write(green * 6)
        view._dispatch(dict(frame, first_row=1, first_col=1, end_col=2))
    assert view._image.pixelColor(1, 1).name() == "#00ff00"
    assert view._image.pixelColor(1, 0).name() == view._image.pixelColor(2, 1).name() == "#ff0000"
    assert [cmd for cmd, _ in commands].count("presented") == 2

    # 在回执的同一轮事件里调整尺寸。旧代次迟到时只能回执，不能读新页像素。
    view.framePresented.connect(lambda: view._resize_frame_mapping(48))
    view._dispatch(dict(frame, first_row=0, end_row=1, first_col=1, end_col=2))
    assert mapping.closed and not path.exists()
    assert view._image.pixelColor(1, 0).name() == "#00ff00"
    commands.clear()
    view._dispatch(frame)
    assert commands[-1][0] == "presented"
    assert view._image.pixelColor(0, 0).name() == "#ff0000"
    view._release_frame_mapping()
    assert view._frame_mapping is view._frame_file is None
