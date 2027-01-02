"""组件卡搜索、分批挂载与热重载交错时保留正确的控件。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip

from plugins.extension_host import component_items
from plugins.extension_host.component_items import ComponentItem
from plugins.extension_host.services import desktop_plugins
from plugins.qt_frontend import dependencies
from plugins.qt_frontend.widgets.cards.settings import plugin_components_card as widgets


@pytest.fixture
def catalog(monkeypatch, qtbot):
    items = [ComponentItem("first", "首项", "识别语音"), ComponentItem("second", "次项")]
    plugins = [
        SimpleNamespace(name=name, is_system=True, description="旧描述", components={"tools": True})
        for name in ("alpha", "beta")
    ]
    disabled = set()
    switches = SimpleNamespace(
        get_enabled_plugins=Mock(side_effect=lambda: plugins),
        disabled_keys=lambda: frozenset(disabled),
        is_component_enabled=lambda name, comp: f"{name}:{comp}" not in disabled,
        disabled_items=lambda name, comp: [k.split(":", 2)[2] for k in disabled if k.startswith(f"{name}:{comp}:")],
        item_filter=lambda name, comp: lambda item: f"{name}:{comp}:{item}" not in disabled,
    )
    # Exercise the actual backend component projection; only fixtures replace
    # the manager and file/registration enumeration, never the selection rule.
    monkeypatch.setattr(desktop_plugins, "_manager", lambda: switches)
    monkeypatch.setattr(dependencies, "component_switches", desktop_plugins)
    monkeypatch.setattr(component_items, "list_component_items", lambda *_: items)
    monkeypatch.setattr(component_items, "build_item_index", lambda: {p.name: {"tools": items} for p in plugins})
    monkeypatch.setattr(component_items, "invalidate_item_index", Mock())
    monkeypatch.setattr(widgets, "_prime_tool_counts", lambda *_: None)
    monkeypatch.setattr(widgets, "estimate_component_tokens", lambda *_: (0, len(items), len(items)))
    monkeypatch.setattr(widgets, "_tokens_cache", {})
    monkeypatch.setattr(widgets, "_FIRST_BATCH", 1)
    card = widgets.PluginComponentsCard()
    qtbot.addWidget(card)
    card.setExpand(True)
    card.show()
    qtbot.waitUntil(lambda: len(card._pool) == len(plugins))
    return SimpleNamespace(card=card, items=items, plugins=plugins, disabled=disabled, switches=switches)


def _search(card, text, qtbot):
    card._search_bar.setText(text)
    card._search_timer.stop()
    card._rebuild()
    qtbot.waitUntil(lambda: not card._batch_timer.isActive())


def test_each_queued_toggle_refreshes_its_own_section(catalog, qtbot, monkeypatch):
    card = catalog.card
    updates = []
    monkeypatch.setattr(card, "_refresh_after_reload", updates.append)
    targets = [("alpha", "tools"), ("beta", "tools"), None]
    switches = catalog.switches
    switches.set_component_enabled = lambda name, comp, enabled: catalog.disabled.add(f"{name}:{comp}")
    switches.set_item_enabled = lambda name, comp, item, enabled: catalog.disabled.add(f"{name}:{comp}:{item}")
    switches.is_item_enabled = lambda name, comp, item: f"{name}:{comp}:{item}" not in catalog.disabled
    monkeypatch.setattr(desktop_plugins, "on_plugin_component_toggled", lambda *_: {"tools": True})
    monkeypatch.setattr(desktop_plugins, "on_plugin_item_toggled", lambda *_: {"tools": True})
    for target in targets[:2]:
        card._on_component_toggled(*target, False)
    card._on_item_toggled("alpha", "tools", "first", False)
    assert not updates
    qtbot.waitUntil(lambda: len(updates) == len(targets))
    assert updates == targets


def test_repeated_search_reuses_rows_and_restores_every_batch(catalog, qtbot):
    card = catalog.card
    _search(card, "fir", qtbot)
    row = card._pool["beta"].component_row("tools")
    first = row._item_rows["first"]
    assert row.is_expanded and row._item_rows["second"].isHidden()
    _search(card, "first", qtbot)
    assert row._item_rows["first"] is first
    _search(card, "", qtbot)
    assert not row._item_rows["second"].isHidden()


def test_filter_reset_reveals_late_sections(catalog, qtbot):
    card = catalog.card
    _search(card, "first", qtbot)
    _search(card, "", qtbot)
    for section in card._pool.values():
        row = section.component_row("tools")
        assert row.is_expanded and not row._item_rows["second"].isHidden()


def test_refresh_drops_unloaded_widgets_and_updates_changed_sections(catalog, qtbot):
    card = catalog.card
    old = card._pool["alpha"]
    catalog.plugins.pop(0)
    catalog.switches.get_enabled_plugins.reset_mock()
    card.refresh_components()
    assert catalog.switches.get_enabled_plugins.call_count == 1
    assert set(card._pool) == {"beta"}
    qtbot.waitUntil(lambda: sip.isdeleted(old))
    catalog.plugins[0].description = "新版插件"
    card.refresh_components()
    _search(card, "新版插件", qtbot)
    assert card._pool["beta"]._desc_label.toolTip() == "新版插件"


def test_force_reload_updates_expanded_items(catalog, qtbot):
    card = catalog.card
    row = card._pool["alpha"].component_row("tools")
    row._expand_btn.click()
    assert list(row._item_rows) == ["first", "second"]
    catalog.items[:] = [ComponentItem("first", "已改名")]
    card.refresh_components(force=True)
    qtbot.waitUntil(lambda: not card._batch_timer.isActive())
    assert list(row._item_rows) == ["first"]
    assert row._item_rows["first"]._name_label.text() == "已改名"


def test_search_can_find_descriptions_and_reenable_last_disabled_tool(catalog, qtbot):
    card = catalog.card
    _search(card, "语音", qtbot)
    assert len(card._visible) == 2
    catalog.items.clear()
    catalog.disabled.add("alpha:tools:first")
    _search(card, "first", qtbot)
    assert [entry[0] for entry, _ in card._visible] == ["alpha"]
    row = card._pool["alpha"].component_row("tools")
    assert not row._side_effect_only and not row._expand_btn.isHidden()
    assert row.is_expanded and not row._item_rows["first"].switch.isChecked()


def test_empty_search_keeps_empty_hint_in_layout(catalog, qtbot):
    card = catalog.card
    _search(card, "未找到的插件", qtbot)
    assert card._body_layout.indexOf(card._tail_widget) >= 0
    assert not card._empty_label.isHidden()


def test_expanding_matching_plugin_does_not_hide_unrelated_item_names(catalog, qtbot):
    card = catalog.card
    _search(card, "alpha", qtbot)
    row = card._pool["alpha"].component_row("tools")
    row._expand_btn.click()
    assert row.is_expanded
    assert all(not item.isHidden() for item in row._item_rows.values())


def test_changed_hits_update_in_place_and_metadata_invalidates(catalog, qtbot):
    card = catalog.card
    _search(card, "first", qtbot)
    row = card._pool["alpha"].component_row("tools")
    _search(card, "second", qtbot)
    assert row._item_rows["first"].isHidden() and not row._item_rows["second"].isHidden()
    catalog.items[-1] = ComponentItem("second", "重命名")
    _search(card, "second", qtbot)
    assert row._item_rows["second"]._name_label.text() == "重命名"


def test_theme_restyles_once_only_when_colors_change(catalog, monkeypatch):
    card = catalog.card
    section = card._pool["alpha"]
    row = section.component_row("tools")
    row._expand_btn.click()
    label = row._item_rows["first"]._name_label
    monkeypatch.setattr(widgets.Colors, "refresh", lambda: None)
    set_label = Mock(wraps=label.setStyleSheet)
    monkeypatch.setattr(label, "setStyleSheet", set_label)
    card.refresh_style()
    set_label.assert_not_called()
    monkeypatch.setattr(widgets.Colors, "TEXT_PRIMARY", "#135724")
    monkeypatch.setattr(widgets.Colors, "TEXT_MUTED", "#246813")
    card.refresh_style()
    card.refresh_style()
    set_label.assert_called_once()
    assert "#135724" in label.styleSheet()
    assert "#135724" in section._name_label.styleSheet()
    assert "#246813" in row._token_label.styleSheet()


def test_enabling_an_item_restores_siblings_after_reload(catalog, qtbot, monkeypatch):
    card = catalog.card
    row = card._pool["alpha"].component_row("tools")
    switches = catalog.switches
    catalog.disabled.add("alpha:tools")
    switches.is_item_enabled = lambda *_: False
    switches.set_component_enabled = lambda *_: catalog.disabled.discard("alpha:tools")
    switches.set_item_enabled = lambda *_: None
    switches.item_filter = lambda name, comp: lambda item: f"{name}:{comp}" not in catalog.disabled
    monkeypatch.setattr(desktop_plugins, "on_plugin_item_toggled", lambda *_: True)
    card.refresh_components()
    row._expand_btn.click()
    assert not row._item_rows["second"].switch.isChecked()
    row._item_rows["first"].switch.setChecked(True)
    qtbot.waitUntil(lambda: row._item_rows["second"].switch.isChecked())
    assert row.switch.isChecked()


def test_disabling_whole_component_keeps_filter_active(catalog, qtbot, monkeypatch):
    card = catalog.card
    switches = catalog.switches
    switches.set_component_enabled = lambda name, comp, _: catalog.disabled.add(f"{name}:{comp}")
    switches.item_filter = lambda name, comp: lambda item: f"{name}:{comp}" not in catalog.disabled
    reload = Mock(return_value=True)
    monkeypatch.setattr(desktop_plugins, "on_plugin_component_toggled", reload)
    _search(card, "first", qtbot)
    row = card._pool["alpha"].component_row("tools")
    assert row._item_rows["second"].isHidden()
    row.switch.setChecked(False)
    qtbot.waitUntil(lambda: reload.called)
    assert row._item_rows["second"].isHidden()
    assert not row._item_rows["first"].isHidden()
    assert not row._item_rows["first"].switch.isChecked()
