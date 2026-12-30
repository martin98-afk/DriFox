"""选模浮层与输入区按钮使用同一帧进度，切换选中项时复用未变的展示行。"""

import pytest
from PyQt5.QtCore import QPoint, Qt

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent, ModelSelectorPopup
from plugins.qt_frontend.widgets.composer_buttons import ComposerButton


@pytest.mark.parametrize("below", [True, False])
def test_picker_reveal_tracks_edge_and_reverses(qtbot, monkeypatch, below):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    anchor = ComposerButton(None, model=True)
    qtbot.addWidget(anchor)
    anchor.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    anchor.resize(124, 28)
    display = anchor.screen()
    assert display is not None
    screen = display.availableGeometry()
    anchor.move(screen.center().x() - 112, screen.top() + 24 if below else screen.bottom() - 72)
    anchor.show()
    popup = ModelSelectorPopup(anchor)
    qtbot.addWidget(popup)
    monkeypatch.setattr(popup, "activateWindow", lambda: None)
    monkeypatch.setattr(popup, "raise_", lambda: None)
    popup.set_content_height(244)
    idle = anchor.grab().toImage()
    popup.show_at()
    popup._reveal.setCurrentTime(Animations.ENTER_MS // 3)
    level = popup._reveal_progress
    assert 0 < level < 0.5
    mask = popup.surface.mask().boundingRect()
    assert mask.height() == round(popup.height() * level)
    if below:
        assert mask.top() == 0
    else:
        assert mask.bottom() == popup.height() - 1
    assert anchor._popup_level == level and anchor.grab().toImage() != idle
    popup.dismiss()
    assert popup._reveal.startValue() == level and popup._reveal.duration() < Animations.EXIT_MS
    popup._reveal.setCurrentTime(popup._reveal.duration() // 3)
    level = anchor._popup_level
    popup.show_at()
    assert popup._reveal.startValue() == level == anchor._popup_level
    popup._reveal.setCurrentTime(popup._reveal.duration())
    assert anchor._popup_level == 1
    fixed = popup.y() if below else popup.y() + popup.height()
    popup.set_content_height(182)
    popup._height_timer.stop()
    popup._apply_height()
    popup._full_anim.setCurrentTime(popup._full_anim.duration() // 2)
    assert (popup.y() if below else popup.y() + popup.height()) == fixed
    assert abs(anchor.mapToGlobal(QPoint(0, anchor.height() if below else 0)).y() - fixed) == 8
    popup.hide()
    assert anchor._popup_level == 0 and anchor.grab().toImage() == idle
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    popup.show_at()
    assert not popup._reveal.state() and anchor._popup_level == 1
    popup.dismiss()
    assert not popup.isVisible() and anchor._popup_level == 0


def test_catalog_reuses_unchanged_rows_but_reloads_prices(qtbot, monkeypatch):
    from plugins.conversation_engine.core.modelmeta import model_capabilities as caps

    prices = {}
    monkeypatch.setattr(caps, "resolve_capabilities_for_model", lambda m, p: {"cost": prices.get(m, {})})
    card = ModelSelectorCardContent()
    qtbot.addWidget(card)
    names = [f"example-{i}" for i in range(120)]
    providers = [("示例", names, True)]
    card.set_providers_data(providers, "示例", names[0])
    previous = card._groups[0]["models"]
    card.set_providers_data(providers, "示例", names[1])
    rows = card._groups[0]["models"]
    assert rows[2] is previous[2]
    assert previous[0]["selected"] and not rows[0]["selected"] and rows[1]["selected"]
    prices[names[2]] = {"input": 1.5}
    card.set_providers_data(providers, "示例", names[2])
    assert card._groups[0]["models"][2]["prices"][0] == "1.5"
    prices[names[2]]["input"] = 2.5
    card.set_providers_data(providers, "示例", names[2])
    assert card._groups[0]["models"][2]["prices"][0] == "2.5"
    assert card._catalog_revision == card._revision
