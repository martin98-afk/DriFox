"""两种设置界面使用同一安全选项协议，无需加载窗口。"""

from unittest.mock import Mock

import pytest

from plugins.qt_frontend.dependencies import security_settings
from plugins.tool_backend.toolkit.sandbox import SandboxConfig


@pytest.fixture
def config(tmp_path, monkeypatch):
    cfg = SandboxConfig(config_path=str(tmp_path / "local.json"))
    monkeypatch.setattr(SandboxConfig, "_instance", cfg)
    return cfg


@pytest.mark.parametrize(
    "key,value",
    [
        ("approval.mode", "ai"),
        ("gateway_auto_approve", True),
        ("sandbox_enabled", "unrecognized"),
        ("job_cpu_time_ms", -1),
        ("job_memory_mb", 65537),
        ("windows_file_access", "all"),
        ("approval_timeout", "86401"),
        ("approval_action", "other"),
        ("path_whitelist", "null"),
    ],
)
def test_unknown_or_invalid_changes_never_write_policy(config, key, value):
    before = security_settings.security_view()
    with pytest.raises(ValueError):
        security_settings.change_security(key, value)
    assert security_settings.security_view() == before
    assert not config._path.exists()


def test_security_receipts_and_detached_rule_lists(config):
    state = security_settings.change_rule("path_blacklist", add="sample")
    assert state["rule_count"] == 1
    state["values"]["path_blacklist"].clear()
    assert config.get("path.blacklist") == ["sample"]
    assert security_settings.change_security("sandbox_enabled", True)["network_rules"]
    assert not security_settings.change_security("network_enabled", False)["network_rules"]
    assert security_settings.change_rule("path_blacklist", remove=0)["rule_count"] == 0
    security_settings.change_security("backup_limit_mb", 256)
    assert security_settings.security_view()["values"]["backup_limit_mb"] == 256
    assert SandboxConfig(config._path).get("backup_limit_mb") == 256


def test_cleanup_bound_to_application_data(config, monkeypatch, tmp_path):
    from plugins.foundation.utils import app_paths, file_operation_recorder

    cleanup = Mock(return_value={"file_backups_removed": ["sensitive"], "snapshots_removed": []})
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(file_operation_recorder, "cleanup_backups_partitioned", cleanup)
    config.set("backup_limit_mb", 0)
    assert security_settings.cleanup_backups() == {"edits": 0, "snapshots": 0}
    cleanup.assert_not_called()
    config.set("backup_limit_mb", 100)
    assert security_settings.cleanup_backups() == {"edits": 1, "snapshots": 0}
    cleanup.assert_called_once_with(tmp_path / "backups", 100)
