"""从插件实际的先挂载、后注册顺序检查停靠区页面交接。"""

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.cards.card_container import CardContainer
from plugins.qt_frontend.widgets.cards.card_manager import CardManager, ContainerType
from plugins.qt_frontend.widgets.cards.card_stack_container import CardStackContainer


class _Page(QWidget):
    shows = 0
    closes = 0

    def showEvent(self, event):
        super().showEvent(event)
        self.shows += 1

    def hide_card(self):
        self.closes += 1
        self.hide()


@pytest.fixture
def dock(qtbot):
    cm = CardManager.get_instance()
    cm.register_window("test-dock")
    container = CardContainer(ContainerType.LEFT)
    stack = CardStackContainer()
    qtbot.addWidget(container)
    qtbot.addWidget(stack)
    container.bind_card_manager(cm, "test-dock")
    stack.set_container_context("test-dock", ContainerType.LEFT)
    container.set_stack_sibling(stack)
    pages = {}
    for key in ("first", "second", "closed", "exclusive"):
        page = pages[key] = _Page(container)
        page.setProperty("stackInDock", key != "exclusive")
        container.add_card(key, page)
        cm.register_card("test-dock", ContainerType.LEFT, key, page, system_card=True)
    yield cm, stack, pages
    cm.unregister_window("test-dock")


def test_hide_once(dock):
    cm, _, pages = dock
    cm.show_card("exclusive", "test-dock")
    cm.hide_card("exclusive", "test-dock")
    assert pages["exclusive"].closes == 1


def test_switch_only_wakes_target_and_close_restores_previous(dock):
    cm, stack, pages = dock
    cm.show_card("first", "test-dock")
    assert stack.isVisible() and pages["first"].isVisible()
    assert stack._pivot.isHidden()
    cm.show_card("second", "test-dock")
    assert stack._pivot.isVisible() and stack._pivot.items["closed"].isHidden()
    assert not pages["first"].isVisible() and pages["second"].isVisible()
    stack.sync_from_manager()
    assert pages["first"].shows == 1
    stack._pivot.items["first"].click()
    assert pages["first"].isVisible() and not pages["second"].isVisible()
    assert cm.is_card_visible("first", "test-dock")
    cm.hide_card("first", "test-dock")
    assert cm.is_card_visible("second", "test-dock") and pages["second"].isVisible()
    assert pages["first"].closes == 1 and stack._pivot.isHidden()
    assert pages["closed"].shows == 0
    cm.hide_card("second", "test-dock")
    assert stack.isHidden()
    cm.show_card("second", "test-dock")
    assert pages["second"].isVisible()


def test_exclusive_switch_and_unload(dock):
    cm, stack, pages = dock
    cm.show_card("exclusive", "test-dock")
    cm.show_card("first", "test-dock")
    assert pages["exclusive"].isHidden() and pages["exclusive"].closes == 1
    cm.show_card("second", "test-dock")
    cm.show_card("exclusive", "test-dock")
    assert stack.isHidden() and cm.get_visible_cards("test-dock", ContainerType.LEFT) == ["exclusive"]
    assert pages["first"].closes == pages["second"].closes == 1
    cm.show_card("first", "test-dock")
    cm.show_card("second", "test-dock")
    cm.unregister_card("second", "test-dock")
    assert "second" not in stack._pivot.items
    assert cm.is_card_visible("first", "test-dock") and pages["first"].isVisible()
    assert pages["closed"].shows == 0


def test_deleted_background_page_is_not_reactivated(dock):
    from PyQt5 import sip

    cm, stack, pages = dock
    cm.show_card("first", "test-dock")
    cm.show_card("second", "test-dock")
    sip.delete(pages["first"])
    assert cm.get_visible_cards("test-dock", ContainerType.LEFT) == ["second"]
    assert stack._pivot.isHidden() and pages["second"].isVisible()
    cm.hide_card("second", "test-dock")
    assert stack.isHidden()
