"""浮层切换、热卸载、状态层重算与窗口清理。"""

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QGraphicsDropShadowEffect, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.cards.card_container import CardContainer
from plugins.qt_frontend.widgets.cards.card_manager import CardManager, ContainerType

TOP = ContainerType.TOP
BOTTOM = ContainerType.BOTTOM


@pytest.fixture
def cards(qtbot, monkeypatch):
    monkeypatch.setattr(CardManager, "_instance", None)
    owner = QWidget()
    qtbot.addWidget(owner)
    layout = QVBoxLayout(owner)
    manager = CardManager.get_instance()
    manager.register_window("switch")

    def add(key, container=BOTTOM, **kwargs):
        card = QWidget(owner)
        card.manages_popup_transition = True
        layout.addWidget(card)
        card.hide()
        manager.register_card("switch", container, key, card, **kwargs)
        return card

    yield manager, add
    manager.unregister_window("switch")


def test_external_classes_leave_with_their_window(cards):
    manager, _ = cards
    manager.register_external_card("switch", "plugin", QWidget, TOP)
    manager.unregister_window("switch")
    assert manager.get_external_card("switch", "plugin") is None


def test_system_cards_do_not_reopen_status_until_last_overlay_removed(cards):
    manager, add = cards
    status = add("queue", stackable=True, visible_when=lambda: True)
    add("settings", TOP, system_card=True)
    add("editor", TOP, system_card=True)
    add("command", ContainerType.COMPLETION)
    history = []
    manager.on_card_shown("switch", "queue", history.append)
    manager.refresh_layer("switch", "default")
    manager.show_card("settings", "switch")
    manager.refresh_layer("switch", "default")
    manager.show_card("editor", "switch")
    assert history == ["queue"] and status.isHidden()
    manager.unregister_card("editor", "switch")
    assert history == ["queue", "queue"] and not status.isHidden()
    manager.show_card("command", "switch")
    assert manager.is_card_visible("command", "switch")


def test_background_dock_does_not_keep_overlay_suppressed(cards):
    manager, add = cards
    dock = add("dock", ContainerType.LEFT, system_card=True)
    add("settings", TOP, system_card=True)
    command = add("command", ContainerType.COMPLETION)
    manager.show_card("settings", "switch")
    manager.show_card("dock", "switch")
    manager.hide_card("settings", "switch")
    manager.show_card("command", "switch")
    assert not dock.isHidden() and not command.isHidden()


def test_stackable_cards_remain_separate_by_layer_and_container(cards):
    manager, add = cards
    status = add("status", stackable=True, visible_when=lambda: True)
    toast = add("toast", TOP, stackable=True, visible_when=lambda: True)
    hint = add("hint", layer="hints", stackable=True, visible_when=lambda: True)
    manager.refresh_layer("switch", "default")
    manager.refresh_layer("switch", "hints")
    for key, card in (("status", status), ("toast", toast), ("hint", hint)):
        assert manager.is_card_visible(key, "switch") and not card.isHidden()
    manager.unregister_card("status", "switch")
    assert manager._window_data["switch"]["visible_cards"][BOTTOM] == "hint"
    manager.hide_card("toast", "switch")
    assert toast.isHidden() and not manager.is_card_visible("toast", "switch")


def test_stackable_card_without_predicate_accepts_explicit_show_and_hide(cards):
    manager, add = cards
    manual = add("manual", stackable=True)
    add("other", stackable=True, visible_when=lambda: True)
    manager.show_card("manual", "switch")
    manager.refresh_layer("switch", "default")
    assert not manual.isHidden()
    manager.hide_card("manual", "switch")
    manager.refresh_layer("switch", "default")
    assert manual.isHidden() and manager.is_card_visible("other", "switch")


def test_unloading_from_own_hide_callback_hands_over_stack(cards):
    manager, add = cards
    add("queue", stackable=True, visible_when=lambda: True)
    add("next", stackable=True, visible_when=lambda: True)
    manager.on_card_hidden("switch", "queue", lambda key: manager.unregister_card(key, "switch"))
    manager.refresh_layer("switch", "default")
    manager.hide_card("queue", "switch")
    assert manager._window_data["switch"]["visible_cards"][BOTTOM] == "next"


def test_repeated_status_updates_do_not_revisit_layout(cards, monkeypatch):
    manager, add = cards
    later = add("later", stackable=True, visible_when=lambda: True, order_hint=2)
    first = add("first", stackable=True, visible_when=lambda: True, order_hint=1)
    manager.refresh_layer("switch", "default")
    layout = first.parentWidget().layout()
    assert layout.indexOf(first) < layout.indexOf(later)
    calls = []
    monkeypatch.setattr(manager, "_reorder_in_layout", lambda *args: calls.append(args))
    manager.refresh_layer("switch", "default")
    assert not calls


def test_activating_card_keeps_plugin_graphics_effect(cards):
    manager, add = cards
    card = add("plugin")
    card.manages_popup_transition = False
    shadow = QGraphicsDropShadowEffect(card)
    card.setGraphicsEffect(shadow)
    manager.show_card("plugin", "switch")
    assert card.graphicsEffect() is shadow


def test_new_modal_opened_by_close_callback_keeps_priority(cards):
    manager, add = cards
    add("settings", TOP, system_card=True)
    editor = add("editor", TOP, system_card=True)
    prompt = add("prompt", BOTTOM, system_card=True)
    manager.show_card("settings", "switch")
    manager.on_card_hidden("switch", "settings", lambda _: manager.show_card("prompt", "switch"))
    manager.show_card("editor", "switch")
    assert manager.is_card_visible("prompt", "switch")
    assert not prompt.isHidden() and editor.isHidden()


@pytest.mark.parametrize("side", [BOTTOM, TOP])
def test_status_open_callback_can_interrupt_remaining_rows(cards, side):
    manager, add = cards
    first = add("first", stackable=True, visible_when=lambda: True)
    second = add("second", side, stackable=True, visible_when=lambda: True)
    add("editor", TOP, system_card=True)
    manager.on_card_shown("switch", "first", lambda _: manager.show_card("editor", "switch"))
    manager.refresh_layer("switch", "default")
    assert manager.is_card_visible("editor", "switch")
    assert first.isHidden() and second.isHidden()


def test_direct_unregister_restores_status_without_a_hide_notification(cards):
    manager, add = cards
    row = add("queue", stackable=True, visible_when=lambda: True)
    add("system", system_card=True)
    manager.show_card("system", "switch")
    manager.unregister_card("system", "switch")
    assert manager.is_card_visible("queue", "switch") and not row.isHidden()


def test_opening_replacement_respects_changed_window_owner(cards):
    manager, add = cards
    add("plain")
    replacement = add("next")
    manager.show_card("plain", "switch")
    manager.on_card_hidden("switch", "plain", lambda _: manager.unregister_card("next", "switch"))
    manager.show_card("next", "switch")
    assert replacement.isHidden()
    assert manager._window_data["switch"]["visible_cards"][BOTTOM] is None


def test_direct_widget_deletion_releases_modal_and_container(cards, qtbot):
    manager, add = cards
    row = add("queue", stackable=True, visible_when=lambda: True)
    container = CardContainer(TOP)
    qtbot.addWidget(container)
    container.bind_card_manager(manager, "switch")
    popup = QWidget(container)
    popup.manages_popup_transition = True
    container.add_card("plugin", popup)
    manager.register_card("switch", TOP, "plugin", popup, system_card=True)
    manager.show_card("plugin", "switch")
    sip.delete(popup)
    assert not manager.is_card_visible("plugin", "switch")
    assert not row.isHidden()


def test_resize_burst_does_not_rescan_every_card(qtbot, monkeypatch):
    container = CardContainer(BOTTOM)
    qtbot.addWidget(container)
    card = QWidget(container)
    container.add_card("row", card)
    scans, expanded = [], []
    monkeypatch.setattr(card, "isHidden", lambda: scans.append(1) or True)
    monkeypatch.setattr(container, "_do_expand", lambda: expanded.append(1))
    for _ in range(100):
        container._schedule_expand(source="resize")
    qtbot.waitUntil(lambda: bool(expanded))
    assert len(scans) <= 1 and len(expanded) == 1


def test_plugin_that_emits_closed_during_hide_is_only_hidden_once(cards):
    manager, add = cards
    card = add("plugin", TOP, system_card=True)
    closed = []

    def hide():
        card.hide()
        if manager.is_card_visible("plugin", "switch"):
            manager.hide_card("plugin", "switch", from_widget=True)

    card.hide_card = hide
    manager.on_card_hidden("switch", "plugin", closed.append)
    manager.show_card("plugin", "switch")
    manager.hide_card("plugin", "switch")
    assert closed == ["plugin"]


def test_preserved_state_row_never_reruns_business_hooks(cards):
    manager, add = cards
    row = add("row", stackable=True, visible_when=lambda: True, preserve_state=True)
    calls = []
    row.show_card = lambda: calls.append("show")
    row.hide_card = lambda: calls.append("hide")
    manager.refresh_layer("switch", "default")
    assert not row.isHidden()
    manager.hide_card("row", "switch")
    assert row.isHidden() and not calls


def test_hidden_callback_can_replace_modal_in_same_container(cards):
    manager, add = cards
    add("row", stackable=True, visible_when=lambda: True)
    editor = add("editor", TOP, system_card=True)
    alert = add("alert", BOTTOM, system_card=True)
    manager.refresh_layer("switch", "default")
    manager.on_card_hidden("switch", "row", lambda _: manager.show_card("alert", "switch"))
    manager.show_card("editor", "switch")
    assert manager.is_card_visible("alert", "switch") and not alert.isHidden()
    assert editor.isHidden()


def test_status_open_callback_can_dismiss_next_row(cards):
    manager, add = cards
    add("first", stackable=True, visible_when=lambda: True)
    second = add("second", stackable=True, visible_when=lambda: True)
    third = add("third", stackable=True, visible_when=lambda: True)
    manager.on_card_shown("switch", "first", lambda _: manager.hide_card("second", "switch"))
    manager.refresh_layer("switch", "default")
    assert second.isHidden() and not manager.is_card_visible("second", "switch")
    assert not third.isHidden() and manager.is_card_visible("third", "switch")


def test_hidden_callback_can_interrupt_plain_replacement_with_modal(cards):
    manager, add = cards
    add("old")
    new = add("new")
    prompt = add("prompt", TOP, system_card=True)
    manager.show_card("old", "switch")
    manager.on_card_hidden("switch", "old", lambda _: manager.show_card("prompt", "switch"))
    manager.show_card("new", "switch")
    assert not prompt.isHidden() and new.isHidden()
