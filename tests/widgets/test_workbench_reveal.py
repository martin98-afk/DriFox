"""工作台开合只改变外框，预览首帧就能看到当前页。"""

import pytest
from PyQt5.QtCore import QPoint
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


class _Page(QWidget):
    def __init__(self):
        super().__init__()
        self.widths = []

    def resizeEvent(self, event):
        self.widths.append(self.width())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#7e083f"))


@pytest.fixture
def workbench(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    tm = TabManagerWindow.create_instance()
    qtbot.addWidget(tm)
    tm.complete_construction()
    tm.resize(1380, 770)
    tm.show()
    qtbot.waitExposed(tm)
    tm.set_workbench_visible(False, animate=False)
    page = _Page()
    panel = tm.workbench_panel
    panel.open_card_tab("probe", "预览", page)
    tm._wb_tab_by_scope[tm._wb_scope_key()] = panel.current_tab_id()
    yield tm, page
    tm.set_workbench_visible(False, animate=False)


def test_open_and_close_limit_inner_resizes(workbench, qapp):
    tm, page = workbench
    for visible in (True, False, True):
        page.widths.clear()
        tm.set_workbench_visible(visible, animate=True)
        anim = tm._wb_anim
        outer = set()
        for elapsed in range(0, anim.duration(), 16):
            anim.setCurrentTime(elapsed)
            qapp.processEvents()
            outer.add(tm._workbench_frame.width())
        anim.setCurrentTime(anim.duration())
        qapp.processEvents()
        assert len(outer) >= 5
        assert len(page.widths) <= 3, page.widths
        assert tm._workbench_frame.layout().isEnabled()
        assert page.isVisible() == visible
        if visible:
            assert page.width() == tm.workbench_panel.width()


def test_hover_preview_renders_content_before_animation_ends(workbench, qapp):
    tm, page = workbench
    tm._wb_preview_enter()
    overlay = tm._wb_overlay
    positions = []
    for elapsed in (60, 110, 150, 220):
        overlay._slide.setCurrentTime(elapsed)
        qapp.processEvents()
        positions.append(page.mapToGlobal(QPoint()))
        image = overlay.grab().toImage()
        assert image.pixelColor(image.width() // 2, image.height() // 2).name() == "#7e083f"
    assert all(pos == positions[0] for pos in positions)


def test_preview_reuses_current_page_and_skips_refresh_when_interrupted(workbench, monkeypatch):
    tm, page = workbench
    calls = []
    monkeypatch.setattr(page, "refresh_data", lambda: calls.append(page.isVisible()), raising=False)
    tm._wb_preview_enter()
    slide = tm._wb_overlay._slide
    slide.setCurrentTime(80)
    assert page.updatesEnabled() and not calls
    tm._wb_preview_leave()
    slide.setCurrentTime(40)
    tm._wb_preview_enter()
    slide.setCurrentTime(slide.duration())
    assert calls == [True]


def test_interrupt_animation_restores_content_layout(workbench, qapp):
    tm, page = workbench
    for visible in (True, False, True):
        tm.set_workbench_visible(visible, animate=True)
        tm._wb_anim.setCurrentTime(60)
    tm.set_workbench_fullscreen(True)
    qapp.processEvents()
    assert tm._workbench_frame.layout().isEnabled()
    assert tm.workbench_panel.updatesEnabled() and page.isVisible()
    full = page.width()
    tm.set_workbench_fullscreen(False)
    qapp.processEvents()
    assert 0 < page.width() < full
    tm.set_workbench_visible(False, animate=True)
    tm._wb_anim.setCurrentTime(45)
    tm.set_workbench_visible(True, animate=False)
    qapp.processEvents()
    assert tm._workbench_frame.layout().isEnabled()
    assert tm.workbench_panel.updatesEnabled() and page.isVisible()
    assert page.width() == tm.workbench_panel.width()


@pytest.mark.parametrize("axis", ["horizontal", "bottom"])
def test_splitter_takes_over_opening_workbench(workbench, qtbot, axis):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QSplitter

    tm, page = workbench
    tm.set_workbench_visible(True, animate=True)
    anim = tm._wb_anim
    anim.setDuration(3000)
    # 等 Qt 装好实际把手；刚 show 时还是 100 × 30 的默认矩形。
    qtbot.waitUntil(lambda: tm._splitter_right_handle.width() == tm._splitter.handleWidth())
    anim.setCurrentTime(1900)
    assert anim.state() == anim.Running
    unrelated = QSplitter()
    qtbot.addWidget(unrelated)
    tm._splitter_corners.dragStarted.emit(unrelated)
    assert anim.state() == anim.Running
    width = tm._splitter.sizes()[2]
    if axis == "horizontal":
        handle = tm._splitter_right_handle
        qtbot.mousePress(handle, Qt.LeftButton)
        try:
            assert anim.state() == anim.Stopped
            assert tm._splitter.sizes()[2] == width
            tm._splitter.moveSplitter(handle.x() - 24, 2)
            dragged = tm._splitter.sizes()
            qtbot.wait(50)
            assert dragged == tm._splitter.sizes() and dragged[2] == width + 24
        finally:
            qtbot.mouseRelease(handle, Qt.LeftButton)
    else:
        tm._splitter_corners.dragStarted.emit(tm._chat_vsplitter)
        assert anim.state() == anim.Stopped
        assert tm._splitter.sizes()[2] == int(anim.endValue())
    assert tm._wb_anim_finished_cb is None
    assert tm._workbench_frame.layout().isEnabled()
    assert tm.workbench_panel.updatesEnabled() and page.isVisible()
