# -*- coding: utf-8 -*-
"""system-im 插件测试：manifest 声明 / 设置卡状态映射 / ui 注册与卸载。

网关业务逻辑（manager/session/media/interaction）由 ``tests/gateway`` 覆盖；
本文件只验证插件外壳：清单契约、设置卡对 ``get_status()`` 的呈现、
``register_ui`` 把服务挂进 WindowServiceRegistry 并注册设置卡。
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN = _ROOT / "plugins" / "system-im"


def _manifest() -> dict:
    return json.loads((_PLUGIN / ".drifox-plugin" / "plugin.json").read_text(encoding="utf-8"))


_UI_MODULE = None


def _load_ui_module():
    """以包形式加载 ui/__init__.py（其内部有相对 import）；进程内只加载一次。

    重复 exec 会新建包对象，而相对 import 的子模块仍命中 sys.modules 缓存，
    新包对象上拿不到 ``settings_card`` 属性。
    """
    global _UI_MODULE
    if _UI_MODULE is not None:
        return _UI_MODULE
    name = "ui_plugin_system_im_under_test"
    spec = importlib.util.spec_from_file_location(
        name, str(_PLUGIN / "ui" / "__init__.py"), submodule_search_locations=[str(_PLUGIN / "ui")]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[name] = module
    spec.loader.exec_module(module)
    _UI_MODULE = module
    return module


def _load_card_module():
    return _load_ui_module().settings_card


class _FakeService:
    def __init__(self, status=None):
        self._status = status or {"running": False, "platforms": {}, "session_count": 0}
        self.calls: list = []

    def get_status(self):
        return self._status

    def start(self):
        self.calls.append(("start",))

    def stop(self):
        self.calls.append(("stop",))

    def set_platform_enabled(self, platform_id, enabled):
        self.calls.append(("set_platform_enabled", platform_id, enabled))

    def restart_platform(self, platform_id):
        self.calls.append(("restart_platform", platform_id))


def test_manifest_declares_system_plugin():
    """type=system + ui 组件 + 插件模块命名空间 + 迁移所需能力。"""
    data = _manifest()
    assert data["name"] == "system-im"
    assert data["type"] == "system"
    assert data["components"]["ui"] is True
    assert data["components"]["services"] is True
    assert "module_prefixes" not in data
    caps = set(data["capabilities"])
    assert {"session.background", "model.enumerate", "provider.list", "agent.read", "project.read"} <= caps
    assert caps.isdisjoint({"engine.session", "engine.session.resume", "session.persist", "model.config", "host.raw"})


def test_service_package_uses_local_core():
    """core 包按固定名注册，子模块可被正常 import（engine/service 依赖它）。"""
    import im_services.core.manager as manager_mod

    assert hasattr(manager_mod, "create_platform_manager")


def test_platform_row_state_mapping():
    """状态映射：在线/连接中/已关闭/未就绪/错误。"""
    card_mod = _load_card_module()
    cases = [
        ({"enabled": True, "connected": True, "available": True, "error": None}, "在线"),
        ({"enabled": True, "connected": False, "available": True, "error": None}, "连接中"),
        ({"enabled": False, "connected": False, "available": True, "error": None}, "已关闭"),
        ({"enabled": True, "connected": False, "available": False, "error": None}, "未就绪"),
        ({"enabled": True, "connected": False, "available": True, "error": "凭据无效"}, "错误：凭据无效"),
    ]
    for info, expected in cases:
        row = card_mod._PlatformRow("wecom", "企业微信")
        row.update_state(info)
        assert row.state_label.text() == expected
    info = {"enabled": True, "connected": False, "available": True, "connecting": True, "connecting_seconds": 19}
    row.update_state(info)
    assert row.state_label.text() == "连接中（已等待 19 秒）"
    assert not row.reconnect_btn.isEnabled()
    row.update_state({**info, "connecting": False})
    assert row.state_label.text() == "未连接"
    assert row.reconnect_btn.isEnabled()
    row.update_state({**info, "running": False})
    assert row.state_label.text() == "服务已停止"
    assert not row.reconnect_btn.isEnabled(), info
    row.update_state({**info, "config_valid": False, "config_error": "请扫码登录"})
    assert row.state_label.text() == "待配置：请扫码登录" and not row.reconnect_btn.isEnabled()
    online = {**info, "connected": True, "connecting": False, "last_received": None}
    row.update_state(online)
    assert "尚未收信" in row.state_label.text()
    row.update_state({**online, "last_received": 1700000000})
    assert "最近收信" in row.state_label.text()


def test_platform_row_forwards_toggle_and_reconnect(monkeypatch):
    """开关与重连按钮把动作转给插件服务，卡片不直接碰 manager。"""
    card_mod = _load_card_module()
    fake = _FakeService()
    monkeypatch.setattr(card_mod, "_resolve_service", lambda: fake)
    row = card_mod._PlatformRow("feishu", "飞书")
    row._on_toggled(True)
    row._on_reconnect()
    assert fake.calls == [("set_platform_enabled", "feishu", True), ("restart_platform", "feishu")]


def test_session_provider_controls_platform_services_independently_of_settings(qapp, monkeypatch):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.sdk import GatewayPlatformDef
    from im_services.core.platforms import platforms
    from im_services.gateway import GatewayService

    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "get_instance", lambda: reg)
    ensure_registered("ui")
    ui = _load_ui_module()
    caps = reg.build_pool(plugin="system-im", host=None, surface="ui", declared=_manifest()["capabilities"])
    from im_services import register_services
    from drifox_zero.capabilities.bootstrap import reload_system
    monkeypatch.setattr(GatewayService, "_instance", None)
    svc = GatewayService()
    calls = []
    monkeypatch.setattr(GatewayService, "get_instance", lambda: svc)
    monkeypatch.setattr(svc, "start", lambda: calls.append("start"))
    monkeypatch.setattr(svc, "shutdown", lambda: calls.append("shutdown"))
    reg.register("plugin.config.read", lambda _: lambda k, default: default, surface="ui", owner="core:ui")

    def slots(action, *, slot, entry_id, **kwargs):
        assert (action, slot, entry_id) == ("register", "settings:plugins", "im_gateway")

    cid = "service.system-im:register_platform"
    consumer = reg.build_pool(plugin="test-adapter", surface="ui", host=None, declared={cid})
    def attach(ready):
        definition = GatewayPlatformDef("sample", "演示", lambda: None)
        return ready[cid]("test-adapter", definition)

    handle = consumer.inject(cid, attach)
    try:
        assert handle.snapshot()["status"] == "waiting"
        ui.register_ui({"ui.slots": slots})
        assert calls == []
        register_services(caps)
        assert calls == ["start"]
        assert platforms.get("sample").source == "plugin:test-adapter"
        assert handle.snapshot()["status"] == "active"
        old = consumer[cid]
        assert caps["service.system-im:control"]("status")["ok"]
        from plugins.integrations.capabilities.platform import im_action

        assert im_action("control")("status")["ok"]
        from drifox_zero.sdk import get_platform_manager
        from unittest.mock import MagicMock

        assert get_platform_manager() is None
        manager = MagicMock()
        svc._manager = manager
        controls = get_platform_manager()
        assert not hasattr(controls, "get_adapter")
        controls.rebuild_plugin_platforms("sample", restart_if_running=True)
        manager.rebuild_plugin_platforms.assert_called_once_with("sample", restart_if_running=True)
        ui.register_ui({"ui.slots": slots})
        assert calls == ["start"]
        assert reload_system("session_service", enabled=False)
        assert calls == ["start", "shutdown"]
        manager.remove_adapters.assert_called_once_with(["sample"], wait=False)
        assert get_platform_manager() is None
        assert platforms.get("sample") is None
        assert handle.snapshot()["status"] == "waiting"
        with pytest.raises(PermissionError):
            old("test-adapter", None)
        assert reload_system("session_service")
        assert platforms.get("sample")
        manager.activate_platform.assert_called_once_with("sample")
        handle()
        assert platforms.get("sample") is None
    finally:
        handle()
        reg.release_plugin("system-im")


def test_settings_card_refresh_reflects_service_status(monkeypatch, qtbot):
    """卡片刷新：总开关随 running 同步，平台行数量与注册表一致。"""
    card_mod = _load_card_module()
    from plugins.integrations.contracts.gateway_platform import GatewayPlatformDef
    from plugins.integrations.registries.gateway_platform_registry import GatewayPlatformRegistry

    reg = GatewayPlatformRegistry.get_instance()
    for pid, name in (("wecom", "企业微信"), ("feishu", "飞书")):
        reg.register(
            GatewayPlatformDef(platform_id=pid, display_name=name, adapter_factory=lambda cfg: None, source="test:im")
        )
    monkeypatch.setattr(
        card_mod, "caps_for", lambda cid, **kw: lambda: [(d.platform_id, d.display_name) for d in reg.list_platforms()]
    )
    fake = _FakeService(
        {
            "running": True,
            "session_count": 2,
            "environment": "安装版",
            "data_dir": "/tmp/mock/gateway",
            "platforms": {
                "wecom": {"enabled": True, "connected": True, "available": True, "error": None},
                "feishu": {"enabled": True, "connected": False, "available": True, "error": None},
            },
        }
    )
    monkeypatch.setattr(card_mod, "_resolve_service", lambda: fake)
    monkeypatch.setattr(card_mod, "_persist_service_enabled", lambda enabled: None)
    try:
        from PyQt5.QtWidgets import QApplication

        assert QApplication.instance() is not None
        card = card_mod.ImGatewaySettingsCard()
        qtbot.addWidget(card)
        assert not card._timer.isActive()
        card.show()
        assert card._timer.isActive()
        # 设置页已改为原生 QWidget，实际布局应随平台数量收缩，不能提供可见的关闭按钮。
        from PyQt5.QtWidgets import QAbstractButton

        assert not any(
            not btn.isHidden() and (btn.text() == "关闭" or btn.toolTip() == "关闭")
            for btn in card.findChildren(QAbstractButton)
        )
        card._rebuild_platform_rows()
        card._refresh()
        assert card._service_switch.isChecked() is True
        assert card._service_state.text() == "运行中"
        assert "安装版" in card._data_label.text() and "/tmp/mock/gateway" in card._data_label.text()
        assert set(card._rows) >= {"wecom", "feishu"}
        assert card._rows["wecom"].state_label.text() == "在线"
        assert card._rows["feishu"].state_label.text() == "连接中"
        current = card._rows["wecom"]
        before = card.sizeHint().height()
        reg.unregister_source("test:im")
        reg.register(
            GatewayPlatformDef(
                platform_id="wecom", display_name="企微", adapter_factory=lambda cfg: None, source="test:im"
            )
        )
        card._refresh()
        assert "feishu" not in card._rows
        assert card._rows["wecom"] is current and current.name_label.text() == "企微"
        qtbot.waitUntil(lambda: card.sizeHint().height() < before, timeout=1000)
        card.close()
        assert not card._timer.isActive()
    finally:
        reg.unregister_source("test:im")

def test_empty_gateway_distinguishes_enabled_from_connected(monkeypatch, qtbot):
    card_mod = _load_card_module()
    status = {"running": True, "session_count": 0, "platforms": {}}
    monkeypatch.setattr(card_mod, "_resolve_service", lambda: _FakeService(status))
    monkeypatch.setattr(card_mod, "caps_for", lambda *args, **kwargs: lambda: [])
    card = card_mod.ImGatewaySettingsCard()
    qtbot.addWidget(card)
    card.show()
    assert card._service_switch.isChecked()
    assert card._service_state.text() == "已开启，等待接入平台"
    assert card._empty_label.isVisible() and "安装并启用" in card._empty_label.text()
    status["running"] = False
    card._refresh()
    assert card._service_state.text() == "已停止"
    assert not card._service_switch.isChecked()
