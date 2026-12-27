# -*- coding: utf-8 -*-
"""回归测试：启动延迟链必须初始化 MCP 自动发现 + 连接

根因（2026-08-28 bug）：aa8f7a6b 重构把插件管理从 ChatBackend 迁到
PluginHostService 时，_discover_mcp_servers / _init_mcp_connections 的
定义迁入了 PluginHostService，但原 ChatBackend 延迟初始化尾部的调用点
没有随迁 → 全工程零调用。表现为：启动时已启用的 MCP 服务器不会自动
连接，必须手动关闭+开启（走 UI connect_single 路径）才启动。

修复：_do_deferred（延迟 2s 非关键初始化链）尾部补 MCP 自动发现 + 连接，
与 gateway sync_platforms() 补启、LSP start_all_background 同构。

[T31] 架构变更：延迟链由「单回调 _do_deferred」改为
``DeferredTaskQueue``（10 项 idle 任务 + 3 条保序约束）。本测试同步适配：
驱动队列泵直至完成，而非手动触发单个回调。
"""

from types import SimpleNamespace
from unittest.mock import ANY, MagicMock

import pytest
from PyQt5.QtCore import QObject

from plugins.extension_host.host import PluginHostService


def _make_host() -> PluginHostService:
    svc = PluginHostService.__new__(PluginHostService)
    svc._agent_manager = None
    # [T31] __new__ 绕过 __init__，补延迟队列/LSP 幂等标志
    import threading

    svc._deferred_queue = None
    svc._pm_for_deferred = None
    svc._deferred_once_lock = threading.Lock()
    svc._lsp_initialized_once = False
    return svc


def _drain_queue(queue, limit: int = 200) -> None:
    """手动推进 DeferredTaskQueue 泵直至完成（配合 QTimer.singleShot patch）。

    队列 delay_ms=2000：直接把队列起始时刻前移 10000s，使所有 delay 立即到期
    （不真等 2s，也避免 patch time.monotonic 导致的 start 时刻同步偏移问题）。
    """
    queue._start_monotonic -= 10000.0
    for _ in range(limit):
        if queue._stopped or queue._finished or not queue._pump_scheduled:
            return
        queue._pump_scheduled = False
        queue._pump()


@pytest.fixture()
def deferred_spied(monkeypatch):
    """屏蔽 _do_deferred 中除 MCP 外的全部副作用；捕获 2s 延迟回调供手动触发"""
    fired = []

    def _fake_single_shot(msec, callback):
        fired.append((msec, callback))

    monkeypatch.setattr("PyQt5.QtCore.QTimer.singleShot", _fake_single_shot)

    svc = _make_host()
    monkeypatch.setattr(svc, "_reload_themes_from_plugins", lambda: None)
    monkeypatch.setattr(svc, "_start_plugin_watcher", lambda: None)

    # _do_deferred 内部函数级 import 的模块依赖 → patch 源模块
    import plugins.extension_host.builtin_reloaders as br
    import drifox_zero.kernel as kernel
    import plugins.tool_runtime.loaders.plugin_tool_loader as ptl
    import plugins.conversation_engine.loaders.provider_loader as pl
    import plugins.extension_host.loaders.runtime_component_loader as rcl
    import plugins.conversation_engine.registries.provider_registry as pr
    import im_services.gateway as gs
    import plugins.tool_runtime.lsp.lsp_manager as lm

    monkeypatch.setattr(br, "bind_runtime", lambda *a, **k: None)
    monkeypatch.setattr(br, "register_builtin_reloaders", lambda *a, **k: None)
    monkeypatch.setattr(kernel, "get_reloader_registry", lambda: MagicMock())
    monkeypatch.setattr(ptl, "ensure_plugin_tool_watcher", lambda: None)
    monkeypatch.setattr(pl, "ensure_provider_watcher", lambda: None)
    monkeypatch.setattr(pr.ProviderRegistry, "ensure_loaded", lambda self: None)
    monkeypatch.setattr(rcl, "warmup_runtime_components", lambda: None)
    monkeypatch.setattr(gs.GatewayService, "sync_platforms", lambda self: None)

    lsp_mgr = MagicMock()
    monkeypatch.setattr(lm, "get_lsp_manager", lambda: lsp_mgr)

    return svc, fired


class TestDeferredChainInitializesMcp:
    def test_do_deferred_calls_discover_and_connect(self, monkeypatch, deferred_spied):
        """延迟初始化链必须触发 MCP 自动发现 + 连接（调用点随 aa8f7a6b 迁移丢失）"""
        svc, fired = deferred_spied
        calls = []
        monkeypatch.setattr(svc, "_discover_mcp_servers", lambda: calls.append("discover"))
        monkeypatch.setattr(svc, "_init_mcp_connections", lambda: calls.append("connect"))

        svc._defer_non_critical_plugin_init(MagicMock())

        queue = svc._deferred_queue
        assert queue is not None, "非关键初始化应注册延迟队列（T31）"
        assert "mcp_discover" in queue._tasks and "mcp_connect" in queue._tasks
        # _constraints 为 {after: {before...}}，故断言元组顺序必须是 (after, before)
        assert ("mcp_connect", "mcp_discover") in [
            (after, before) for after, befores in queue._constraints.items() for before in befores
        ], "mcp_discover → mcp_connect 保序约束必须存在"

        _drain_queue(queue)

        assert calls == ["discover", "connect"], (
            "启动延迟链缺失 MCP 自动发现/连接调用 —— aa8f7a6b 迁移丢调用点回归"
        )

    def test_discover_and_connect_methods_exist(self):
        """两个 MCP 初始化方法必须是 PluginHostService 成员（迁移完整性）"""
        assert hasattr(PluginHostService, "_discover_mcp_servers")
        assert hasattr(PluginHostService, "_init_mcp_connections")


class TestLspOnDemandStart:
    """LSP 按需启动（T5-1）：首次启动延迟链只注册不预热

    LspManager._ensure_started 已覆盖全部消费场景（sync_* 系列调用前
    自动拉起），启动窗口批量 start_all_background 仅造成 6+ 个 LSP
    子进程集中 spawn。本测试防止预热被无意加回。
    """

    def test_do_deferred_registers_but_never_preheats_lsp(self, deferred_spied):
        svc, fired = deferred_spied
        svc._defer_non_critical_plugin_init(MagicMock())
        # [#36] LSP 配置守卫前置后，_deferred_init_lsp 在空配置时早退（不再调
        # initialize）。MagicMock.get_lsp_configs() 的隐式空迭代会让该守卫误判，
        # 必须显式给非空配置，测试意图（注册发生）才成立。
        svc._pm_for_deferred.get_lsp_configs.return_value = [
            {"plugin": "demo", "source": "", "config": {"demo": {"command": "x"}}}
        ]
        svc._pm_for_deferred.get_plugin.return_value = None

        queue = svc._deferred_queue
        assert queue is not None, "非关键初始化应注册延迟队列（T31）"
        assert "lsp_init" in queue._tasks, "LSP 初始化任务应入队"

        _drain_queue(queue)

        # fixture patch 的 get_lsp_manager 返回同一 MagicMock，直接取回校验：
        # 注册仍发生，预热不发生
        import plugins.tool_runtime.lsp.lsp_manager as lm

        lsp_mgr = lm.get_lsp_manager()
        assert lsp_mgr.initialize.called, "启动延迟链应注册 LSP 服务器"
        lsp_mgr.start_all_background.assert_not_called()


class TestInitMcpConnectionsSemantics:
    """_init_mcp_connections 真实守卫语义（调用链 spy 之外的内在正确性）"""

    def test_connects_enabled_servers(self, monkeypatch):
        import plugins.tool_runtime.toolkit.mcp_tools as mt
        import plugins.extension_host.managers.plugin_manager as pmm
        import plugins.foundation.utils.config as cfgmod

        svc = _make_host()

        mcp_mgr = MagicMock()
        mcp_mgr.is_connected = False
        monkeypatch.setattr(mt.MCPClientManager, "get_instance", lambda: mcp_mgr)

        pm = MagicMock()
        pm.get_mcp_servers.return_value = [{"name": "srv", "enabled": True}]
        monkeypatch.setattr(pmm.PluginManager, "get_instance", lambda: pm)

        cfg = MagicMock()
        cfg.mcp_enabled = SimpleNamespace(value=True)
        monkeypatch.setattr(cfgmod.Settings, "get_instance", lambda: cfg)

        svc._init_mcp_connections()
        mcp_mgr.connect_all_background.assert_called_once()

    @pytest.mark.parametrize("existing", [False, True])
    def test_disabled_servers_only_sync_existing_client(self, monkeypatch, existing):
        from plugins.tool_runtime.runtime import mcp_sdk_bootstrap
        from plugins.extension_host.managers.plugin_manager import PluginManager
        from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager
        from plugins.foundation.utils.config import Settings

        svc = _make_host()
        monkeypatch.setattr(svc, "_discover_mcp_servers", lambda: None)
        cfg = SimpleNamespace(mcp_enabled=SimpleNamespace(value=True))
        monkeypatch.setattr(Settings, "get_instance", lambda: cfg)
        servers = [{"name": "disabled", "enabled": False}, {"name": ""}]
        pm = SimpleNamespace(get_mcp_servers=lambda: servers)
        monkeypatch.setattr(PluginManager, "get_instance", lambda: pm)
        warmup = MagicMock()
        monkeypatch.setattr(mcp_sdk_bootstrap, "start_warmup", warmup)
        client = MagicMock(is_connected=False)
        get_client = MagicMock(return_value=client)
        monkeypatch.setattr(MCPClientManager, "_instance", client if existing else None)
        monkeypatch.setattr(MCPClientManager, "get_instance", get_client)

        svc._deferred_discover_mcp()
        svc._init_mcp_connections()
        warmup.assert_not_called()
        if existing:
            client.connect_all_background.assert_called_once_with(servers, on_done=ANY)
        else:
            get_client.assert_not_called()

        servers.append({"name": "default-enabled"})
        svc._deferred_discover_mcp()
        warmup.assert_called_once_with()

    def test_skip_when_global_off(self, monkeypatch):
        import plugins.tool_runtime.toolkit.mcp_tools as mt
        import plugins.foundation.utils.config as cfgmod

        svc = _make_host()

        mcp_mgr = MagicMock()
        mcp_mgr.is_connected = False
        monkeypatch.setattr(mt.MCPClientManager, "get_instance", lambda: mcp_mgr)

        cfg = MagicMock()
        cfg.mcp_enabled = SimpleNamespace(value=False)
        monkeypatch.setattr(cfgmod.Settings, "get_instance", lambda: cfg)

        svc._init_mcp_connections()
        mcp_mgr.connect_all_background.assert_not_called()

    def test_skip_when_already_connected(self, monkeypatch):
        import plugins.tool_runtime.toolkit.mcp_tools as mt

        svc = _make_host()

        mcp_mgr = MagicMock()
        mcp_mgr.is_connected = True
        monkeypatch.setattr(mt.MCPClientManager, "get_instance", lambda: mcp_mgr)

        svc._init_mcp_connections()
        mcp_mgr.connect_all_background.assert_not_called()
