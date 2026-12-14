"""逐帧捕获历史页打开过程，定位白闪发生在哪一层。

分别抓两路：
- ``widget``：QWidget 渲染结果（含 Qt 侧底色 + ServoView 贴图）
- ``servo``：ServoView 当前持有的帧（Servo 子进程回传的像素）

每帧统计近白像素占比。白闪若来自 Servo 自身（WebRender 默认 clear color 是白，
CSS 应用前就会先 paint 白），widget 白占比升高的同时 servo 帧也是白的。
"""

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QTimer
from PyQt5.QtGui import QImage, QPainter
from PyQt5.QtWidgets import QApplication

SAMPLE_MS = 4
DURATION_MS = 3000


def white_ratio(image: QImage) -> float:
    """近白像素占比（亮度 > 235 且不透明）"""
    if image.isNull() or image.width() < 2 or image.height() < 2:
        return -1.0
    small = image.scaled(48, 48)
    total = 0
    white = 0
    for y in range(small.height()):
        for x in range(small.width()):
            color = small.pixelColor(x, y)
            if color.alpha() < 32:
                continue
            total += 1
            if color.red() > 235 and color.green() > 235 and color.blue() > 235:
                white += 1
    return (white / total) if total else -1.0


def main() -> int:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, root)
    sys.path.insert(0, os.path.join(root, "plugins", "history-manager"))

    from ui.history_web_page import HistoryPage

    app = QApplication.instance() or QApplication(sys.argv)
    page = HistoryPage()
    page.resize(420, 640)

    frames = []
    started = time.monotonic()

    def sample():
        elapsed = round((time.monotonic() - started) * 1000)
        servo = getattr(page.view, "_view", None)

        shot = QImage(page.size(), QImage.Format_ARGB32)
        shot.fill(0)
        painter = QPainter(shot)
        page.render(painter)
        painter.end()
        widget_white = white_ratio(shot)

        servo_white = -1.0
        if servo is not None:
            image = getattr(servo, "_image", None)
            if image is not None and not image.isNull():
                servo_white = white_ratio(image)

        frames.append((elapsed, widget_white, servo_white))

    timer = QTimer()
    timer.setInterval(SAMPLE_MS)
    timer.timeout.connect(sample)

    QTimer.singleShot(DURATION_MS, app.quit)
    timer.start()
    page.show()
    app.exec_()
    timer.stop()

    # 只打印发生变化的帧
    print(f"{'ms':>6}  {'widget白%':>9}  {'servo白%':>9}")
    last = None
    for elapsed, widget_white, servo_white in frames:
        key = (round(widget_white, 2), round(servo_white, 2))
        if key == last:
            continue
        last = key
        print(f"{elapsed:6d}  {widget_white*100:9.1f}  {servo_white*100:9.1f}")

    peak = max((w for _, w, _ in frames), default=0.0)
    print(f"\n采样帧数={len(frames)}  widget 最高白占比={peak*100:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
