"""合成配置验证密钥偏好边界，不访问系统凭据库。"""

from unittest.mock import Mock

import pytest


@pytest.fixture
def settings(monkeypatch):
    from plugins.foundation.utils import secret_preferences as actions

    cfg = Mock(_secret_password="synthetic", _cipher_backup={}, secrets_locked=False, _unlock_prompt_claimed=False)
    store = Mock(available=True)
    monkeypatch.setattr(actions, "Settings", Mock(get_instance=lambda: cfg))
    monkeypatch.setattr(actions, "secret_store", Mock(SecretStore=lambda: store, provider_account=lambda key: "p:" + key))
    return actions, cfg, store


def test_failed_changes_never_remember(settings):
    actions, cfg, _ = settings
    cfg.unlock_secrets.return_value = False
    assert not actions.unlock("wrong", True)
    assert not actions.change_password("wrong", "new")[0]
    cfg.set_secret_password.assert_not_called()
    cfg.remember_secret_password.assert_not_called()
    cfg.secrets_locked = True
    assert actions.claim_unlock_prompt() and not actions.claim_unlock_prompt()
    assert not actions.switch_mode(actions.MODE_NONE, "")[0]
    cfg.switch_secret_mode.assert_not_called()


def test_removed_provider_only(settings):
    actions, cfg, store = settings
    cfg.llm_saved_providers.value = {"retained": {}}
    assert not actions.purge_removed_provider("retained")
    store.delete.assert_not_called()
    actions.purge_removed_provider("gone")
    store.delete.assert_called_once_with("p:gone")


def test_mode_state_is_read_only_and_distinguishes_backup_from_lock(settings):
    actions, cfg, store = settings
    cfg.secret_mode.value = actions.MODE_PASSWORD
    cfg._cipher_backup = {"account": "synthetic-backup"}
    assert actions.mode_state() == {
        "mode": actions.MODE_PASSWORD, "encrypted": True, "locked": False,
        "has_password": True, "toggle_target": actions.MODE_NONE,
    }
    cfg.secrets_locked = True
    assert actions.mode_state()["locked"] is True
    cfg.secret_mode.value = actions.MODE_NONE
    assert actions.mode_state()["toggle_target"] == actions.MODE_KEYRING
    cfg.secret_mode.value = ""
    assert actions.mode_state()["mode"] == actions.MODE_KEYRING
    cfg.switch_secret_mode.assert_not_called()
    assert not store.mock_calls
