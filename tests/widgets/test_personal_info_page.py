"""账户设置首屏、首次向导和页面切换回归。"""
import os
from pathlib import Path

from PyQt5.QtWidgets import QLabel


def test_personal_page_and_guide(qtbot, monkeypatch):
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from app.widgets.first_run_guide import FirstRunGuide

    monkeypatch.setattr("app.widgets.cards.settings.personal_info_page.login_available", lambda _: True)
    settings = LLMSettingsCard()
    qtbot.addWidget(settings)
    settings.resize(960, 690)
    settings.show()
    qtbot.wait(80)
    assert settings._current_tab == "personal"
    assert settings._page_title.text() == "个人信息"
    page = settings.personalInfoPage
    from app.widgets.cards.settings.web_settings_page import SettingsWebPage
    assert isinstance(page, SettingsWebPage)
    assert page.parentWidget() is settings
    doc = page.document()
    assert "使用 Gitee 登录" in doc and "使用 GitHub 登录" in doc
    assert "registerPage('personal'" in doc and "pi-cover" in doc
    from app.widgets.cards.settings.secret_mode_card import SecretModeSettingCard

    assert "立即同步" in doc and "API Key 保护方式" not in doc
    assert not {"pick", "reset", "password", "keyring", "none", "changePassword"}.intersection(page._actions)
    assert settings.findChildren(SecretModeSettingCard) == [settings.secretModeCard]
    personal = settings._page_layouts["personal"]
    assert personal.indexOf(settings.secretModeCard) == -1
    assert settings.secretModeCard.isVisible()
    assert "模式随云同步" in doc and "密钥同步已加密" in doc
    assert page.snapshot()["values"]["profile"]["encryptionKeyCount"] == 0
    page.run_action("sync")
    assert "请先选择" in page.snapshot()["values"]["profile"]["message"]
    page._notify("")
    settings._set_active_page("provider")
    assert settings.secretModeCard.isVisible()
    assert settings._page_layouts["provider"].indexOf(settings.secretModeCard) == -1
    settings._set_active_page("common")
    assert "workspaces_dir" in settings.commonWebSection.snapshot()["values"]
    settings._set_active_page("personal")
    assert page.isVisible() and settings.personalInfoPage is page
    assert settings.secretModeCard.isVisible()
    qtbot.wait(900)
    guide = FirstRunGuide()
    qtbot.addWidget(guide)
    guide.resize(760, 620)
    guide.show()
    qtbot.wait(80)
    assert any(item.text() == "账户云同步" for item in guide.findChildren(QLabel))
    assert guide.skip.isVisible()


    assert guide.account_button.text() == "配置同步"
    assert not hasattr(page, "client_id")
    if output := os.environ.get("DRIFOX_PROFILE_PREVIEW"):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        for widget, name in [(settings, "personal"), (guide, "guide")]:
            assert widget.grab().save(str(folder / f"{name}.png"))


def test_login_and_avatar(qtbot, monkeypatch):
    from types import SimpleNamespace
    from PyQt5.QtGui import QPixmap
    from app.core.sync import repository as repo
    from app.core.sync.config_sync import ConfigSyncService
    from app.widgets.cards.settings.personal_info_page import PersonalInfoPage

    monkeypatch.setattr(ConfigSyncService, "_instance", None)
    monkeypatch.setattr("app.widgets.cards.settings.personal_info_page.login_available", lambda _: True)
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    monkeypatch.setattr("app.utils.secret_store.SecretStore", lambda: SimpleNamespace(available=True))
    monkeypatch.setattr(repo, "authorize", lambda provider, *_: repo.Account(provider, "user", "fake"))
    events = []
    monkeypatch.setattr(page.service, "connect_account", lambda account: events.append(account.provider) or True)
    page.run_action("github")
    qtbot.waitUntil(lambda: events == ["GitHub"])
    page.run_action("gitee")
    qtbot.waitUntil(lambda: events == ["GitHub", "Gitee"])
    monkeypatch.setattr(page.cfg.personal_cloud_connected, "value", True)
    page.service._drive = SimpleNamespace(account=repo.Account("GitHub", "user", "fake"))
    page.service.avatar = QPixmap(48, 48)
    page.service.avatar.fill()
    page.service.profileChanged.emit()
    data = page.snapshot()["values"]["profile"]
    assert data["avatar"].startswith("data:image/png;base64,") and data["connected"]
    assert data["provider"] == "GitHub" and "fake" not in str(data)
    monkeypatch.setattr(page.service, "request_sync", lambda: events.append("sync"))
    page.run_action("sync")
    assert events[-1] == "sync"
    monkeypatch.setattr(page.cfg, "save", lambda: None)
    monkeypatch.setattr(page.cfg.personal_nickname, "value", "")
    page.apply_value("nickname", "  星夜  ")
    assert page.snapshot()["values"]["profile"]["nickname"] == "星夜"
    monkeypatch.setattr(page.cfg.personal_cloud_auto, "value", True)
    page.apply_value("auto", "false")
    assert not page.snapshot()["values"]["profile"]["auto"]


def test_no_oauth_never_prompts_for_token(qtbot, monkeypatch):
    from unittest.mock import Mock
    from app.widgets.cards.settings import personal_info_page as module
    from app.core.sync import repository
    from PyQt5.QtWidgets import QDialog

    monkeypatch.setattr(module, "login_available", lambda _: False)
    dialog = Mock(return_value=0)
    monkeypatch.setattr(QDialog, "exec_", dialog)
    auth = Mock()
    monkeypatch.setattr(repository, "authorize", auth)
    page = module.PersonalInfoPage()
    qtbot.addWidget(page)
    monkeypatch.setattr(page.cfg.personal_cloud_connected, "value", False)
    for name in ("gitee", "github"):
        page.run_action(name)
        assert "浏览器授权" in page.snapshot()["values"]["profile"]["message"]
    assert "个人令牌" not in page.document()
    auth.assert_not_called()
    dialog.assert_not_called()
