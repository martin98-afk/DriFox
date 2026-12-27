"""用实际插件扩展页的虚拟列表核对滚轮滚动期间的覆盖滑块。"""

from time import perf_counter

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_plugin_hub import hub  # noqa: F401


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_virtual_grid_thumb_tracks_scroll(hub, qtbot, qapp):
    payload = hub.page._payload()
    payload["entries"] = [
        dict(payload["entries"][0], id=f"card:{i}", key=f"card-{i}", title=f"测试插件 {i}") for i in range(120)
    ]
    hub.page.emit("entries", payload)
    qtbot.waitUntil(lambda: hub.js("!!document.querySelector('.hub-grid.list-virtual')"))
    geometry = hub.js("""(() => {
        const node = document.querySelector('.hub-grid');
        node.style.setProperty('--drifox-scrollbar-thumb','#fa0471');
        node.style.setProperty('--drifox-scrollbar-size','10px');
        const box = node.getBoundingClientRect();
        return [box.right, box.top, node.clientHeight, node.scrollHeight];
    })()""")
    right, top, height, extent = geometry
    assert extent > 6000 and height > 120
    view = hub.page.view.focusProxy()
    point = QPointF(112, top + 90)
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, point, Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    ratio = view.devicePixelRatioF()
    x = round((right - 5) * ratio)

    def marker():
        image = view._image
        if not image.isNull():
            for dy in range(0, 100, 2):
                if image.pixelColor(x, round((top + dy) * ratio)).name() == "#fa0471":
                    return dy
        return None

    qtbot.waitUntil(lambda: marker() is not None, timeout=3000)
    origin = marker()
    offsets = []
    start = perf_counter()
    for _ in range(32):
        wheel = QWheelEvent(point, point, QPoint(0, -40), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        qapp.sendEvent(view, wheel)
        qtbot.wait(10)
        pos = marker()
        if pos is not None and (not offsets or offsets[-1][1] != pos):
            offsets.append((round((perf_counter() - start) * 1000), pos))
    qtbot.wait(250)
    distance = hub.js("document.querySelector('.hub-grid').scrollTop")
    print("虚拟列表滑块", geometry, offsets, distance, flush=True)
    assert distance == 1280
    assert len(offsets) >= 3 and offsets[-1][1] > origin + 12
    assert abs(offsets[-1][1] - marker()) <= 16
