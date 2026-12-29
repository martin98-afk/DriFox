"""桌面交互回归。只在离屏 Qt 内推进事件和动画。"""

from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QRect, Qt
from PyQt5.QtGui import QImage, QRegion
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.qt.controls import PrimaryPushButton, PrimaryToolButton, PushButton, ToolButton
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.cards.settings.model_config_card import ModelConfigCard
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.message_search import search_highlight_script
from plugins.qt_frontend.widgets.ui_helpers import delete_widgets_from_layout
from tests.widgets.test_message_search import search_page  # noqa: F401


@pytest.mark.parametrize("kind", [PushButton, PrimaryPushButton, ToolButton, PrimaryToolButton])
def test_button_hover_preserves_layout_and_respects_reduced_motion(kind, qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = kind()
    qtbot.addWidget(button)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.resize(100, 34)
    button.show()
    idle = button.grab().toImage()
    before = button.geometry(), button.styleSheet()
    assert getattr(button, "_tint_motion") is None
    qapp.sendEvent(button, QEvent(QEvent.Type.Enter))
    motion = button._tint_motion
    assert motion is not None
    motion.setCurrentTime(28)
    assert 0 < motion.progress < 1 and button.grab().toImage() != idle
    assert (button.geometry(), button.styleSheet()) == before
    button.hide()
    assert not motion.state() and motion.progress == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.show()
    qapp.sendEvent(button, QEvent(QEvent.Type.Enter))
    assert motion.progress == 1 and not motion.state()
    qapp.sendEvent(button, QEvent(QEvent.Type.Leave))
    assert button.grab().toImage() == idle


def test_model_config_sync_preserves_drag_and_avoids_recursive_saves(qtbot):
    card = ModelConfigCard()
    qtbot.addWidget(card)
    card.set_config("test", {"温度": 0.6})
    field = card._widgets["温度"][1]
    slider = field.slider
    card.set_config("test", {"温度": 1.2})
    assert card._widgets["温度"][1] is field
    assert field.label.text() == slider.accessibleDescription() == "1.20"
    assert not card._save_timer.isActive()
    slider.setSliderDown(True)
    slider.setValue(round(0.8 * field.scale))
    card.set_config("test", {"温度": 0.6})
    assert card.get_config() == {"温度": 0.8}
    assert card._save_timer.isActive() and slider.isSliderDown()
    slider.setSliderDown(False)
    card.set_config("other", {"温度": 0.2})
    assert card._widgets["温度"][1] is not field
    assert not card._save_timer.isActive()


def test_only_cleaned_builtin_cards_keep_parent_until_deferred_delete(qtbot):
    class PluginCard(MessageCard):
        pass

    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    cards = [MessageCard(role="user"), PluginCard(role="user")]
    for card in cards:
        layout.addWidget(card)
    host.show()
    assert delete_widgets_from_layout(cards, layout) == 2
    assert not layout.count() and all(card.isHidden() for card in cards)
    assert cards[0].parentWidget() is host and cards[1].parentWidget() is None
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert all(sip.isdeleted(card) for card in cards)


@pytest.mark.parametrize(("rows", "pending"), [(40, b"moving"), (769, None)])
def test_first_short_frame_stays_visible_until_complete_canvas(rows, pending):
    visible = QRect(0, 859, 512, 554)
    view = SimpleNamespace(
        _image=QImage(512, rows, QImage.Format_RGB32),
        _image_y=0,
        _full_card_height=True,
        _band_pending=pending,
        visibleRegion=lambda: QRegion(visible),
        height=lambda: 1413,
    )
    draw_y = CodeWebViewer._frame_draw_y.__get__(view)
    top = draw_y()
    assert visible.intersects(QRect(0, top, 512, rows))
    if rows < visible.height():
        assert top + rows == visible.bottom() + 1
    assert view._image_y == 0
    view._exporting_image = True
    assert draw_y() == 0


def test_search_clears_mutated_marks_once_and_skips_clean_cards(search_page):  # noqa: F811
    load, js = search_page
    load("<p>前文<b>目标</b>后文</p>")
    js("""window.scans = 0;
        const scan = document.body.querySelectorAll.bind(document.body);
        document.body.querySelectorAll = q => {window.scans++; return scan(q)}""")
    js(search_highlight_script("", -1))
    assert js("window.scans") == 0
    assert js(search_highlight_script("目标", 0)) is not None
    js("document.querySelector('p').append('新内容')")
    js(search_highlight_script("", -1))
    assert js("document.querySelector('p').innerHTML") == "前文<b>目标</b>后文新内容"
    scans = js("window.scans")
    js(search_highlight_script("", -1))
    assert js("window.scans") == scans > 0
