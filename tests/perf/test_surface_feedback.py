"""窗口内过渡的绘制和重排成本。用 QT_SCALE_FACTOR=2 复测高分屏。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.qt.dialogs import Dialog
from plugins.qt_frontend.qt.info_bar import InfoBar
from plugins.qt_frontend.utils.design_tokens import Animations

pytestmark = pytest.mark.perf


def test_mask_frames(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(1440, 900)
    host.show()
    dialog = Dialog("移除项目", "此操作会将项目从列表中移除，保留本地文件。", host)
    dialog.show()
    qapp.processEvents()
    dialog._fade.pause()
    samples = []
    for i in range(35):
        start = perf_counter_ns()
        dialog._fade.setCurrentTime(round(dialog._fade.duration() * (1 + i % 9) / 10))
        frame = host.grab()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert not frame.isNull()
    _report("弹窗过渡整窗抓图", samples[5:])


def test_notification_stack(qtbot, qapp):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(1120, 820)
    host.show()
    bars = [InfoBar.info("任务完成", f"更新了第 {i} 个文件", duration=-1, parent=host) for i in range(8)]
    samples = []
    for i in range(35):
        start = perf_counter_ns()
        bars.pop(0).close()
        bars.append(InfoBar.success("已保存", f"更新了第 {i} 个文件", duration=-1, parent=host))
        samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _report("八条通知首尾进出", samples[5:])


def test_notification_paint(qtbot, qapp):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    host.show()
    bars = [InfoBar.info("正在导入", f"正在处理第 {i} 个文件", duration=-1, parent=host) for i in range(8)]
    qapp.processEvents()
    samples = []
    for _ in range(35):
        start = perf_counter_ns()
        for bar in bars:
            assert not bar.grab().isNull()
        samples.append((perf_counter_ns() - start) / 1e6)
    _report("八条通知重绘", samples[5:])


@pytest.mark.parametrize("only_with_text", [False, True])
def test_toolbar_tooltip_setup(qapp, only_with_text):
    from plugins.qt_frontend.widgets.simple_hover_tooltip import batch_install_hover_tooltips, get_hover_filter

    samples = []
    for _ in range(35):
        host = QWidget()
        children = [QWidget(host) for _ in range(105)]
        # 28 个控件设置文字时已自动接管，剩下的 77 个仅负责布局。
        for child in children[:28]:
            child.setToolTip("打开会话")
        start = perf_counter_ns()
        batch_install_hover_tooltips(host, only_with_text=only_with_text)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert sum(get_hover_filter(child) is not None for child in children) == (28 if only_with_text else 105)
        host.deleteLater()
        QCoreApplication.sendPostedEvents(host, QEvent.Type.DeferredDelete)
    _report("工具栏按需补装" if only_with_text else "工具栏全量安装", samples[5:])


def _report(name, samples):
    print(f"{name} P50 {median(samples):.3f} ms  P95 {sorted(samples)[round(0.95 * (len(samples) - 1))]:.3f} ms")
