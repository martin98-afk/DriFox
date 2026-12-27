"""离屏验证预览换图、标注局部绘制和窄窗布局。"""

from threading import Event, current_thread, main_thread

import pytest
from PyQt5.QtCore import QEvent, QObject, QPointF, Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QToolButton, QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets import image_gallery
from plugins.qt_frontend.widgets.image_gallery import PreviewImage
from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox


@pytest.fixture
def view(qapp, qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(980, 740)
    owner.show()
    image = QPixmap(1600, 960)
    image.fill(Qt.white)
    image.setDevicePixelRatio(2)
    images = [PreviewImage(pixmap=image), PreviewImage(path=str(tmp_path / "missing.png"))]
    box = ImageLightbox(image, owner, annotation_dir=tmp_path, gallery=images)
    box.show()
    qapp.processEvents()
    yield box
    box.close()


def test_toolbar_wraps_without_losing_selection(view, qapp):
    bar = view.annotations
    bar.toggle.click()
    bar.select_tool("arrow")
    for width in (980, 600, 410, 340, 980):
        view.owner.resize(width, 550)
        qapp.processEvents()
        assert view.rect().contains(bar.geometry())
        assert view.image_rect().bottom() < bar.y()
        buttons = [b for b in bar.findChildren(QToolButton) if b.isVisible()]
        assert bar.apply_button in buttons and bar.cancel_button in buttons
        assert bar.tool_buttons["arrow"].isChecked()
        for i, button in enumerate(buttons):
            assert bar.rect().contains(button.geometry())
            assert not any(b.geometry().intersects(button.geometry()) for b in buttons[:i])
    assert bar.height() < 65


@pytest.mark.parametrize("tool", ["pen", "rect", "arrow"])
def test_drag_repaints_only_changed_area(view, qapp, tool):
    bar = view.annotations
    bar.toggle.click()
    bar.select_tool(tool)
    qapp.processEvents()
    start = view.origin + QPointF(90, 90)
    bar.press_at(start)
    bar.move_to(start + QPointF(150, 100))
    qapp.processEvents()
    areas = []

    class Recorder(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                areas.append(event.region().boundingRect())
            return False

    spy = Recorder(view)
    view.installEventFilter(spy)
    bar.move_to(start + QPointF(130, 80))
    qapp.processEvents()
    assert any(area.contains((start + QPointF(150, 100)).toPoint()) for area in areas)
    assert max(area.width() for area in areas) < (50 if tool == "pen" else 190)


def test_clipboard_and_file_marks_align_on_retina(view):
    bar = view.annotations
    bar.toggle.click()
    start = view.origin + QPointF(950, 510) * view.scale
    bar.press_at(start)
    bar.release_at(start + QPointF(40, 0))
    png = bar._compose()
    copied = bar._compose(keep_pixel_ratio=True)
    assert png.devicePixelRatio() == 1 and copied.devicePixelRatio() == 2
    assert png.pixelColor(960, 510) == bar.color
    assert copied.pixelColor(960, 510) == bar.color


def test_unreadable_neighbour_keeps_marks(view, qtbot):
    bar = view.annotations
    bar.toggle.click()
    start = view.origin + QPointF(100, 100)
    bar.press_at(start)
    bar.release_at(start + QPointF(40, 0))
    view.step(1)
    qtbot.waitUntil(lambda: view._loading is None)
    assert view.index == 0 and len(bar.marks) == 1


def test_slow_read_coalesces_navigation_and_ignores_stale_frame(view, qtbot, monkeypatch):
    entered, resume = Event(), Event()
    requests = []

    def delayed(path, data):
        requests.append((path, current_thread() is main_thread()))
        entered.set()
        resume.wait(2)
        return image_gallery.QImage(80, 60, image_gallery.QImage.Format_RGB32)

    monkeypatch.setattr(image_gallery, "read_preview_image", delayed)
    view.gallery.extend([PreviewImage(path="2.png"), PreviewImage(path="3.png")])
    try:
        assert view.step(1)
        qtbot.waitUntil(entered.is_set)
        assert view.step(1) and view.step(1)
        assert view.index == 0 and view.image.width() == 1600
    finally:
        resume.set()
    qtbot.waitUntil(lambda: view.index == 3)
    assert requests == [(view.gallery[1].path, False), ("3.png", False)]


def test_nav_hover_and_reduced_motion(view, monkeypatch, qapp):
    button = view._nav_next
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    anim = button._hover
    anim.setCurrentTime(anim.duration() // 2)
    middle = anim.progress
    assert 0 < middle < 1
    qapp.sendEvent(button, QEvent(QEvent.Leave))
    assert anim.progress == pytest.approx(middle)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    assert anim.progress == 1 and anim.state() == anim.Stopped
    view.hide()
    assert anim.progress == 0


@pytest.mark.parametrize("cancel", ["reverse", "close"])
def test_pending_decode_can_be_cancelled(view, qtbot, monkeypatch, cancel):
    entered, resume = Event(), Event()

    def delayed(path, data):
        entered.set()
        resume.wait(2)
        return image_gallery.QImage(80, 60, image_gallery.QImage.Format_RGB32)

    monkeypatch.setattr(image_gallery, "read_preview_image", delayed)
    try:
        assert view.step(1)
        qtbot.waitUntil(entered.is_set)
        if cancel == "reverse":
            assert view.step(-1)
        else:
            view.close()
        assert view.annotations.isEnabled()
    finally:
        resume.set()
    qtbot.waitUntil(lambda: view._loading is None)
    assert view.index == 0 and view.image.width() == 1600


def test_escape_during_save_discards_unclaimed_file(view, qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets import image_annotations

    entered, resume, ended = Event(), Event(), Event()
    threads = []
    original = image_annotations.QImage.save

    def slow_save(image, *args):
        threads.append(current_thread())
        entered.set()
        resume.wait(2)
        try:
            return original(image, *args)
        finally:
            ended.set()

    monkeypatch.setattr(image_annotations.QImage, "save", slow_save)
    bar = view.annotations
    bar.toggle.click()
    try:
        bar.apply_button.click()
        qtbot.waitUntil(entered.is_set)
        assert threads[0] is not main_thread()
        assert not view.step(1)
        qtbot.keyClick(view, Qt.Key_Escape)
        assert not view.isVisible()
    finally:
        resume.set()
    qtbot.waitUntil(ended.is_set)
    qtbot.waitUntil(lambda: not list(tmp_path.glob("标注_*.png")))
    assert not bar.output_path
    assert view.result() == view.Rejected


def test_save_failure_keeps_marks_and_allows_retry(view, qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets import image_annotations

    notices = []
    monkeypatch.setattr(image_annotations.QMessageBox, "warning", lambda *args: notices.append(args))
    bar = view.annotations
    bar.toggle.click()
    start = view.origin + QPointF(100, 100)
    bar.press_at(start)
    bar.release_at(start + QPointF(40, 0))
    bar.output_dir = tmp_path / "not-a-directory"
    bar.output_dir.touch()
    bar.apply_button.click()
    qtbot.waitUntil(lambda: bool(notices))
    assert bar.isEnabled() and len(bar.marks) == 1 and not bar.output_path
    bar.output_dir = tmp_path
    with qtbot.waitSignal(view.accepted):
        bar.apply_button.click()
    assert len(list(tmp_path.glob("标注_*.png"))) == 1
