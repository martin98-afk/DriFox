from unittest.mock import Mock, patch
import pytest
from app.core.sync import config_sync as cs


@pytest.mark.parametrize("state,connected,pending", [("disabled", False, False), ("idle", True, False), ("disabled", True, True)])
def test_resume_guards(monkeypatch, tmp_path, state, connected, pending):
    monkeypatch.setattr(cs, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    svc = cs.ConfigSyncService()
    svc._state, svc._resume_pending = state, pending
    with patch.object(cs.Settings, "get_instance") as get_cfg, patch.object(cs.threading, "Thread") as thread:
        get_cfg.return_value.personal_cloud_connected.value = connected
        assert not svc.resume_if_bound()
        thread.assert_not_called()


def test_disconnect_during_resume_ignores_stale_result(monkeypatch, tmp_path):
    monkeypatch.setattr(cs, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    svc = cs.ConfigSyncService()
    generation = svc._generation
    svc.disable()
    with patch.object(svc, "enable") as enable:
        svc._finish_resume(Mock(), generation)
        enable.assert_not_called()
