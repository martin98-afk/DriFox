from pathlib import Path
from unittest.mock import Mock
from plugins.integrations.sync.config_sync import auto_enable_if_bound


def test_startup_uses_single_restore_path():
    svc = Mock()
    svc.resume_if_bound.return_value = True
    assert auto_enable_if_bound(svc)
    svc.resume_if_bound.assert_called_once_with()
    assert "auto_enable_if_bound()" in Path("plugins/qt_frontend/desktop.py").read_text("utf8")
