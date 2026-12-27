"""用宿主的写入方式检查共享帧换代、区域复制和映射释放。"""

import mmap
import sys

import pytest

from plugins.qt_frontend.widgets import servo_view

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS 的文件共享帧")


@pytest.fixture
def view(qtbot, monkeypatch):
    from PyQt5.QtCore import QProcess

    widget = servo_view.ServoView()
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget._process, "state", lambda: QProcess.Running)
    monkeypatch.setattr(widget, "_send", lambda *args, **kwargs: None)
    yield widget
    widget._release_frame_mapping()


def test_mac_frame_uses_readonly_qt_map_and_copies_dirty_columns(view, monkeypatch):
    def slow_path(*args, **kwargs):
        pytest.fail("正常建帧不应回到 Python 文件映射")

    monkeypatch.setattr(mmap, "mmap", slow_path)
    view._resize_frame_mapping(24)
    mapping = view._frame_mapping
    assert memoryview(mapping).readonly
    with open(view._frame_name, "r+b", buffering=0) as writer:
        writer.write(bytes([20, 32, 60, 255]) * 6)
        assert mapping[:4] == bytes([20, 32, 60, 255])
        view._present_frame(mapping, 3, 2, generation=1)
        writer.seek(0)
        writer.write(bytes([80, 90, 40, 255]) * 6)
        view._present_frame(mapping, 3, 2, first=0, end=2, first_col=1, end_col=2, generation=1)
    view._resize_frame_mapping(1024)
    assert view._frame_mapping is not mapping and mapping.closed
    assert view._image.pixelColor(1, 1).getRgb() == (80, 90, 40, 255)
    assert view._image.pixelColor(0, 0).getRgb() == (20, 32, 60, 255)


def test_close_with_exported_buffer_keeps_reader_valid(view):
    view._resize_frame_mapping(64)
    mapping = view._frame_mapping
    reader = memoryview(mapping)[1:4]
    view._resize_frame_mapping(0)
    assert mapping.closed and view._frame_mapping is None
    assert bytes(reader) == bytes(3)
    with pytest.raises(ValueError):
        memoryview(mapping)
    reader.release()
    mapping.close()


def test_qt_map_failure_falls_back_to_mmap(view, monkeypatch):
    from PyQt5.QtCore import QFile

    monkeypatch.setattr(QFile, "map", lambda *args: None)
    view._resize_frame_mapping(64)
    assert isinstance(view._frame_mapping, mmap.mmap)
    assert memoryview(view._frame_mapping).readonly
