"""完整隔离的原生 Qt 画面、尺寸边界与输入映射。"""

import json
import os
import socket
import time

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from PyQt5.QtGui import QMouseEvent

from plugins.qt_frontend.loaders._view_frame import destination, read_frame
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture(params=["legacy", "canonical"])
def isolated(tmp_path, qtbot, request):
    name = "isolated"
    path = tmp_path / name
    (path / ".drifox-plugin").mkdir(parents=True)
    ui = path / "ui" / "pyqt5" if request.param == "canonical" else path / "ui"
    ui.mkdir(parents=True)
    write(path / ".drifox-plugin/plugin.json", json.dumps({"ui_process": {"cards": [{"id": name}], "lazy": True}}))
    mark = tmp_path / "input"
    write(
        ui / "__init__.py",
        f"""
import os
from pathlib import Path
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget
from PyQt5.QtGui import QColor, QPainter

assert os.getpid() != {os.getpid()}

class Panel(QWidget):
    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMinimumSize(600, 400)
        self.setMaximumSize(600, 400)
        self.dark = False

    def set_context_provider(self, provider):
        self.provider = provider
        self.refresh_style()

    def refresh_style(self):
        appearance = self.provider()
        assert set(appearance) == {{"colors", "is_dark", "font_family", "font_size"}}
        assert set(appearance["colors"]) == {{"text_primary", "text_secondary"}}
        self.dark = appearance["is_dark"]

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(400, 280, 100, 40, QColor("#22bb66" if self.dark else "#8855aa"))
        p.end()

    def mousePressEvent(self, event):
        Path({str(mark)!r}).write_bytes(f"press {{event.x()}} {{event.y()}}".encode())

    def mouseMoveEvent(self, event):
        Path({str(mark)!r}).write_bytes(f"move {{event.x()}} {{event.y()}}".encode())

    def hideEvent(self, event):
        Path({str(mark)!r}).write_bytes(b"hidden")

def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id="isolated", widget_class=Panel, container="right")
""",
    )
    registry = UIPluginRegistry()
    assert registry.load_plugin(name, path)
    card = registry._floating_cards[name].widget_class()
    qtbot.addWidget(card)
    try:
        yield card, mark
    finally:
        card.hide()
        registry.unload_plugin(name)


def test_full_process_dpr_transparency_and_nonuniform_dock(qtbot, isolated, monkeypatch):
    card, mark = isolated
    monkeypatch.setattr(card, "devicePixelRatioF", lambda: 2.0)
    card.resize(700, 200)
    card.show_card()
    qtbot.waitUntil(lambda: card._frame is not None, timeout=6000)
    assert card.cursor().shape() == Qt.PointingHandCursor
    assert card._source == QSize(600, 400)
    assert card._frame.size() == QSize(1200, 800)
    assert card._frame.pixelColor(5, 5).alpha() == 0
    assert card._frame.pixelColor(900, 600).alpha() == 255
    target = destination(card.size(), card._source)
    assert target.size() == QSize(300, 200) and target.x() == 200
    qtbot.mouseClick(card, Qt.LeftButton, pos=QPoint(100, 150))
    qtbot.wait(80)
    assert not mark.exists()
    qtbot.mouseClick(card, Qt.LeftButton, pos=QPoint(425, 150))
    qtbot.waitUntil(lambda: mark.exists() and mark.read_bytes() == b"press 450 300")
    card.resize(800, 400)
    qtbot.waitUntil(lambda: card._shown == card._viewport())
    assert destination(card.size(), card._source).x() == 100
    for x in range(100, 601):
        event = QMouseEvent(QEvent.MouseMove, QPointF(x, 150), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        card._input(event)
    assert len(card._events) == 1
    qtbot.waitUntil(lambda: mark.read_bytes() == b"move 500 150")
    card.hide()
    qtbot.waitUntil(lambda: mark.read_bytes() == b"hidden")
    assert card._frame is None and not card._timer.isActive()
    card.show_card()
    qtbot.waitUntil(lambda: card._frame is not None)


def test_full_process_style_and_scale_refresh_even_without_a_resize(qtbot, isolated, monkeypatch):
    from plugins.qt_frontend.loaders import isolated_ui

    card, _ = isolated
    style = isolated_ui.appearance()
    monkeypatch.setattr(isolated_ui, "appearance", lambda: dict(style))
    style["is_dark"] = False
    monkeypatch.setattr(card, "devicePixelRatioF", lambda: 1.0)
    card.show_card()
    qtbot.waitUntil(lambda: card._frame is not None, timeout=6000)
    assert card._frame.pixelColor(450, 300).name() == "#8855aa"
    generation = card._generation
    style["is_dark"] = True
    card.refresh_style()
    qtbot.waitUntil(lambda: card._frame.pixelColor(450, 300).name() == "#22bb66")
    monkeypatch.setattr(card, "devicePixelRatioF", lambda: 1.5)
    qtbot.waitUntil(lambda: card._frame.size() == QSize(900, 600))
    assert card._generation == generation


@pytest.mark.parametrize(
    "dims",
    [
        (0, 1, 1, 1),
        (8192, 1, 8192, 1),
        (3000, 3000, 3000, 3000),
        (64, 64, 200, 400),
        (True, 1, 1, 1),
        (10, 10, 2**40, 2**40),
    ],
)
def test_bad_frame_header_rejected_before_receiving_pixels(dims):
    with pytest.raises(ValueError):
        read_frame(None, [None, *dims, 0, 0, 0, 0, 0], time.monotonic() + 1)


def test_partial_frame_cannot_be_published():
    source, sink = socket.socketpair()
    with source, sink:
        source.sendall(b"abc")
        source.shutdown(socket.SHUT_WR)
        with pytest.raises(EOFError):
            read_frame(sink, [None, 2, 2, 2, 2, 0, 0, 0, 0, 0], time.monotonic() + 1)


@pytest.mark.parametrize("metrics", [(0, 0, 0, 0, 10), (0, 0, 0, 0, 99), (-1, 0, 0, 0, 0), (0, 0, 0, 2**40, 0)])
def test_bad_widget_metrics_do_not_reach_qt(metrics):
    with pytest.raises(ValueError):
        read_frame(None, [None, 2, 2, 2, 2, *metrics], time.monotonic() + 1)


def test_native_widget_layer_matches_process_with_text_and_transparent_parent(qtbot, tmp_path):
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QLabel, QPushButton, QWidget

    from plugins.qt_frontend.loaders._view_frame import render

    parent = QWidget()
    child = QWidget(parent)
    child.resize(320, 84)
    QLabel("中文 2048", child).setGeometry(10, 5, 135, 32)
    QPushButton("Start", child).setGeometry(152, 5, 100, 34)
    qtbot.addWidget(parent)
    parent.show()
    ratio = child.devicePixelRatioF()
    direct = QImage(int(child.width() * ratio), int(child.height() * ratio), QImage.Format_ARGB32_Premultiplied)
    direct.setDevicePixelRatio(ratio)
    direct.fill(Qt.transparent)
    child.render(direct, flags=QWidget.DrawChildren)
    assert direct.pixelColor(round(300 * ratio), round(70 * ratio)).alpha() == 0
    assert render(child, ratio) == direct

    name = "qt-label"
    path = tmp_path / name
    (path / ".drifox-plugin").mkdir(parents=True)
    (path / "ui").mkdir()
    write(path / ".drifox-plugin/plugin.json", json.dumps({"ui_process": {"cards": [{"id": name}]}}))
    write(
        path / "ui/__init__.py",
        """
from PyQt5.QtWidgets import QLabel, QPushButton, QWidget


def panel():
    widget = QWidget()
    QLabel("中文 2048", widget).setGeometry(10, 5, 135, 32)
    QPushButton("Start", widget).setGeometry(152, 5, 100, 34)
    return widget


def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id="qt-label", widget_class=panel)
""",
    )
    registry = UIPluginRegistry()
    assert registry.load_plugin(name, path)
    try:
        card = registry._floating_cards[name].widget_class(parent)
        card.resize(child.size())
        card.show_card()
        qtbot.waitUntil(lambda: card._frame is not None, timeout=6000)
        assert card._frame == direct
    finally:
        registry.unload_plugin(name)
