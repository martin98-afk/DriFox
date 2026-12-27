"""保留一个聊天页面，模拟切换会话时反复创建和销毁其余页面。"""

import sys

import psutil
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget
import pytest

from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(sys.platform != "win32" or servo_host_path() is None, reason="需要 Windows Servo 宿主"),
]


def test_shared_host_releases_closed_views(qtbot, monkeypatch):
    monkeypatch.setenv("DRIFOX_SERVO_GRAPHICS", "warp")
    owner = QWidget()
    qtbot.addWidget(owner)

    def open_view(color):
        view = ServoView(owner, transparent=True, chat_owner=owner)
        view.resize(1000, 800)
        with qtbot.waitSignal(view.loadFinished, timeout=15000) as loaded:
            view.setHtml(f"<body style='background:{color}'>会话测试</body>")
        assert loaded.args == [True]
        qtbot.waitUntil(lambda: not view._image.isNull() and view._image.pixelColor(50, 50).name() == color)
        return view

    kept = open_view("#cc0000")
    host = kept._process
    process = psutil.Process(int(host.processId()))

    def cycle(count):
        for _ in range(count):
            temporary = open_view("#0066ff")
            assert temporary._process is host
            temporary.shutdownRenderer()
            temporary.deleteLater()
        # 通过同一条命令管道确认宿主已处理最后一个 close_view。
        results = []
        kept.requestDebugStats(results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        assert [v["view_id"] for v in results[0]["views"]] == [kept._view_id]
        qtbot.wait(300)
        return process.num_handles(), process.memory_info().private / 2**20

    try:
        handles, private = cycle(4)
        final_handles, final_private = cycle(20)
        print(f"Servo handles {handles} -> {final_handles}, private {private:.1f} -> {final_private:.1f} MiB")
        # 必须实际重绘，避免只看到 Qt 端缓存的旧帧。
        kept.runJavaScript("document.body.style.background='#00cc00'")
        qtbot.waitUntil(lambda: kept._image.pixelColor(50, 50).name() == "#00cc00", timeout=5000)
        # 留足分配器和后台线程波动空间。旧版每轮泄漏约 24 个句柄。
        assert final_handles - handles < 64
        assert final_private - private < 128
    finally:
        kept.shutdownRenderer()
        qtbot.waitUntil(lambda: sip.isdeleted(host) or host.state() == host.NotRunning, timeout=10000)
