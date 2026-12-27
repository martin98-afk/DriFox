"""只在明确提供可信插件副本时，验证原生视图和业务进程的分工。"""

import os
from pathlib import Path

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QPushButton

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils import theme_mode


@pytest.mark.ui
@pytest.mark.parametrize("name", ["game2048", "breakout"])
def test_worker_in_desktop(ui_app, qtbot, name):
    root = os.environ.get("DRIFOX_TEST_TRUSTED_WORKER_ROOT")
    if not root:
        pytest.skip("使用 DRIFOX_TEST_TRUSTED_WORKER_ROOT 指定可信的原生插件目录")
    path = Path(root) / name
    registry = UIPluginRegistry.get_instance()
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    original, mode = tm.size(), theme_mode.current_mode()
    preview = os.environ.get("DRIFOX_TEST_CARD_PREVIEW") == "1"
    try:
        theme_mode.set_mode("light", save=False)
        tm.resize(1080, 780)
        assert registry.load_plugin(name, path)
        registry.toggle_floating_card(name)
        card = registry.get_floating_card_widget(name)
        group = registry._native_views[name]
        port = next(iter(group.ports))
        qtbot.waitUntil(lambda: port.active is None and not port.pending, timeout=6000)
        assert not port.error and port.supervisor._current.process.pid != os.getpid()
        assert name not in registry._isolated_ui and not hasattr(card, "_frame")
        assert card.thread() == QApplication.instance().thread() and card.findChildren(QPushButton)

        def capture(tag):
            folder = os.environ.get("DRIFOX_SELFTEST_OUTPUT")
            if folder:
                region = QRect(card.mapTo(tm, QPoint()), card.size())
                assert tm.grab(region).save(str(Path(folder) / f"{name}-{tag}.png"))
                assert tm.grab().save(str(Path(folder) / f"{name}-{tag}-desktop.png"))

        for target, height in [("light", 0), ("light", 252), ("dark", 360), ("dark", 540)]:
            if target != theme_mode.current_mode():
                theme_mode.set_mode(target, save=False)
            if height:
                total = tm._chat_vsplitter.height()
                tm._chat_vsplitter.setSizes([max(10, total - height), height])
            qtbot.wait(350)
            assert card.isVisible()
            if preview and height:
                assert abs(card.height() - height) < 3
            capture(height)
        if name == "breakout":
            canvas = card._game_canvas
            assert canvas.size().width() == 400
            qtbot.mouseClick(canvas, Qt.LeftButton, pos=QPoint(160, 220))
            qtbot.waitUntil(lambda: card._state == "playing")
            # 暂停业务通信，不泵事件，检查指针输入能否直接更新本地绘图。
            with port.supervisor._calls:
                pos = QPointF(320, 175)
                QApplication.sendEvent(
                    canvas, QMouseEvent(QEvent.MouseMove, pos, pos, Qt.NoButton, Qt.NoButton, Qt.NoModifier)
                )
                immediate = canvas._paddle["x"] == 320 - canvas._paddle["width"] // 2
                print("POINTER", name, "before reply", immediate, "x", canvas._paddle["x"])
                if preview:
                    assert immediate
                    image = canvas.grab().toImage()
                    ratio = canvas.devicePixelRatioF()
                    assert image.pixelColor(round(320 * ratio), round(434 * ratio)).name() == "#64bfff"
                    capture("local")
            qtbot.waitUntil(lambda: card._pointer is None)
            assert canvas._paddle["x"] == 320 - canvas._paddle["width"] // 2
            qtbot.keyClick(canvas, Qt.Key_R)
            qtbot.waitUntil(lambda: card._state == "ready")
        else:
            before = card.dump_live()["grid"]
            key = Qt.Key_Left if all(row[:3] == [0, 0, 0] for row in before) else Qt.Key_Right
            if any(row[2] and row[3] for row in before):
                key = Qt.Key_Left
            qtbot.keyClick(card, key)
            qtbot.waitUntil(lambda: card.dump_live()["grid"] != before)
        print("NATIVE", name, "host", os.getpid(), "worker", port.supervisor._current.process.pid)
    finally:
        registry.unload_plugin(name)
        theme_mode.set_mode(mode, save=False)
        tm.resize(original)
        qtbot.waitUntil(tm._global_bottom_container.isHidden)
