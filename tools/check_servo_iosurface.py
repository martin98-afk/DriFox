"""独立验证 macOS 共享纹理、混合传输和回退。仅用不显示到屏幕的 Qt 控件。"""

import os
import sys
import tempfile
import time

from PyQt5.QtCore import QEventLoop, Qt
from PyQt5.QtWidgets import QApplication, QWidget


def wait_for(app, predicate):
    deadline = time.monotonic() + 12
    while not predicate():
        if time.monotonic() >= deadline:
            raise TimeoutError("未收到预期的 Servo 画面，请检查宿主版本、Qt 后端与共享纹理设置")
        app.processEvents(QEventLoop.AllEvents, 10)
        time.sleep(0.01)


def main():
    if sys.platform != "darwin":
        raise SystemExit("IOSurface 验证仅适用于 macOS")
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    app = QApplication([])
    if app.platformName() != "cocoa":
        raise SystemExit("验证需要 Cocoa，不能在 pytest 或 offscreen 模式中运行")

    from plugins.qt_frontend.widgets.servo_view import ServoView

    parent = QWidget()
    parent.setAttribute(Qt.WA_DontShowOnScreen)
    parent.setAttribute(Qt.WA_ShowWithoutActivating)
    parent.resize(560, 160)
    views = [ServoView(parent, transparent=True, chat_owner=parent) for _ in range(2)]
    first, second = views
    for index, view in enumerate(views):
        view.setGeometry(280 * index, 0, 180, 96)
    parent.show()

    def matches(view, rgb):
        widget = view._surface_widget
        if widget is None or not widget.isValid():
            return False
        # 只在检查时读取 Qt 已合成的 FBO。正常显示没有这个读回操作。
        image = widget.grabFramebuffer()
        return (
            image.width() == round(view.width() * view.devicePixelRatioF())
            and image.pixelColor(0, 0).name() == rgb
            and image.pixelColor(0, image.height() - 1).alpha() == 0
        )

    try:
        for view, color in zip(views, ("#ee1144", "#119955"), strict=True):
            view.setHtml(f'<!doctype html><body style="margin:0"><div style="background:{color};height:16px"></div>')
        wait_for(app, lambda: matches(first, "#ee1144") and matches(second, "#119955"))
        first.runJavaScript('document.querySelector("div").style.background="#112233"')
        wait_for(app, lambda: matches(first, "#112233"))
        first.resize(236, 122)
        wait_for(app, lambda: matches(first, "#112233"))
        first.hide()
        first.show()
        wait_for(app, lambda: matches(first, "#112233"))
        stats = []
        first.requestDebugStats(stats.append)
        wait_for(app, lambda: stats)
        entries = stats[0]["views"]
        assert len(entries) == 2
        assert all(
            item["iosurface"] and not item["readback_bytes"] and not item["frame_buffer_bytes"] for item in entries
        )
        shots = []
        first.captureFrame(shots.append)
        wait_for(app, lambda: shots)
        assert shots[0].pixelColor(0, 0).name() == "#112233"

        # 模拟一个接收端失效，其他视图仍应能继续使用共享纹理。
        first._surface_receiver.close()
        first.runJavaScript('document.querySelector("div").style.background="#234567"')
        second.runJavaScript('document.querySelector("div").style.background="#445566"')
        wait_for(app, lambda: not first._image.isNull() and first._image.pixelColor(0, 0).name() == "#234567")
        assert first._surface_receiver is None
        wait_for(app, lambda: matches(second, "#445566"))
        print("通过双视图纹理、透明度、缩放、隐藏恢复、截图和单视图回退检查")
    finally:
        for view in views:
            view.shutdownRenderer()
        parent.close()
        app.processEvents()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        os.environ["DRIFOX_DATA_DIR"] = directory
        main()
