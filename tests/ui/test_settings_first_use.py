"""按需加载设置资源后，首开、重开与选模交互均须正常。"""

import pytest

pytestmark = pytest.mark.ui


def test_settings_pages_and_model_selector_on_first_use(ui_app, qtbot):
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(420, 360)
    picker.set_providers_data([("示例", ["model-a", "model-b"], True)], "示例", "model-a")
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=10000)
    picker.refresh_style()
    with qtbot.waitSignal(picker.modelSelected) as signal:
        picker._bridge.choose(picker._revision, 1)
    assert signal.args == ["示例", "model-b"]
    picker.hide()

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 690)
    card.show()
    assert card.secretModeCard is not None
    card._set_active_page("context")
    context = card._context_pipeline_page
    qtbot.waitUntil(lambda: context.isVisible() and not context._view._image.isNull(), timeout=10000)
    card._ensure_plugins_page()
    plugins = card.pluginSettingsPage
    card._set_active_page("personal")
    card._set_active_page("context")
    card._ensure_plugins_page()
    assert context is card._context_pipeline_page
    assert plugins is not None and plugins is card.pluginSettingsPage
