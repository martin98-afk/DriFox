"""账户设置首屏、首次向导和页面切换回归。"""
import os
from pathlib import Path

from PyQt5.QtWidgets import QLabel


def test_personal_page_and_guide(qtbot, monkeypatch):
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from app.widgets.first_run_guide import FirstRunGuide

    monkeypatch.delenv("DRIFOX_ONEDRIVE_CLIENT_ID", raising=False)
    settings = LLMSettingsCard()
    qtbot.addWidget(settings)
    settings.resize(960, 690)
    settings.show()
    qtbot.wait(80)
    assert settings._current_tab == "personal"
    assert settings._page_title.text() == "个人信息"
    page = settings.personalInfoPage
    assert page.action.isVisible()
    settings._set_active_page("provider")
    assert settings.secretModeCard.isVisible()
    settings._set_active_page("personal")
    assert page.action.isVisible()
    guide = FirstRunGuide()
    qtbot.addWidget(guide)
    guide.resize(760, 620)
    guide.show()
    qtbot.wait(80)
    assert any(item.text() == "账户云同步" for item in guide.findChildren(QLabel))
    assert guide.skip.isVisible()
    if output := os.environ.get("DRIFOX_PROFILE_PREVIEW"):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        for widget, name in [(settings, "personal"), (guide, "guide")]:
            assert widget.grab().save(str(folder / f"{name}.png"))
