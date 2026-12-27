"""离屏对照同一批本地页面在独立与共享 Servo 宿主下的 RSS。"""

import argparse
import os
from pathlib import Path
import sys
import tempfile
import time

import psutil
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def wait_until(check):
    deadline = time.monotonic() + 30
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError("Servo 宿主未按时完成")
        QTest.qWait(10)


def measure(count, shared):
    from plugins.qt_frontend.widgets.servo_view import ServoView

    owner = QWidget()
    owner.show()
    views, loaded = [], []
    try:
        for i in range(count):
            view = ServoView(owner, transparent=True, chat_owner=owner if shared else None)
            views.append(view)
            view.resize(400, 160)
            view.show()
            view.loadFinished.connect(loaded.append)
            view.setHtml(f"<body>{i}" + "<p>示例正文</p>" * 50)
        wait_until(lambda: len(loaded) == count)
        if not all(loaded):
            raise RuntimeError("页面加载失败")
        QTest.qWait(500)
        pids = {int(view._process.processId()) for view in views}
        rss = sum(psutil.Process(pid).memory_info().rss for pid in pids) / 2**20
        print(f"{count} 页，{len(pids)} 个宿主，RSS 合计 {rss:.1f} MiB")
    finally:
        owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    wait_until(lambda: all(not psutil.pid_exists(pid) for pid in pids))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--views", type=int, default=8)
    args = parser.parse_args()
    if args.views < 1:
        parser.error("--views 必须大于零")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory(prefix="drifox-servo-probe-") as directory:
        os.environ["DRIFOX_DATA_DIR"] = directory
        app = QApplication([])
        for shared in (False, True):
            measure(args.views, shared)
