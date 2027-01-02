"""配置订阅归刷新服务和设置页，独立于已打开的聊天窗口数量。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget

from plugins.foundation.infra.dispatch import Channel
from plugins.model_backend import dependencies as backend
from plugins.model_backend.core.modelmeta import model_refresh_service as refresh
from plugins.model_backend.core.modelmeta import editor_settings
from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as settings


@pytest.fixture
def shared(qapp, monkeypatch):
    item = SimpleNamespace(value={"a": {refresh.KEY_AUTO_REFRESH: True}}, valueChanged=Channel())
    config = SimpleNamespace(llm_saved_providers=item)
    service = refresh.ModelRefreshService()
    monkeypatch.setattr(backend, "base_settings", lambda: config)
    monkeypatch.setattr(refresh.ModelRefreshService, "get_instance", lambda: service)
    monkeypatch.setattr(settings, "base_settings", lambda: config)
    monkeypatch.setattr(service, "sync_from_config", Mock(wraps=service.sync_from_config))
    try:
        yield item, service
    finally:
        service.stop()


def test_windows_share_one_refresh_schedule_and_release_it_when_disabled(shared):
    item, service = shared
    for _ in range(12):
        editor_settings.start_provider_refresh()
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
    refresh_listeners = set(service.refresh_finished._listeners)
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
    assert set(service.refresh_finished._listeners) == refresh_listeners
    service.refresh_finished.emit("x", "ok", "ok", [])
    qtbot.wait(10)
    assert updated.call_count == 2


def test_provider_refresh_unsubscribes_after_deferred_widget_destruction(shared, qapp):
    """Python wrappers may become unreachable before Qt handles DeferredDelete."""
    import gc

    from PyQt5.QtCore import QCoreApplication, QEvent

    item, service = shared
    refresh_listeners = set(service.refresh_finished._listeners)
    for _ in range(12):
        card = QWidget()
        bridge = settings._ProviderListBridge(card)
        assert len(service.refresh_finished._listeners) == len(refresh_listeners) + 1
        card.deleteLater()
        del bridge, card
        gc.collect()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not item.valueChanged.has_listeners()
        assert set(service.refresh_finished._listeners) == refresh_listeners
