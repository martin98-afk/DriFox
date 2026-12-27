"""刻度预览的书签按下、反向与复用。"""

from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.edge_navigator import EdgeNavigator


def test_bookmark_retargets_and_resets_before_preview_reuse(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(620, 480)
    viewport.show()
    edge = EdgeNavigator(viewport)
    edge.set_items([dict(key=str(i), title=f"第 {i} 个问题") for i in range(12)])
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    button = edge.preview.bookmark
    qapp.sendEvent(button, QEvent(QEvent.Enter))
    button._hover.setCurrentTime(45)
    assert 0 < button._hover.progress < 1
    button.click()
    assert button.isChecked() and edge.bookmarks == {"0"}
    button._fill.setCurrentTime(40)
    frame = button._level
    assert 0 < frame < 1
    edge.toggle_bookmark()
    assert not button.isChecked() and button._level == frame
    edge.select(1)
    assert not button._fill.state() and button._level == 0
    edge.toggle_bookmark()
    edge.collapse(immediate=True)
    assert not button._fill.state() and not button._hover.state()
    assert button._level == 1 and button._hover.progress == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    edge.expand(keyboard=True)
    edge.select(1)
    edge.toggle_bookmark()
    assert not button._fill.state() and button._level == 0
