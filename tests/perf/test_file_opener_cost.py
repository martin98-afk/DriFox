"""默认程序关联的首次查找，分别记录主线程工作量与图标完成时间。"""

from importlib import import_module
from time import perf_counter_ns, thread_time_ns

import pytest
from PyQt5.QtCore import QEventLoop, QPoint, Qt, QTimer

pytestmark = pytest.mark.perf


def test_preview_application_icon(qapp, qtbot, tmp_path):
    preview = import_module("plugins.file-tree.ui.preview")
    page = preview.FilePreviewPage()
    qtbot.addWidget(page)
    page.set_colors({"font_family": qapp.font().family()})
    page.resize(480, 400)
    page.show()
    qapp.processEvents()
    page._path = str(tmp_path / "code.py")
    loop = QEventLoop()
    pulse = QTimer()
    pulse.setTimerType(Qt.PreciseTimer)
    ticks = []

    def observe():
        ticks.append(perf_counter_ns())
        if getattr(page, "_opener_job", None) is None:
            loop.quit()

    pulse.timeout.connect(observe)
    start = perf_counter_ns()
    ticks.append(start)
    pulse.start(8)
    cpu = thread_time_ns()
    page._refresh_opener_icon(page._path)
    if getattr(page, "_opener_job", None) is not None:
        QTimer.singleShot(30000, loop.quit)
        loop.exec_()
    elapsed = (thread_time_ns() - cpu) / 1e6
    ticks.append(perf_counter_ns())
    pulse.stop()
    assert getattr(page, "_opener_ext", ".py") == ".py"
    assert not page._open_with_btn.icon().isNull()
    gap = max(b - a for a, b in zip(ticks, ticks[1:])) / 1e6
    print(
        f"默认程序图标 主线程 CPU {elapsed:.3f} ms，最长心跳间隔 {gap:.2f} ms，"
        f"含等待 {(ticks[-1] - start) / 1e6:.2f} ms"
    )


def test_open_with_menu_ready(qapp, qtbot, tmp_path, monkeypatch):
    """单独运行以测进程冷开。只计入默认操作可点击前的同步工作。"""
    cards = import_module("plugins.file-tree.ui.cards")
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    card._colors["font_family"] = qapp.font().family()
    card.show()
    qapp.processEvents()
    file = tmp_path / "a.py"
    file.write_bytes(b"hello")
    observed = []
    original = card._style_menu

    def style(menu):
        original(menu)

        def on_show():
            observed.append(((perf_counter_ns() - start) / 1e6, (thread_time_ns() - cpu) / 1e6))
            QTimer.singleShot(100, menu.close)

        menu.aboutToShow.connect(on_show)

    monkeypatch.setattr(card, "_style_menu", style)
    try:
        for path in (file, tmp_path):
            start = perf_counter_ns()
            cpu = thread_time_ns()
            card._show_open_with_menu(str(path), QPoint(200, 100))
    finally:
        card._cleanup_worker()
    assert len(observed) == 2
    for target, (wall, cpu) in zip(("文件", "目录"), observed):
        print(f"{target}打开方式菜单 即将显示耗时 {wall:.3f} ms，主线程 CPU {cpu:.3f} ms")
