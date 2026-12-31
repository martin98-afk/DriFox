"""同步仓库外观偏好时，已打开的外观页应收到整批最终值。"""

import pytest

from plugins.qt_frontend.utils import theme_mode


@pytest.mark.ui
def test_synced_mode_and_style_reuse_swatches_until_tone_changes(ui_app, qtbot, monkeypatch):
    from plugins.integrations.sync.config_sync import ConfigSyncService
    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    cfg = chat.cfg
    style, mode = cfg.ui_theme_style, cfg.ui_theme_mode
    original = (style.value, mode.value, bool(cfg.ui_light_mode.value))
    previous = chat._settings_popup
    was_visible = previous is not None and previous.isVisible()
    previous_tab = previous._current_tab if previous is not None else None

    def sync(*changes):
        ConfigSyncService._apply_preference_changes(cfg, changes)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)

    try:
        monkeypatch.setattr(theme_mode.system_theme, "system_prefers_light", lambda: False)
        sync((mode, "dark"), (style, "true-black"))
        if not was_visible:
            chat._open_settings_popup()
        card = chat._settings_popup
        card._set_active_page("appearance")
        page = card.appearanceWebSection
        received = []
        update = page.update_theme_sections

        def record(**kwargs):
            update(**kwargs)
            values = page.snapshot()["values"]
            received.append((values["theme_style"], values["theme_mode"], kwargs["options"] is not None))

        monkeypatch.setattr(page, "update_theme_sections", record)
        sync((style, "ocean"))
        sync((mode, "auto"))
        sync((style, "lumia"), (mode, "light"))
        assert received == [("ocean", "dark", False), ("ocean", "auto", False), ("lumia", "light", True)]
    finally:
        monkeypatch.setattr(theme_mode.system_theme, "system_prefers_light", lambda: original[2])
        sync((style, original[0]), (mode, original[1]))
        card = chat._settings_popup
        if card is not None:
            if previous_tab is not None:
                card._set_active_page(previous_tab)
            if not was_visible:
                card._on_close()
            if previous is None:
                get_global_card_controller().invalidate_settings_popup()
