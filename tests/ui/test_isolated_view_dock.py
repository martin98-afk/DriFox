"""可选社区卡片验收。传入本地插件目录，使用隔离数据与真实桌面布局。"""

import os
from pathlib import Path

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.loaders._view_frame import destination
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils import theme_mode


def _native_card(root, name, card, controller, request):
    """只从另行指定的受信任测试副本创建原生对照。隔离入口从不自行导入插件。"""
    import importlib.util
    import sys

    prefix = f"_trusted_qt_reference_{name}"
    spec = importlib.util.spec_from_file_location(prefix, Path(root) / name / "ui/__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[prefix] = module

    def cleanup():
        for key in list(sys.modules):
            if key == prefix or key.startswith(prefix + "."):
                del sys.modules[key]

    request.addfinalizer(cleanup)
    spec.loader.exec_module(module)
    factories = {}

    def register(action, *, slot, entry_id, widget_class, **kwargs):
        assert (action, slot) == ("register", "card:floating")
        factories[entry_id] = widget_class

    module.register_ui({"ui.slots": register})
    native = factories[name](parent=card.parentWidget())
    native.hide()
    if hasattr(native, "set_context_provider"):
        native.set_context_provider(card._card_context_provider)
    if name == "game2048":
        with controller._calls:
            version, state = controller._current.call("dump")[0][name]
        assert native.restore_live(version, state)
    return native


def _compare_native(native, card, label):
    """同一父控件下依次抓取同一区域，连同实际背景、文字和按钮逐像素比较。"""
    from PyQt5.QtGui import QImage

    surface = card.window()
    region = QRect(card.mapTo(surface, QPoint()), card.size())
    original = card._frame
    try:
        proxy = surface.grab(region).toImage()
        card._frame = QImage()
        native.setGeometry(card.geometry())
        native.show_card()
        native.raise_()
        assert native.size() == card.size()
        assert native.minimumSizeHint().expandedTo(native.minimumSize()) == card.minimumSizeHint()
        direct = surface.grab(region).toImage()
        # 原始 Qt 图层也必须无损，独立检查跨进程传输和宿主最终叠色。
        layer = QImage(proxy.size(), QImage.Format_ARGB32_Premultiplied)
        layer.setDevicePixelRatio(card.devicePixelRatioF())
        layer.fill(Qt.transparent)
        native.render(layer, flags=native.DrawChildren)
        assert layer == original, "Qt 控件图层的像素与收到的帧不同"
    finally:
        card._frame = original
        native.hide()
        card.setFocus()
    assert proxy.size() == direct.size() and proxy.format() == direct.format()
    if folder := os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
        for key, frame in (("native", direct), ("process", proxy)):
            assert frame.save(str(Path(folder) / f"{label}-{key}.png"))
    a = proxy.constBits().asstring(proxy.sizeInBytes())
    b = direct.constBits().asstring(direct.sizeInBytes())
    count = 0 if a == b else sum(x != y for x, y in zip(memoryview(a).cast("I"), memoryview(b).cast("I")))
    maximum = 0 if a == b else max(abs(x - y) for x, y in zip(a, b))
    print("PARITY", label, count, proxy.width() * proxy.height(), "max", maximum)
    return count, maximum


@pytest.mark.ui
@pytest.mark.parametrize("name", ["game2048", "breakout"])
def test_isolated_card_in_desktop(ui_app, qtbot, name, request):
    root = os.environ.get("DRIFOX_TEST_CARD_ROOT")
    if not root:
        pytest.skip("使用 DRIFOX_TEST_CARD_ROOT 指定含两张完整隔离卡的 plugins 目录")
    path = Path(root) / name
    registry = UIPluginRegistry.get_instance()
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    original, mode = tm.size(), theme_mode.current_mode()
    try:
        theme_mode.set_mode("light", save=False)
        tm.resize(1080, 780)
        assert registry.load_plugin(name, path)
        registry.toggle_floating_card(name)
        card = registry.get_floating_card_widget(name)
        dock = tm._global_bottom_container
        splitter = tm._chat_vsplitter
        qtbot.waitUntil(lambda: card.isVisible() and dock._is_expanded() and dock.height() > 120)
        controller = registry._isolated_ui[name]
        qtbot.waitUntil(lambda: card._frame is not None or bool(controller.snapshot()["error"]), timeout=6500)
        assert not controller.snapshot()["error"] and controller._current.process.pid != os.getpid()
        differences = []
        reference = os.environ.get("DRIFOX_TEST_TRUSTED_REFERENCE")
        native = _native_card(reference, name, card, controller, request) if reference else None
        if native is not None:
            qtbot.addWidget(native)
        for target, height in [("light", 0), ("light", 252), ("dark", 360), ("dark", 540)]:
            if target != theme_mode.current_mode():
                theme_mode.set_mode(target, save=False)
            if height:
                splitter.setSizes([max(10, splitter.height() - height), height])
            qtbot.wait(350)
            qtbot.waitUntil(lambda: card._shown == card._viewport() and card._frame is not None, timeout=6000)
            assert card._shown[-1]["is_dark"] == (target == "dark")
            if height:
                assert abs(card.height() - max(height, card.minimumSizeHint().height())) < 3
            frame = card._frame
            rect = destination(card.size(), card._source)
            assert card.rect().contains(rect)
            assert abs(rect.width() * frame.height() - rect.height() * frame.width()) <= max(
                frame.width(), frame.height()
            )
            assert frame.hasAlphaChannel()
            assert frame.width() == int(card._source.width() * card.devicePixelRatioF())
            assert frame.height() == int(card._source.height() * card.devicePixelRatioF())
            print("DOCK", name, target, height, splitter.sizes(), card.size(), frame.size(), card.devicePixelRatioF())
            if folder := os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
                assert tm.grab().save(str(Path(folder) / f"{name}-{height}.png"))
            if native is not None:
                differences.append(_compare_native(native, card, f"{name}-{height}"))
        if name == "game2048":

            def state():
                with controller._calls:
                    return controller._current.call("dump")[0][name][1]

            before = state()
            # 最右列以外有数字时总可右移，只有最右列有数字则左移。
            direction = Qt.Key_Left if all(row[:3] == [0, 0, 0] for row in before["grid"]) else Qt.Key_Right
            if any(row[2] and row[3] for row in before["grid"]):
                direction = Qt.Key_Left
            qtbot.keyClick(card, direction)
            qtbot.waitUntil(lambda: state()["grid"] != before["grid"])
            saved = state()
            assert registry.reload_plugin(name, path)
            qtbot.waitUntil(lambda: card._generation == 2 and card._frame is not None, timeout=6500)
            assert state() == saved
        elif os.environ.get("DRIFOX_TEST_CARD_PREVIEW") == "1":
            # 预览版在此布局绘制 400×480 逻辑画布。检查真正收到的像素，不读取远程对象。
            w, h = card.width(), card.height()
            rail = min(204, max(160, w // 4))
            gap = min(44, w // 16)
            x, y = (w - 400 + gap + rail) // 2, (h - 480) // 2
            start = card._frame.cacheKey()
            qtbot.mouseClick(card, Qt.LeftButton, pos=QPoint(x + 190, y + 230))
            qtbot.waitUntil(lambda: card._frame.cacheKey() != start)
            for offset in range(90, 321):
                pos = QPointF(x + offset, y + 200)
                QApplication.sendEvent(
                    card, QMouseEvent(QEvent.MouseMove, pos, pos, Qt.NoButton, Qt.NoButton, Qt.NoModifier)
                )

            def paddle(u):
                ratio = card.devicePixelRatioF()
                return card._frame.pixelColor(round((x + u) * ratio), round((y + 434) * ratio)).name() == "#64bfff"

            qtbot.waitUntil(lambda: paddle(320) and not paddle(200))
            assert card.cursor().shape() == Qt.PointingHandCursor
            if folder := os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
                assert tm.grab().save(str(Path(folder) / "paddle.png"))
            qtbot.keyClick(card, Qt.Key_R)
            qtbot.waitUntil(lambda: paddle(200) and not paddle(320))
        assert all(count == 0 for count, _ in differences), differences
    finally:
        registry.unload_plugin(name)
        theme_mode.set_mode(mode, save=False)
        tm.resize(original)
        qtbot.waitUntil(dock.isHidden)
