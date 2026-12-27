"""命令卡片在混合置顶及跨类型重名时保留同样的候选和分区。"""


def test_mixed_pin_and_type_filters(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import command_card as cards

    pins = {"command:normal", "command:ui", "skill:normal", "agent:ui", "prompt:ui"}
    monkeypatch.setattr(cards, "get_pinned_keys", pins.copy)
    card = cards.CommandCard()
    qtbot.addWidget(card)
    card._all_items = [
        {"type": kind, "name": name, "description": "工作区", "subtype": "ui_plugin" if name == "ui" else ""}
        for kind in ("command", "skill", "agent", "prompt")
        for name in ("normal", "ui", "other", "other2")
    ]
    for _ in range(2):
        card.load_items("")
        all_items = card._filtered_items.copy()
        assert len(all_items) == 16
        for query in ("#ui", "#cmd", "#skill", "#agent", "#prompt", "type:skill|type:ui", "#cmd #agent normal|工作区"):
            kinds, text = card._parse_type_filter(query)
            expected = [item for item in all_items if card._matches_type_filter(item, kinds)]
            card.load_items(query, incremental=True)
            assert card._filtered_items == expected
            assert card._group_starts == card._collect_group_starts()
            assert card._current_text_query == text
            assert card._divider_count == len(card._group_starts) - 1
        pins.clear()
    card.dismiss()
