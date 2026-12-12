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
    assert page.action.text() == "Microsoft 登录暂未开放"
    assert not page.action.isEnabled()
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


    assert guide.account_button.text() == "个人信息"
    assert not hasattr(page, "client_id")
    if output := os.environ.get("DRIFOX_PROFILE_PREVIEW"):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        for widget, name in [(settings, "personal"), (guide, "guide")]:
            assert widget.grab().save(str(folder / f"{name}.png"))


def test_invalid_app_config_is_not_a_user_prompt(qtbot, monkeypatch):
    from app.widgets.cards.settings.personal_info_page import PersonalInfoPage

    monkeypatch.setenv("DRIFOX_ONEDRIVE_CLIENT_ID", "not-a-uuid")
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    assert not page.action.isEnabled()
    assert "尚未启用" in page.message.text()
    assert "客户端" not in page.message.text()


def test_oauth_first_then_sync_password(qtbot, monkeypatch):
    from types import SimpleNamespace
    from app.core.sync import onedrive
    from app.widgets.cards.settings import personal_info_page as module

    client_id = "00000000-0000-4000-8000-000000000001"
    monkeypatch.setenv("DRIFOX_ONEDRIVE_CLIENT_ID", client_id)
    monkeypatch.setattr("app.utils.secret_store.SecretStore", lambda: SimpleNamespace(available=True))
    page = module.PersonalInfoPage()
    qtbot.addWidget(page)
    events = []
    account = object()

    def authorize(identifier, cancel):
        events.append(("browser", identifier))
        return account

    def password(*args):
        events.append("password")
        return "sync-password-long", True

    def prepare(result, secret, cancel):
        events.append(("prepare", result, secret))
        return result

    monkeypatch.setattr(onedrive, "authorize_account", authorize)
    monkeypatch.setattr(onedrive, "prepare_sync", prepare)
    monkeypatch.setattr(module.QInputDialog, "getText", password)
    monkeypatch.setattr(page.service, "connect_onedrive", lambda result: events.append(("connected", result)) or True)
    assert page.action.text() == "使用 Microsoft 登录"
    page.action.click()
    qtbot.waitUntil(lambda: len(events) == 4, timeout=3000)
    assert events == [("browser", client_id), "password", ("prepare", account, "sync-password-long"), ("connected", account)]


def test_cancel_before_password(qtbot, monkeypatch):
    from types import SimpleNamespace
    from app.core.sync import onedrive
    from app.widgets.cards.settings import personal_info_page as module

    monkeypatch.setenv("DRIFOX_ONEDRIVE_CLIENT_ID", "00000000-0000-4000-8000-000000000001")
    monkeypatch.setattr("app.utils.secret_store.SecretStore", lambda: SimpleNamespace(available=True))
    monkeypatch.setattr(onedrive, "authorize_account", lambda _, cancel: cancel.wait(2) and object())
    prompts = []
    monkeypatch.setattr(module.QInputDialog, "getText", lambda *args: prompts.append(args))
    page = module.PersonalInfoPage()
    qtbot.addWidget(page)
    page.action.click()
    assert page.action.text() == "取消授权"
    page.action.click()
    qtbot.waitUntil(lambda: page._cancel is None, timeout=3000)
    assert not prompts and page.message.text() == "已取消授权。"


def test_missing_system_credential_store_blocks_before_password(qtbot, monkeypatch):
    from app.widgets.cards.settings import personal_info_page as module
    from app.widgets.cards.settings.personal_info_page import PersonalInfoPage

    monkeypatch.setenv("DRIFOX_ONEDRIVE_CLIENT_ID", "00000000-0000-4000-8000-000000000001")
    monkeypatch.setattr("app.utils.secret_store.SecretStore", lambda: type("Unavailable", (), {"available": False})())
    prompts = []
    monkeypatch.setattr(module.QInputDialog, "getText", lambda *args: prompts.append(args))
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    page._on_action()
    assert "凭据库" in page.message.text()
    assert not prompts
    assert page._cancel is None
