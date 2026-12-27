"""大图切换和画笔拖动。记录同步派发、成图等待和逐次处理事件的用时。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEvent, QEventLoop, QObject, QPointF, Qt, QTimer
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.image_gallery import PreviewImage
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox

pytestmark = pytest.mark.perf


def test_preview_large_images(qapp, qtbot, tmp_path):
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(1440, 980)
    parent.show()
    pix = QPixmap(3840, 2160)
    pix.fill(Qt.white)
    gallery = [PreviewImage(pixmap=pix)]
    for i, color in enumerate([Qt.red, Qt.blue, Qt.green]):
        path = str(tmp_path / f"{i}.png")
        other = QPixmap(pix.size())
        other.fill(color)
        assert other.save(path)
        gallery.append(PreviewImage(path=path))

    view = ImageLightbox(pix, parent, annotation_dir=tmp_path, gallery=gallery)
    view.show()
    qapp.processEvents()
    dispatch, landed = [], []
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    class Observer(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint and obj.index == target:
                loop.quit()
            return False

    spy = Observer(view)
    view.installEventFilter(spy)
    for i in range(1, 8):
        target = i % len(gallery)
        start = perf_counter()
        assert view.step(1)
        dispatch.append((perf_counter() - start) * 1000)
        # 等目标图的实际绘制事件返回，避免 waitUntil 的 10ms 轮询混入解码耗时。
        timeout.start(5000)
        loop.exec_()
        assert timeout.isActive()
        timeout.stop()
        assert view.index == target
        landed.append((perf_counter() - start) * 1000)
    print(f"4K 切图 派发中位 {median(dispatch):.3f} ms  含等待中位 {median(landed):.2f} ms")
    view.removeEventFilter(spy)
    toolbar = view.annotations
    toolbar.toggle.click()
    toolbar.select_tool("pen")
    qapp.processEvents()
    start = view.origin + QPointF(50, 80)
    toolbar.press_at(start)
    samples = []
    for i in range(1, 121):
        t = perf_counter()
        toolbar.move_to(start + QPointF(i * 3, 10 * (i % 7)))
        qapp.processEvents()
        samples.append((perf_counter() - t) * 1000)
    toolbar.release_at(start + QPointF(361, 25))
    assert len(toolbar.marks) == 1
    print(f"4K 连续标注 中位 {median(samples):.3f} ms  P95 {sorted(samples)[113]:.3f} ms")
    t = perf_counter()
    toolbar.apply_button.click()
    print(f"4K 保存派发 {(perf_counter() - t) * 1000:.2f} ms")
    qtbot.waitUntil(lambda: bool(toolbar.output_path), timeout=5000)
    print(f"4K 保存含等待 {(perf_counter() - t) * 1000:.2f} ms")
    assert view.result() == view.Accepted
    view.close()
