"""原生绘制带只确认偏移时，不得把首张透明画布当成历史正文。"""

from PyQt5.QtCore import QTimer
from PyQt5.QtGui import QImage

from plugins.qt_frontend.widgets.servo_view import ServoView
from tests.widgets.test_servo_band_switch import _viewer_stub


def test_history_first_band_waits_for_content(qapp, monkeypatch):
    sent, committed = [], []
    timer = QTimer()
    timer.setSingleShot(True)
    timer.start(400)
    view = _viewer_stub(
        _is_history=True,
        _image=QImage(8, 80, QImage.Format_RGBA8888_Premultiplied),
        _band_pending=11,
        _received_band=11,
        _band_guard_timer=timer,
        _send=sent.append,
        _sync_visible_band=lambda: None,
        devicePixelRatioF=lambda: 2,
    )
    monkeypatch.setattr(ServoView, "_present_frame", lambda self, *a, **kw: committed.append(kw["generation"]))
    frame = bytes(8 * 90 * 4)
    # 映射可能比当前绘制带大，未使用的旧行不能算进有效帧。
    view._present_frame(frame + b"old!", 8, 90, generation=2)
    assert sent == ["presented"] and not committed
    assert view._band_pending == 11 and view._paint_y == 0 and timer.isActive()
    view._present_frame(frame[:-4] + bytes((48, 65, 72, 255)), 8, 90, generation=2)
    assert committed == [2]
    assert view._band_pending is None and view._paint_y == 400 and not timer.isActive()
