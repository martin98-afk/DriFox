"""成果栏增量刷新、布局和后台读取的回归。"""

import gc
import os
import weakref
from importlib import import_module
from threading import Event
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QBuffer, QEvent, QIODevice, QPoint, QPointF, QThreadPool, Qt
from PyQt5.QtGui import QImage, QMouseEvent
from PyQt5.QtWidgets import QLabel, QPushButton, QWidget

artifacts = import_module("plugins.artifacts-manager.ui.artifact_panel")
thumbnail = import_module("plugins.artifacts-manager.ui.thumbnail")
tool = import_module("plugins.artifacts-manager.tools.show_artifacts")


@pytest.fixture
def panel(qtbot):
    panel = artifacts.InlineArtifactPanel()
    qtbot.addWidget(panel)
    panel.resize(620, 480)
    panel.set_tabbed(True)
    return panel


def test_hidden_update_keeps_more_button_and_only_normalizes_delta(panel, qtbot, monkeypatch):
    rows = [{"path": f"report-{i:03}.md"} for i in reversed(range(100))]
    panel.update_items(rows)
    panel._set_sort_mode("name")
    more = panel._list_layout.itemAt(artifacts.MAX_VISIBLE_ITEMS).widget()
    qtbot.waitUntil(more.isVisible)
    more.setFocus()
    qtbot.waitUntil(more.hasFocus)
    calls = []
    normalize = artifacts._normalize_item

    def counted(raw):
        calls.append(raw["path"])
        return normalize(raw)

    monkeypatch.setattr(artifacts, "_normalize_item", counted)
    panel.update_items([dict(rows[0], size=123)])
    assert calls == [rows[0]["path"]]
    assert panel._list_layout.itemAt(artifacts.MAX_VISIBLE_ITEMS).widget() is more
    assert more.hasFocus()
    panel.update_items([{"path": "report-100.md"}])
    assert more.hasFocus() and more.text() == "展开其余 81 项成果"
    qtbot.keyClick(more, Qt.Key.Key_Space)
    assert panel._list_layout.count() == len(rows) + 1
    assert panel._list_layout.itemAt(99).widget()._artifact_item["size"] == 123


def test_open_action_stays_focused_while_file_metadata_changes(panel, qtbot):
    item = {"path": "file.md", "size": 1, "description": "初稿"}
    panel.update_items([item])
    row = panel._list_layout.itemAt(0).widget()
    action = row.findChild(QPushButton, "artifactActionButton")
    qtbot.waitUntil(action.isVisible)
    action.setFocus()
    qtbot.waitUntil(action.hasFocus)
    panel.update_items([dict(item, size=2048, name="finished.md", description="终稿")])
    assert panel._list_layout.itemAt(0).widget() is row and action.hasFocus()
    qtbot.waitUntil(lambda: row.findChild(QLabel, "artifactName").text() == "finished.md")
    assert row.findChild(QLabel, "artifactDescription").text() == "终稿"
    assert row.findChild(QLabel, "artifactMeta").text() == "2.0KB"
    assert "终稿" in row.toolTip() and "2.0KB" in row.toolTip()
    panel.update_items([{"path": "file.md"}])
    row = panel._list_layout.itemAt(0).widget()
    assert row.findChild(QLabel, "artifactDescription") is None
    assert row.findChild(QLabel, "artifactMeta") is None


def test_clear_releases_file_rows_without_waiting_for_cyclic_gc(panel, qapp):
    panel.update_items([{"path": f"report-{i}.md"} for i in range(8)])
    refs = [weakref.ref(panel._list_layout.itemAt(i).widget()) for i in range(8)]
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        panel.clear_artifacts()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not any(ref() is not None for ref in refs)
    finally:
        if was_enabled:
            gc.enable()


def test_repeated_tab_attachment_preserves_file_list(panel):
    panel.update_items([{"path": "report.md"}])
    panel.set_tabbed(True)
    assert panel._list_wrap.isVisible()


def test_duplicate_paths_reordering_and_kind_changes(panel):
    items = [{"path": "b.md", "size": 1}, {"path": " a.md "}, {"path": "b.md", "size": 2}]
    panel.update_artifacts(items)
    assert panel._items[0]["size"] == 1
    panel._set_sort_mode("name")
    panel.restore_items(items)
    assert panel._items[0]["size"] == 2
    panel.update_items([{"path": "b.md", "name": "0.md"}])
    assert panel._list_layout.itemAt(0).widget()._artifact_item["path"] == "b.md"
    panel.update_items([{"path": "a.md", "kind": "image"}, {"path": "c.html"}])
    assert panel.inline_tab()["open"] and panel._strip_layout.count() == 1
    assert panel._list_layout.count() == 2
    panel.update_items([{"path": "a.md"}])
    assert not panel.inline_tab()["open"] and panel._strip_layout.count() == 0
    assert panel._list_layout.count() == 3
    panel._set_sort_mode("added")
    assert [item["path"] for item in panel._items] == ["b.md", "a.md", "c.html"]
    panel.clear_artifacts()
    panel.update_items([{"path": "c.html"}])
    assert panel.inline_tab()["count"] == "1"
    assert panel._list_layout.itemAt(0).widget()._artifact_item["path"] == "c.html"


def _png(color):
    data = QBuffer()
    data.open(QIODevice.OpenModeFlag.WriteOnly)
    pixels = QImage(32, 24, QImage.Format_RGB32)
    pixels.fill(color)
    assert pixels.save(data, "PNG")
    return bytes(data.data())


def test_retina_image_covers_whole_tile(panel, tmp_path):
    path = tmp_path / "icon@2x.png"
    path.write_bytes(_png(Qt.GlobalColor.green))
    tile = panel._load_thumb(str(path), 84, 84).toImage()
    assert tile.pixelColor(tile.width() - 12, tile.height() - 12).green() == 255
    assert tile.pixelColor(0, 0).alpha() == 0


@pytest.mark.parametrize("width, height", [(200, 1), (1, 200)])
def test_extreme_svg_aspect_decodes_only_center_tile(qapp, tmp_path, width, height):
    path = tmp_path / "wide.svg"
    path.write_bytes(
        (
            f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg">'
            f'<rect width="{width}" height="{height}" fill="red"/>'
            f'<rect x="{(width - 1) / 2}" y="{(height - 1) / 2}" width="1" height="1" fill="blue"/></svg>'
        ).encode()
    )
    image = thumbnail.read_thumbnail(str(path), 84, 84)
    assert (image.width(), image.height()) == (84, 84)
    assert image.pixelColor(1, 1).blue() == image.pixelColor(82, 82).blue() == 255


def test_only_a_complete_image_click_opens_preview(panel, qapp, qtbot, monkeypatch):
    panel.set_tabbed(False)
    panel.update_items([{"path": "one.png"}, {"path": "two.png"}])
    first, second = [panel._strip_layout.itemAt(i).widget() for i in range(2)]
    qtbot.waitUntil(first.isVisible)
    opened, dragged = [], []
    panel.previewImageRequested.connect(opened.append)
    monkeypatch.setattr(panel, "_make_drag", lambda path, row: SimpleNamespace(exec_=lambda _: dragged.append(path)))
    left = Qt.MouseButton.LeftButton
    qtbot.mouseRelease(first, left)
    qtbot.mousePress(first, left)
    qtbot.mouseRelease(second, left)
    qtbot.mouseRelease(first, left)
    assert not opened
    qtbot.mousePress(first, left, pos=QPoint(2, 2))
    move = QMouseEvent(
        QEvent.Type.MouseMove, QPointF(65, 65), Qt.MouseButton.NoButton, left, Qt.KeyboardModifier.NoModifier
    )
    qapp.sendEvent(first, move)
    qtbot.mouseRelease(first, left)
    assert dragged == ["one.png"] and not opened
    qtbot.mouseClick(first, left)
    assert opened == ["one.png"]
    assert "单击预览" in panel._list_layout.itemAt(0).widget().toolTip()


def test_video_poster_cannot_repopulate_hidden_gallery(panel, qapp, qtbot, monkeypatch):
    started, release = Event(), Event()
    reads = []
    red, green = _png(Qt.GlobalColor.red), _png(Qt.GlobalColor.green)

    def poster(path):
        reads.append(path)
        if len(reads) == 1:
            started.set()
            release.wait(5)
            return red
        return green

    monkeypatch.setattr(artifacts, "video_poster", poster)
    try:
        panel.update_items([{"path": "test.mp4"}])
        qtbot.waitUntil(started.is_set)
        tile = panel._strip_layout.itemAt(0).widget()
        panel.hide()
    finally:
        release.set()
        pool = getattr(thumbnail, "_video_pool", None) or QThreadPool.globalInstance()
        assert pool is not None and pool.waitForDone(5000)
    qapp.processEvents()
    assert not panel._thumb_pixmaps
    panel.show()
    qtbot.waitUntil(lambda: tile.pixmap() is not None)
    assert len(reads) == 2
    assert tile.pixmap().toImage().pixelColor(20, 20).green() == 255


def test_clear_interrupts_running_collapse(qtbot, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    host.show()
    panel = artifacts.InlineArtifactPanel(host)
    monkeypatch.setattr(artifacts.Animations, "motion_enabled", staticmethod(lambda: True))
    panel.update_items([{"path": "one.md"}])
    panel._on_collapse_clicked()
    panel._on_collapse_clicked()
    assert panel._list_anim is not None
    panel.clear_artifacts()
    assert panel._list_anim is None
    panel.update_items([{"path": "two.md"}])
    assert panel._list_wrap.isHidden() and panel._collapsed


def test_description_clamps_emoji_by_qt_text_offsets(qapp):
    label = artifacts._ClampedTextLabel("report😁 预览 演示 数据 绘制 列表")
    width = label.fontMetrics().horizontalAdvance("report😁 ") + 1
    first, last = label._compute_lines(width)
    assert first.strip() == "report😁"
    assert last.startswith("预") and last.endswith("…")


@pytest.mark.parametrize("size", [float("inf"), 10**400], ids=["infinite", "huge"])
def test_bad_filesize_cannot_abort_panel_update(panel, size):
    panel.update_items([{"path": "test.md", "size": size}])
    assert panel._list_layout.count() == 1


def test_show_artifacts_reads_regular_file_metadata_once(tmp_path, monkeypatch):
    path = tmp_path / "demo.md"
    path.write_bytes(b"demo")
    stat = os.stat
    reads = []

    def observed_stat(self, *args, **kwargs):
        if self == path:
            reads.append(self)
        return stat(self, *args, **kwargs)

    monkeypatch.setattr(os, "stat", observed_stat)
    result = tool._show_impl({}, paths=[str(path), str(tmp_path)])
    assert result.success and result.artifacts == [{"path": str(path), "size": 4}]
    assert reads == [path]
