"""真实成果栏的后台解码、键盘操作和更新期间的控件复用。"""

from importlib import import_module
from threading import Event, get_ident

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QPushButton

artifacts = import_module("plugins.artifacts-manager.ui.artifact_panel")
thumbnail = import_module("plugins.artifacts-manager.ui.thumbnail")


@pytest.fixture
def panel(qtbot):
    widget = artifacts.InlineArtifactPanel()
    qtbot.addWidget(widget)
    widget.resize(420, 400)
    widget.set_tabbed(True)
    return widget


def _image(width, height, color):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(color)
    return image


def _tile(panel, index=0):
    return panel._strip_layout.itemAt(index).widget()


def test_stale_read_is_dropped_when_hidden_then_shown(panel, qapp, qtbot, monkeypatch):
    first, release = Event(), Event()
    called = []

    def read(path, w, h):
        called.append(get_ident())
        if len(called) == 1:
            first.set()
            release.wait(5)
            return _image(w, h, Qt.red)
        return _image(w, h, Qt.green)

    monkeypatch.setattr(thumbnail, "read_thumbnail", read)
    try:
        panel.update_artifacts([{"path": "report.png"}])
        qtbot.waitUntil(first.is_set)
        tile = _tile(panel)
        job = tile._job
        panel.hide()
        assert job.cancelled and tile._job is None
        panel.show()
        qtbot.waitUntil(lambda: tile.pixmap() is not None)
        assert len(called) == 2 and get_ident() not in called
    finally:
        release.set()
        assert thumbnail._pool.waitForDone(5000)
    qapp.processEvents()
    image = tile.pixmap().toImage()
    assert image.pixelColor(image.width() // 2, image.height() // 2).green() == 255


def test_reorder_reuses_preview_and_replaces_new_version(panel, qtbot, monkeypatch):
    reads = []

    def read(path, w, h):
        reads.append((path, w, h))
        return _image(w, h, Qt.cyan)

    monkeypatch.setattr(thumbnail, "read_thumbnail", read)
    monkeypatch.setattr(panel, "_dpr", lambda: 2.0)
    items = [dict(path="b.png", size=12, width=80), dict(path="a.png")]
    panel.update_artifacts(items)
    tile = _tile(panel)
    qtbot.waitUntil(lambda: all(_tile(panel, i).pixmap() is not None for i in range(2)))
    assert ("b.png", 2 * tile.width(), 2 * tile.height()) in reads
    assert tile.pixmap().devicePixelRatioF() == 2
    tile.setFocus()
    panel._set_sort_mode("name")
    panel.update_items([dict(path="note.md")])
    assert _tile(panel, 1) is tile and tile.hasFocus() and len(reads) == 2
    panel.update_items([dict(items[0], description="补充说明")])
    assert _tile(panel, 1).pixmap() is not None and len(reads) == 2
    panel.update_items([dict(items[0], width=120)])
    qtbot.waitUntil(lambda: _tile(panel, 1).pixmap() is not None)
    assert len(reads) == 3
    panel.clear_artifacts()
    assert not panel._thumb_pixmaps and panel._strip_layout.count() == 0


def test_gallery_keys_follow_grid_and_keep_more_focused(panel, qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(panel, "_on_row_activate", lambda path, kind: opened.append((path, kind)))
    panel.update_artifacts([dict(path=f"missing-{i}.png") for i in range(7)])
    qtbot.waitUntil(lambda: _tile(panel).isVisible() and "无法读取" in _tile(panel).toolTip())
    first, second, more = _tile(panel), _tile(panel, 1), _tile(panel, 3)
    first.setFocus()
    qtbot.keyClick(first, Qt.Key_Right)
    assert second.hasFocus()
    qtbot.keyClick(second, Qt.Key_Return)
    assert opened == [("missing-1.png", "image")]
    more.setFocus()
    qtbot.keyClick(more, Qt.Key_Space)
    assert more is _tile(panel, 7) and more.hasFocus() and more.text() == "收起"
    qtbot.waitUntil(_tile(panel, 3).isVisible)
    qtbot.keyClick(more, Qt.Key_Up)
    assert _tile(panel, 3).hasFocus()
    qtbot.keyClick(_tile(panel, 3), Qt.Key_Down)
    assert more.hasFocus()
    qtbot.keyClick(more, Qt.Key_Enter)
    assert more is _tile(panel, 3) and more.hasFocus() and more.text() == "+4"


def test_reduced_motion_and_hide_stop_border_animation(panel, qtbot, qapp, monkeypatch):
    panel.update_artifacts([dict(path="missing.png")])
    tile = _tile(panel)
    qtbot.waitUntil(tile.isVisible)
    height = panel._thumb_strip.height()
    monkeypatch.setattr(artifacts.Animations, "motion_enabled", staticmethod(lambda: False))
    qapp.sendEvent(tile, QEvent(QEvent.Enter))
    assert tile._hover.progress == 1 and not tile._hover.state()
    qapp.sendEvent(tile, QEvent(QEvent.Leave))
    assert tile._hover.progress == 0 and not tile._hover.state()
    monkeypatch.setattr(artifacts.Animations, "motion_enabled", staticmethod(lambda: True))
    qapp.sendEvent(tile, QEvent(QEvent.Enter))
    assert tile._hover.state()
    panel.hide()
    assert not tile._hover.state() and tile._hover.progress == 0
    assert panel._thumb_strip.height() == height


def test_rows_keep_actions_and_focus_after_partial_update(panel, qtbot, monkeypatch):
    items = [dict(path=name) for name in ("beta.md", "alpha.md")]
    panel.update_artifacts(items)
    row = panel._list_layout.itemAt(0).widget()
    action = row.findChild(QPushButton, "artifactActionButton")
    qtbot.waitUntil(action.isVisible)
    action.setFocus()
    qtbot.waitUntil(action.hasFocus)
    panel.update_items([dict(items[1], size=123)])
    panel._set_sort_mode("name")
    assert row is panel._list_layout.itemAt(1).widget() and action.hasFocus()
    opened = []
    monkeypatch.setattr(panel, "_on_row_activate", lambda path, kind: opened.append(path))
    qtbot.keyClick(action, Qt.Key_Space)
    assert opened == ["beta.md"]
