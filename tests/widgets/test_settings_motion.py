"""设置公共控件的中间帧、重复操作和键盘交互。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.qt import ExpandSettingCard, Pivot, SegmentedWidget
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.expand_height_mixin import DynamicHeightExpandCardMixin


class _Dynamic(DynamicHeightExpandCardMixin, ExpandSettingCard):
    pass


@pytest.fixture(params=[ExpandSettingCard, _Dynamic])
def card(request, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    widget = request.param(None, "插件设置", "可用工具")
    qtbot.addWidget(widget)
    widget.resize(600, widget.height())
    for i in range(6):
        widget.viewLayout.addWidget(QLabel(f"工具 {i}"))
    widget.show()
    return widget


def test_arrow_follows_height_and_reverses(card, qtbot):
    arrow = card.card.expandButton
    qtbot.keyClick(arrow, Qt.Key_Return)
    animation = card._expand_height_ani
    animation.setCurrentTime(60)
    start, progress = card.height(), arrow.progress
    assert 0 < progress < 1 and arrow.accessibleName() == "收起"
    card.setExpand(False)
    assert (card.height(), arrow.progress) == (start, progress)
    animation.setCurrentTime(animation.duration() // 2)
    assert card.card.height() < card.height() < start and 0 < arrow.progress < progress
    animation.setCurrentTime(animation.duration())
    assert card.view.isHidden() and arrow.progress == 0 and arrow.accessibleName() == "展开"


@pytest.mark.parametrize("kind", [Pivot, SegmentedWidget])
def test_navigation_follows_keyboard_and_retargets_without_reclick(qtbot, qapp, monkeypatch, kind):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    nav = kind()
    qtbot.addWidget(nav)
    nav.resize(580, 40)
    seen, changes = [], []
    for key in ("执行", "授权", "网络", "历史"):
        nav.addItem(key, key, onClick=lambda key=key: seen.append(key))
    nav.setCurrentItem("执行")
    nav.currentItemChanged.connect(changes.append)
    nav.show()
    qapp.processEvents()
    indicator = nav._selection.indicator
    assert indicator.geometry() == nav.items["执行"].geometry()
    nav.items["授权"].setEnabled(False)
    qtbot.keyClick(nav.items["执行"], Qt.Key_Right)
    assert seen == changes == ["网络"]
    assert nav._selection.running
    animation = nav._selection._anim
    animation.setCurrentTime(60)
    halfway = indicator.geometry()
    assert nav.items["执行"].x() < halfway.x() < nav.items["网络"].x()
    qtbot.keyClick(nav.items["网络"], Qt.Key_Home)
    assert indicator.geometry() == halfway
    nav.items["执行"].click()
    assert seen == ["网络", "执行", "执行"] and changes == ["网络", "执行"]
    assert nav.items["执行"].isChecked()
    nav.hide()
    assert not nav._selection.running
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    nav.show()
    qtbot.keyClick(nav.items["执行"], Qt.Key_End)
    assert nav.currentRouteKey() == "历史" and not nav._selection.running
    nav.resize(510, 40)
    qapp.processEvents()
    assert indicator.geometry() == nav.items["历史"].geometry()
    nav.removeItem("历史")
    assert indicator.isHidden()


def test_segment_switch_keeps_checked_state_and_hides_empty_selection(qtbot, qapp):
    nav = SegmentedWidget()
    qtbot.addWidget(nav)
    first = nav.addItem("all", "所有助手")
    nav.addItem("enabled", "已启用")
    nav.setCurrentItem("all")
    nav.show()
    qapp.processEvents()
    toggled = []
    first.toggled.connect(toggled.append)
    first.click()
    assert not toggled
    first.hide()
    assert nav._selection.indicator.isHidden()
    first.show()
    qapp.processEvents()
    assert nav._selection.indicator.isVisible()
    assert nav._selection.indicator.geometry() == first.geometry()
