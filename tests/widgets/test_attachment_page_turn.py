"""翻页后保持点击位置、焦点和发送顺序，连续换向从屏幕当前内容接续。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from plugins.qt_frontend.widgets.flow_layout import FlowLayout


class _Tray(AttachmentInputMixin):
    _MAX_VISIBLE_CHIPS = 6

    def _preview_input_image(self, path):
        pytest.fail(f"误触发预览 {path}")


@pytest.fixture
def tray(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    t = _Tray()
    host = t._attach_container = QWidget()
    qtbot.addWidget(host)
    host.resize(760, 340)
    t._attach_layout = FlowLayout(host, spacing=6)
    t._attach_layout.setContentsMargins(8, 8, 8, 2)
    t._attachments = []
    for i in range(14):
        path = str(tmp_path / f"card-{i}.png")
        src = QImage(108, 96, QImage.Format_RGB32)
        src.fill(0xFF208090 + 0x0C0302 * i)
        assert src.save(path)
        t._attachments.append(path)
    t._rebuild_attachment_chips()
    qtbot.waitUntil(
        lambda: all(
            c._preview is not None and c._preview.pixmap() is not None for c in host.findChildren(AttachmentChip)
        )
    )
    return t


@pytest.mark.parametrize("width", [760, 420, 336, 220])
def test_stationary_target_and_two_way_navigation(tray, qtbot, qapp, width):
    host, layout = tray._attach_container, tray._attach_layout
    original = tray._attachments.copy()
    host.resize(width, layout.heightForWidth(width))
    qapp.processEvents()
    more = tray._rendered_chips()[1]
    more.setFocus()
    area = more.geometry()
    height = layout.heightForWidth(width)
    assert more.text() == "+8"
    for forward, page in [(True, 1), (True, 2), (True, 0), (False, 2), (False, 1)]:
        point = more.rect().center() if forward else QPoint(10, more.height() // 2)
        qtbot.mouseClick(more, Qt.MouseButton.LeftButton, pos=point)
        assert height == layout.heightForWidth(width)
        qapp.processEvents()
        assert more.geometry() == area and height == layout.heightForWidth(width)
        assert more.hasFocus() and tray._rendered_chips() == (original[6 * page : 6 * (page + 1)], more)
        assert more.text() == ("+8" if not page else f"{page + 1}/3")
        assert host.childAt(area.center()) is more
    for key, page in [(Qt.Key.Key_Left, 0), (Qt.Key.Key_Left, 2), (Qt.Key.Key_Right, 0)]:
        qtbot.keyClick(more, key)
        qapp.processEvents()
        assert tray._attachment_page == page
    assert tray._attachments == original


def test_reverse_mid_transition_and_clear(tray, qtbot, qapp, monkeypatch):
    host = tray._attach_container
    more = tray._rendered_chips()[1]
    more.setFocus()
    for chip in host.findChildren(AttachmentChip):
        chip._preview._fade.setCurrentTime(Animations.HOVER_MS)
    qtbot.keyClick(more, Qt.Key.Key_Left)
    qapp.processEvents()
    turn = tray._attachment_turn
    assert turn.isVisible() and len(turn._tiles) == 6 and turn._direction == -1
    assert turn.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert len(host.findChildren(AttachmentChip)) == 2
    turn._motion.setCurrentTime(35)
    more._slide.setCurrentTime(35)
    marker = more._marker
    assert 0 < marker < 1 and 0 < turn._level < 1
    # 末页没有第六张图，回程仍须从正在淡出的旧像素接续。
    pos = QPoint(8 + 5 * 110 + 52, 45)
    pixel = host.grab().toImage().pixelColor(pos)
    qtbot.keyClick(more, Qt.Key.Key_Right)
    assert more._slide.startValue() == marker and turn._direction == 1
    assert host.grab().toImage().pixelColor(pos) == pixel
    turn._motion.setCurrentTime(turn._motion.duration())
    assert turn.isHidden() and not turn._tiles
    qtbot.keyClick(more, Qt.Key.Key_Right)
    host.resize(420, 300)
    assert turn.isHidden() and not turn._motion.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    qtbot.keyClick(more, Qt.Key.Key_Right)
    assert turn.isHidden() and not turn._tiles and not more._slide.state() and more._marker == 1
    tray._attachments = tray._attachments[:5]
    tray._rebuild_attachment_chips()
    assert tray._rendered_chips() == (tray._attachments, None)
    assert tray._attach_layout.count() == 5 and tray._attachment_page == 0
