"""账户设置首屏、首次向导和页面切换回归。"""
import os
from pathlib import Path

import pytest
from PyQt5.QtWidgets import QLabel


def test_personal_page_and_guide(qtbot, monkeypatch):
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from plugins.qt_frontend.widgets.first_run_guide import FirstRunGuide

    monkeypatch.setattr("plugins.integrations.sync.repository.login_available", lambda _: True)
    monkeypatch.setattr(Settings.get_instance().llm_saved_providers, "value", {})
    settings = LLMSettingsCard()
    qtbot.addWidget(settings)
    settings.resize(960, 690)
    settings.show()
    qtbot.wait(80)
    assert settings._current_tab == "personal"
    assert settings._page_title.text() == "个人信息"
    page = settings.personalInfoPage
    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage
    assert isinstance(page, SettingsWebPage)
    assert settings.isAncestorOf(page)
    doc = page.document()
    assert "使用 Gitee 登录" in doc and "使用 GitHub 登录" in doc
    assert "registerPage('personal'" in doc and "pi-cover" in doc
    from plugins.qt_frontend.widgets.cards.settings.secret_mode_card import SecretModeSettingCard

    assert "立即同步" in doc and "API Key 保护方式" not in doc
    assert not {"pick", "reset", "password", "keyring", "none", "changePassword"}.intersection(page._actions)
    assert settings.findChildren(SecretModeSettingCard) == [settings.secretModeCard]
    personal = settings._page_layouts["personal"]
    assert personal.indexOf(settings.secretModeCard) == -1
    assert settings.secretModeCard.isHidden()  # 仅用作原生控制器，显示由个人页负责
    assert "API Key 加密方式" in doc and "系统钥匙串" in doc and "密码加密" in doc
    assert page.snapshot()["values"]["profile"]["encryption"]["keyCount"] == 0
    page.run_action("sync")
    assert "请先选择" in page.snapshot()["values"]["profile"]["message"]
    page._notify("")
    settings._set_active_page("provider")
    assert settings.secretModeCard.isHidden()  # 仅用作原生控制器，显示由个人页负责
    assert settings._page_layouts["provider"].indexOf(settings.secretModeCard) == -1
    settings._set_active_page("common")
    assert "workspaces_dir" in settings.commonWebSection.snapshot()["values"]
    assert "notify_skip_focused" in settings.commonWebSection.snapshot()["values"]
    assert "notify_skip_focused" in settings.commonWebSection._writers
    settings._set_active_page("personal")
    assert page.isVisible() and settings.personalInfoPage is page
    assert "pi-secret-choices" in page.document() and "secretToggle" in page._writers
    assert settings.secretModeCard.isHidden()  # 仅用作原生控制器，显示由个人页负责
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
    from plugins.integrations.sync import repository as repo
    from plugins.integrations.sync.config_sync import ConfigSyncService
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage

    monkeypatch.setattr(ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.integrations.sync.repository.login_available", lambda _: True)
    service = ConfigSyncService.get_instance()
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    monkeypatch.setattr("plugins.foundation.utils.secret_store.SecretStore", lambda: SimpleNamespace(available=True))
    monkeypatch.setattr(repo, "authorize", lambda provider, *_: repo.Account(provider, "user", "fake"))
    events = []
    monkeypatch.setattr(service, "connect_account", lambda account: events.append(account.provider) or True)
    page.run_action("github")
    qtbot.waitUntil(lambda: events == ["GitHub"])
    page.run_action("gitee")
    qtbot.waitUntil(lambda: events == ["GitHub", "Gitee"])
    monkeypatch.setattr(page.cfg.personal_cloud_connected, "value", True)
    service._drive = SimpleNamespace(account=repo.Account("GitHub", "user", "fake"))
    service.avatar = QPixmap(48, 48)
    service.avatar.fill()
    service.profileChanged.emit()
    data = page.snapshot()["values"]["profile"]
    assert data["avatar"].startswith("data:image/png;base64,") and data["connected"]
    assert data["provider"] == "GitHub" and "fake" not in str(data)
    monkeypatch.setattr(service, "request_sync", lambda: events.append("sync"))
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
    from plugins.qt_frontend.widgets.cards.settings import personal_info_page as module
    from plugins.integrations.sync import repository
    from PyQt5.QtWidgets import QDialog

    monkeypatch.setattr("plugins.integrations.sync.repository.login_available", lambda _: False)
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

@pytest.mark.parametrize("mode,requested,expected", [("keyring", "false", False), ("none", "true", True)])
def test_personal_secret_toggle_bridge(qtbot, monkeypatch, mode, requested, expected):
    from unittest.mock import Mock
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage

    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg.secret_mode, "value", mode)
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg.personal_cloud_connected, "value", False)
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    card = Mock()
    refresh = Mock()
    monkeypatch.setattr(page, "call_js", refresh)
    page.bind_secret_mode_card(card)
    refresh.reset_mock()
    page.apply_value("secretToggle", requested)
    card._on_switch_changed.assert_called_once_with(expected)
    # 控制器未修改配置（例如取消解锁）时必须回推原状态。
    assert refresh.call_args.args[1]["secretMode"] == mode
    page.apply_value("secretToggle", "invalid")
    card._on_switch_changed.assert_called_once_with(expected)
    for action, target in (("secretKeyring", "keyring"), ("secretPasswordMode", "password")):
        page.run_action(action)
        card._on_row_selected.assert_called_with(target)
    assert "API Key 加密方式" in page.document()


def test_locked_secret_status_is_visible_during_mode_migration(qtbot, monkeypatch):
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage

    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg.secret_mode, "value", "keyring")
    monkeypatch.setattr(cfg, "_secrets_locked", True)
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    encryption = page.snapshot()["values"]["profile"]["encryption"]
    assert encryption["locked"] is True
    assert encryption["status"] == "密钥已锁定，请输入密码解锁"
