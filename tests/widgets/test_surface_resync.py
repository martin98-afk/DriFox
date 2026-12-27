"""隐藏期间尺寸变化后，Servo 按最终视口布局。"""

import pytest

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.servo_view import servo_host_path


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_show_after_hidden_resize_keeps_final_geometry(qtbot):
    viewer = CodeWebViewer()
    qtbot.addWidget(viewer)
    viewer.resize(400, 220)
    viewer.show()
    qtbot.waitUntil(lambda: viewer._is_js_ready)
    viewer.hide()
    viewer.resize(320, 140)
    viewer.show()
    qtbot.waitUntil(lambda: viewer._run_js_sync("innerWidth") == 320)
    assert viewer.height() == 140
