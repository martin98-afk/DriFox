from unittest.mock import Mock, patch
import pytest
from plugins.integrations.sync import config_sync as cs


@pytest.mark.parametrize("state,connected,pending", [("disabled", False, False), ("idle", True, False), ("disabled", True, True)])
def test_resume_guards(monkeypatch, tmp_path, state, connected, pending):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    svc = cs.ConfigSyncService()
    svc._state, svc._resume_pending = state, pending
    with patch.object(cs.base_configuration.Settings, "get_instance") as get_cfg, patch.object(cs.threading, "Thread") as thread:
        get_cfg.return_value.personal_cloud_connected.value = connected
        assert not svc.resume_if_bound()
        thread.assert_not_called()


def test_disconnect_during_resume_ignores_stale_result(monkeypatch, tmp_path):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    svc = cs.ConfigSyncService()
    generation = svc._generation
    svc.disable()
    with patch.object(svc, "enable") as enable:
        svc._finish_resume(Mock(), generation)
        enable.assert_not_called()


@pytest.mark.parametrize("provider", ["Gitee", "GitHub"])
def test_binding_survives_stale_save(qtbot, monkeypatch, tmp_path, provider):
    """旧窗口的整份配置写入，不能改变绑定或重新激活已断开的账号。"""
    import json
    from plugins.integrations.sync.repository import Account
    from plugins.foundation.utils import secret_store

    cfg = cs.base_configuration.Settings.get_instance()
    monkeypatch.setattr(cfg, "file", tmp_path / "app.config")
    monkeypatch.setattr(cfg.personal_cloud_connected, "value", False)
    monkeypatch.setattr(cfg.personal_cloud_auto, "value", False)
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {})
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr(cs.ConfigSyncService, "_load_avatar", Mock())
    store = Mock(available=True)
    records = {}
    store.set.side_effect = lambda name, data: records.update({name: data}) or True
    store.get.side_effect = lambda name: records.get(name, "")
    store.delete.side_effect = lambda name: records.pop(name, None)
    monkeypatch.setattr(secret_store, "SecretStore", lambda: store)
    first = cs.ConfigSyncService()
    try:
        with patch.object(first, "request_sync") as initial_sync:
            assert first.connect_account(Account(provider, "demo", "fake-local-only"))
            initial_sync.assert_called_once_with()
        cfg.personal_cloud_connected.value = False
        cfg.save()
        disk = json.loads(cfg.file.read_bytes())
        assert disk["PersonalInfo"]["RepoConnected"] is True
        assert b"fake-local-only" not in cfg.file.read_bytes()
    finally:
        first.disable(clear_state=False)
    # 旧版本写入的整份配置连镜像也会覆盖，仍须从独立的本机标志恢复。
    disk["PersonalInfo"]["RepoConnected"] = False
    cfg.file.write_bytes(json.dumps(disk).encode())
    cfg.load()
    assert cfg.personal_cloud_connected.value is True
    second = cs.ConfigSyncService()
    try:
        assert second.resume_if_bound()
        qtbot.waitUntil(lambda: second.profile is not None, timeout=3000)
        assert (second.profile.provider, second.profile.login) == (provider, "demo")
        second.disconnect_account()
        assert second._credential_name() not in records
        cfg.personal_cloud_connected.value = True
        cfg.save()
        assert json.loads(cfg.file.read_bytes())["PersonalInfo"]["RepoConnected"] is False
        cfg.load()
        assert not cfg.personal_cloud_connected.value
        assert not second.resume_if_bound()
    finally:
        second.disable(clear_state=False)


@pytest.mark.parametrize("auto,expected_calls", [(True, 1), (False, 0)])
def test_resume_syncs_immediately_only_when_auto_enabled(monkeypatch, tmp_path, auto, expected_calls):
    from plugins.integrations.sync.repository import Account
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    svc = cs.ConfigSyncService()
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg.personal_cloud_connected, "value", True)
    monkeypatch.setattr(cfg.personal_cloud_auto, "value", auto)
    svc._resume_pending = True
    generation = svc._generation
    try:
        with patch.object(svc, "enable"), patch.object(svc, "request_sync") as request_sync:
            svc._finish_resume(Account("GitHub", "demo", "fake"), generation)
            assert request_sync.call_count == expected_calls
    finally:
        svc.disable(clear_state=False)
