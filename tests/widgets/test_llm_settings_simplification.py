"""系统设置与能力页的离屏回归，模型目录与 MCP 服务均使用本地桩。"""

from tests.mcp_settings_harness import bind_connections
import queue
import weakref
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QObject, QTimer
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend import dependencies
from plugins.qt_frontend.qt.info_bar import InfoBar
from plugins.qt_frontend.widgets import common_dialogs
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard, _McpListBridge


@pytest.fixture
def catalog(monkeypatch, qapp):
    cache = SimpleNamespace(model_capabilities={"old": {}}, fetched_at=1, from_cache=True)
    service = SimpleNamespace(
        get_dynamic_models=Mock(return_value=cache),
        refresh_dynamic_models_async=Mock(return_value=False),
        warning=Mock(),
        success=Mock(),
    )
    from plugins.model_backend.core.modelmeta import models_dev_sync

    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", service.get_dynamic_models)
    monkeypatch.setattr(models_dev_sync, "refresh_dynamic_models_async", service.refresh_dynamic_models_async)
    monkeypatch.setattr(InfoBar, "warning", service.warning)
    monkeypatch.setattr(InfoBar, "success", service.success)
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.__dict__.update(providerWebSection=Mock(), llmProviderCard=Mock(), window=lambda: None)
    card._on_catalog_worker_done = card._on_model_catalog_refreshed
    return card, service


def test_catalog_start_failure_restores_refresh_and_reports_stale_cache(catalog):
    card, service = catalog
    service.refresh_dynamic_models_async.side_effect = RuntimeError("unavailable")
    card.refresh_model_catalog()
    calls = card.providerWebSection.call_js.call_args_list
    assert [call.args[1]["busy"] for call in calls] == [True, False]
    assert not card._catalog_busy
    service.warning.assert_called_once()
    service.success.assert_not_called()


def test_catalog_subscribes_to_existing_refresh_and_finishes_once(catalog):
    card, service = catalog
    card.refresh_model_catalog()
    card.refresh_model_catalog()
    service.refresh_dynamic_models_async.assert_called_once()
    assert service.refresh_dynamic_models_async.call_args.kwargs["join_if_busy"] is True
    assert card._catalog_busy
    done = service.refresh_dynamic_models_async.call_args.kwargs["on_done"]
    cache = service.get_dynamic_models.return_value
    cache.from_cache = False
    done(cache)
    done(cache)
    assert not card.providerWebSection.call_js.call_args.args[1]["busy"]
    card.llmProviderCard._refresh_items.assert_called_once()
    service.success.assert_called_once()


@pytest.mark.parametrize("response", ["_on_confirm", "_on_cancel", "reject"])
def test_clear_backup_only_on_explicit_dialog_confirmation(monkeypatch, qtbot, tmp_path, response):
    """真实遮罩确认键发出 confirmed 信号，不能把 exec_ 的返回值当作确认。"""
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(640, 480)
    parent.show()
    clear = Mock()
    monkeypatch.setattr(
        dependencies, "security_settings", SimpleNamespace(snapshot_dir=lambda: tmp_path, clear_snapshots=clear)
    )

    class Dialog(common_dialogs.ConfirmDialog):
        def exec_(self):
            QTimer.singleShot(0, getattr(self, response))
            return super().exec_()

    monkeypatch.setattr(common_dialogs, "ConfirmDialog", Dialog)
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.window = lambda: parent
    card._clear_snapshots()
    assert clear.call_count == int(response == "_on_confirm")


def _mcp_card(get_servers: Callable[[], list] = list, status=()):
    """保留真实 QObject 生命周期，跳过定时刷新与外部连接。"""
    bridge = _McpListBridge.__new__(_McpListBridge)
    QObject.__init__(bridge)
    bridge.cfg = SimpleNamespace(mcp_enabled=SimpleNamespace(value=True))
    bridge._get_servers = get_servers
    bridge.clients = bind_connections(bridge, Mock(get_status=lambda: status))
    return bridge


def test_token_queue_contention_does_not_permanently_block_another_card(monkeypatch):
    pending = queue.Queue(maxsize=1)
    pending.put_nowait(None)
    monkeypatch.setattr(_McpListBridge, "_token_worker_thread", SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(_McpListBridge, "_token_calc_queue", pending)
    card = _mcp_card()
    card._update_mcp_token_count()
    assert not card._token_calc_running
    pending.get_nowait()
    card._update_mcp_token_count()
    assert pending.get_nowait()() is card


def test_waiting_worker_releases_previous_card(monkeypatch):
    refs = []

    def next_card():
        card = _mcp_card()
        refs.append(weakref.ref(card))
        return card

    def get():
        if not refs:
            return next_card
        assert refs[0]() is None
        raise StopIteration

    monkeypatch.setattr(_McpListBridge, "_token_calc_queue", SimpleNamespace(get=get))
    with pytest.raises(StopIteration):
        _McpListBridge._token_worker_loop()


def test_reconnect_uses_one_server_snapshot_for_all_gate_checks(monkeypatch):
    servers = [{"name": f"local-{j}", "command": "echo", "args": [str(j)]} for j in range(25)]
    pending = {"local-3", "local-4"}
    from plugins.tool_backend.execution import mcp_lsp_safety

    monkeypatch.setattr(mcp_lsp_safety, "derive_gate_key", lambda kind, name, config: config["name"])
    monkeypatch.setattr(mcp_lsp_safety, "is_pending_confirm_by_key", pending.__contains__)
    monkeypatch.setattr(mcp_lsp_safety, "is_session_denied", lambda key: key == "local-7")
    get_servers = Mock(return_value=servers)
    card = _mcp_card(get_servers, [{"name": "local-5", "connected": True}])
    card.refresh_connections()
    assert [call.args[0] for call in card.clients.connect_server_background.call_args_list] == [
        item["name"] for item in servers if item["name"] not in pending | {"local-5", "local-7"}
    ]
    get_servers.assert_called_once()


def test_server_list_omits_raw_credentials_from_the_rendered_snapshot(monkeypatch):
    servers = [
        {"name": name, "_source": f"/plugins/{name}/.mcp.json", "credential": {"label": "Key"}}
        for name in ("alpha", "beta")
    ]
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    get_servers = Mock(return_value=servers)
    card.mcpListCard = _mcp_card(get_servers)
    card.cfg = card.mcpListCard.cfg
    card._mcp_icon_uri = lambda data: ""
    mcp = Mock()
    monkeypatch.setattr(dependencies, "mcp_settings", mcp)
    mcp.get_credential.side_effect = lambda plugin, name: f"{plugin}/{name}"
    group = card._mcp_schema()["sections"][0]["rows"][0]["groups"][0]
    assert [row["cred"]["label"] for row in group["items"]] == ["Key", "Key"]
    assert all("value" not in row["cred"] for row in group["items"])
    mcp.get_credential.assert_not_called()
    get_servers.assert_called_once()


def test_prefetch_waits_again_after_quick_reopen(qtbot, monkeypatch):
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_IDLE_PREFETCH_MS", 60_000)
    monkeypatch.setattr(card, "_PREFETCH_STEP_MS", 1)
    card.show()
    card._nav_order = ["common", "personal", "render"]
    card._page_ready = {"personal"}
    card._ensure_page_ready = Mock()
    card._prefetch_pages()
    card._ensure_page_ready.assert_called_once_with("render")
    card.hide()
    card.show()
    assert card._idle_prefetch_timer.isActive()
    qtbot.wait(40)
    assert "common" not in [call.args[0] for call in card._ensure_page_ready.call_args_list]


def test_security_fields_round_trip_without_duplicate_writes(monkeypatch):
    cfg = Mock()
    values = {}
    cfg.get = values.get
    cfg.set = values.__setitem__
    from plugins.tool_backend.toolkit import security_settings

    monkeypatch.setattr(security_settings, "_config", lambda: cfg)
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.securityWebSection = Mock()
    writers = card._security_writers()
    assert writers.keys() == card._security_values().keys()
    writers["path_whitelist"]('["sample", 2]')
    writers["path_whitelist"]("null")
    writers["delete_exempt"]('["different"]')
    writers["job_memory_mb"]("64.5")
    writers["job_memory_mb"]("1e309")
    for _ in range(2):
        writers["network_enabled"]("true")
        writers["windows_file_access"]("read-only")
        writers["sandbox_enabled"]("true")
    state = card._security_values()
    assert state["path_whitelist"] == ["sample", "2"]
    assert state["job_memory_mb"] == 64 and state["network_enabled"]
    assert state["windows_file_access"] == "read-only" and state["sandbox_enabled"]
    assert card._security_list_count() == 2
    assert cfg.save.call_count == 6
    card.securityWebSection.set_badge.assert_called_with("sandbox_state", "已开启", "ok")
