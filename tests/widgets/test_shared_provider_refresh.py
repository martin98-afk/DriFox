"""配置订阅归刷新服务和设置页，独立于已打开的聊天窗口数量。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget

from plugins.foundation.infra.dispatch import Channel
from plugins.model_backend import dependencies as backend
from plugins.model_backend.core.modelmeta import model_refresh_service as refresh
from plugins.qt_frontend import dependencies as frontend
from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as settings


@pytest.fixture
def shared(qapp, monkeypatch):
    item = SimpleNamespace(value={"a": {refresh.KEY_AUTO_REFRESH: True}}, valueChanged=Channel())
    config = SimpleNamespace(llm_saved_providers=item)
    service = refresh.ModelRefreshService()
    monkeypatch.setattr(backend, "base_settings", lambda: config)
    monkeypatch.setattr(frontend, "model_refresh", lambda: service)
    monkeypatch.setattr(settings, "base_settings", lambda: config)
    monkeypatch.setattr(service, "sync_from_config", Mock(wraps=service.sync_from_config))
    try:
        yield item, service
    finally:
        service.stop()


def test_windows_share_one_refresh_schedule_and_release_it_when_disabled(shared):
    item, service = shared
    for _ in range(12):
        service.start()
    service.sync_from_config.assert_called_once()
    assert service._active == {"a"}
    assert service._timer is not None
    item.value = {}
    item.valueChanged.emit({})
    assert service.sync_from_config.call_count == 2
    assert not service._active and service._timer is None
    service.stop()
    assert not item.valueChanged.has_listeners()
    item.value = {"b": {refresh.KEY_HEALTH_CHECK: True}}
    item.valueChanged.emit(item.value)
    assert service.sync_from_config.call_count == 2
    service.start()
    assert service._active == {"b"} and service._timer is not None


def test_settings_receive_refresh_once_without_a_chat_window(shared, qtbot, monkeypatch):
    item, service = shared
    card = QWidget()
    bridge = settings._ProviderListBridge(card)
    updated = Mock()
    monkeypatch.setattr(bridge, "_refresh_items", updated)
    try:
        service.refresh_finished.emit("x", "ok", "ok", [])
        qtbot.waitUntil(lambda: updated.call_count == 1, timeout=1000)
        item.valueChanged.emit(item.value)
        item.valueChanged.emit(item.value)
        qtbot.waitUntil(lambda: updated.call_count == 2, timeout=1000)
        item.valueChanged.emit(item.value)
    finally:
        sip.delete(card)
    assert not item.valueChanged.has_listeners()
    service.refresh_finished.emit("x", "ok", "ok", [])
    qtbot.wait(10)
    assert updated.call_count == 2
