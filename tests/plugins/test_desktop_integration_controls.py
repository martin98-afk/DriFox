"""真实 Qt 入口与本地 API 边界，仅使用合成数据，不启动监听。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_gateway_uses_committed_settings_and_preserves_host(monkeypatch):
    from plugins.integrations.local_service import desktop
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    port = SimpleNamespace(value=8765, validator=Mock(validate=lambda p: 1024 <= p <= 65535))
    cfg = SimpleNamespace(llm_api_enabled=SimpleNamespace(value=False), llm_api_port=port)
    monkeypatch.setattr(desktop, "base_settings", lambda: cfg)
    listener = Mock(host="127.0.0.1")
    monkeypatch.setattr(desktop.api_server, "get_llm_api_service", lambda: listener)
    stop = Mock()
    monkeypatch.setattr(desktop.api_server, "stop_llm_api_service", stop)
    monkeypatch.setattr(desktop.api_server, "is_service_running", lambda: listener.start.called)
    LLMSettingsCard._on_llm_api_enabled_changed(None, True)
    listener.start.assert_not_called()
    cfg.llm_api_enabled.value = True
    LLMSettingsCard._on_llm_api_port_changed(None, 9999)
    listener.start.assert_not_called()
    LLMSettingsCard._on_llm_api_enabled_changed(None, True)
    listener.start.assert_called_once_with(background=True)
    assert listener.port == 8765
    port.value = 3210
    LLMSettingsCard._on_llm_api_port_changed(None, 9999)
    assert listener.port == 3210 and listener.host == "127.0.0.1"
    port.value = 1
    with pytest.raises(ValueError):
        desktop.port_changed()
    assert listener.port == 3210 and listener.start.call_count == 2
    cfg.llm_api_enabled.value = False
    LLMSettingsCard._on_llm_api_enabled_changed(None, False)
    stop.assert_called_once_with()


def test_gateway_replacement_and_public_projection(monkeypatch, tmp_path):
    from plugins.integrations.local_service import desktop

    cls = desktop.api_server.LLMAPIService
    monkeypatch.setattr(cls, "_session_handler", None)
    stop = Mock()
    monkeypatch.setattr(desktop.api_server, "stop_llm_api_service", stop)
    release = desktop.bind(dict, str)
    data = {"model": "test", "API_KEY": "dummy-1234", "headers": {"private": 1}}
    current = desktop.bind(lambda: data, lambda: tmp_path)
    release()
    stop.assert_not_called()
    handler = cls.get_session_handler()
    assert handler.public_model_config() == {"model": "test", "API_KEY": "***1234"}
    assert handler._workdir() == str(tmp_path)
    current()
    current()
    assert cls.get_session_handler() is None
    stop.assert_called_once_with()


def test_restore_failed_power_request(monkeypatch):
    from plugins.integrations.system import desktop_power

    cfg = Mock()
    cfg.lock_screen_remote_enabled.value = True
    monkeypatch.setattr(desktop_power, "base_settings", lambda: cfg)
    monkeypatch.setattr(desktop_power, "sys", SimpleNamespace(platform="linux"))
    manager = Mock()
    manager.enable.return_value = {"enabled": False}
    monkeypatch.setattr(desktop_power.lock_screen_remote, "get_lock_screen_remote_manager", lambda: manager)
    with pytest.raises(RuntimeError):
        desktop_power.restore()
    manager.enable.assert_called_once_with(lock_now=False, keep_display_on=True)
    cfg.set.assert_called_once_with(cfg.lock_screen_remote_enabled, False, save=True)
    desktop_power.release()
    manager.disable.assert_called_once_with()
