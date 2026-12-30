# -*- coding: utf-8 -*-
"""MCP 临时开启（ephemeral）回归测试

背景：mcp_manage 工具要能让模型按需临时开一台已关闭的 MCP，用完显式关闭，
并且**不**把它注入常驻工具列表（省 token）。这条链上有四处容易踩掉临时连接：

1. `_connect_all` 的 stale 清理按 config.enabled 判孤儿 —— 临时开启的
   config.enabled 恒为 false，全量连接/多窗口刷新时会被当孤儿杀掉。
2. `disconnect_missing(valid_names)` 同理，热重载时杀掉临时连接。
3. `get_tool_schemas_by_server()` 必须继续跳过它，否则临时开启就变成常驻注入，
   token 白省。
4. 手动断开 / 全局断开后 `_ephemeral` 必须清干净，否则残留幽灵名字会让
   list 渲染成「临时开启」并让孤儿清理一直跳过它。

本测试锁定上述行为。
"""

import asyncio
import threading

import pytest

from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager, MCPServerConnection, MCPState


@pytest.fixture
def mgr():
    """不启动真实事件循环线程的 manager（与 test_mcp_connection_state 同构）"""
    m = MCPClientManager.__new__(MCPClientManager)
    m._shutdown = threading.Event()
    m._stop_requested = asyncio.Event()
    m._lifespans = {}
    m._connections = {}
    m._connected = False
    m._busy_names = set()
    m._busy_lock = threading.Lock()
    m._connect_all_running = False
    m._connect_all_names = set()
    m._lock = threading.Lock()
    m._loop = None
    m._thread = None
    m._ephemeral = set()
    m._discovery_index = {}
    m._probes = {}  # 探活结果缓存（get_status 合并）
    # get_status 会合并配置侧全集；固定为空以隔离本机真实 .mcp.json
    m._configured_servers = lambda: []

    # fixture 不启动后台事件循环：_run_async 直接在同线程跑协程
    def _run_async(coro, timeout=60):
        return asyncio.run(coro)

    m._run_async = _run_async
    return m


def _conn(name, *, enabled, state=MCPState.CONNECTED, tools=()):
    conn = MCPServerConnection(name, {"name": name, "enabled": enabled, "type": "stdio"})
    conn.set_state(state)
    if state == MCPState.CONNECTED:
        conn.session = object()  # 占位：仅用于 connected / session 判定
    conn.tools = list(tools)
    return conn


class _FakeTool:
    def __init__(self, name, description="", inputSchema=None):
        self.name = name
        self.description = description
        self.inputSchema = inputSchema or {"type": "object", "properties": {}}


@pytest.fixture
def patch_pm(monkeypatch):
    """把 PluginManager.get_instance 换成返回按需服务的替身（关闭场景显式传 onDemand=False）"""

    def _apply(servers):
        import plugins.extension_host.managers.plugin_manager as pm_mod

        class _PM:
            def get_instance(self):
                return self

            def is_initialized(self):
                return True

            def get_mcp_servers(self):
                return [{"onDemand": True, **s} for s in servers]

        monkeypatch.setattr(pm_mod.PluginManager, "get_instance", lambda: _PM())

    return _apply


# ═══════════════════════════════════════════════════════════
# 1. 临时开启不进常驻注入列表（省 token 的结构性保证）
# ═══════════════════════════════════════════════════════════


class TestEphemeralNotInjected:
    def test_ephemeral_server_excluded_from_common_schemas(self, mgr):
        """临时开启的 config 仍是关闭态 → get_tool_schemas_by_server 必须跳过它"""
        mgr._connections = {
            "resident": _conn("resident", enabled=True, tools=[_FakeTool("a")]),
            "temp": _conn("temp", enabled=False, tools=[_FakeTool("b")]),
        }
        mgr._ephemeral = {"temp"}

        by_server = mgr.get_tool_schemas_by_server()

        assert "resident" in by_server
        assert "temp" not in by_server, "临时开启的服务器不得进入常驻工具列表（token 泄露）"
        names = [s["function"]["name"] for s in mgr.get_tool_schemas()]
        assert names == ["mcp__resident__a"]

    def test_ephemeral_included_when_requested(self, mgr):
        """include_ephemeral=True：tool_search 搜索面必须能找回临时开启的工具

        临时开启的定义不进常驻列表（省 token），上下文压缩后搜索是找回
        schema 的唯一入口——搜不到等于白开。
        """
        mgr._connections = {
            "resident": _conn("resident", enabled=True, tools=[_FakeTool("a")]),
            "temp": _conn("temp", enabled=False, tools=[_FakeTool("b")]),
        }
        mgr._ephemeral = {"temp"}

        by_server = mgr.get_tool_schemas_by_server(include_ephemeral=True)
        assert set(by_server) == {"resident", "temp"}

        names = [s["function"]["name"] for s in mgr.get_tool_schemas(include_ephemeral=True)]
        assert names == ["mcp__resident__a", "mcp__temp__b"]

    def test_ephemeral_flag_alone_does_not_admit_server(self, mgr):
        """不在 _ephemeral 里的关闭态服务器：include_ephemeral=True 也不放行"""
        mgr._connections = {
            "off": _conn("off", enabled=False, tools=[_FakeTool("x")]),
        }
        mgr._ephemeral = set()

        assert mgr.get_tool_schemas_by_server(include_ephemeral=True) == {}


class TestEnableEphemeral:
    def test_enable_returns_tool_schemas(self, mgr, patch_pm):
        """成功临时开启 → 返回该服务器的工具定义（供 tool_execute 中转）"""
        cfg = {"name": "temp", "enabled": False, "command": "x", "args": []}
        patch_pm([cfg])

        async def _fake_connect(name, config):
            mgr._connections[name] = _conn(name, enabled=False, tools=[_FakeTool("q")])
            return True, ""

        mgr._connect_single = _fake_connect
        ok, payload = mgr.enable_ephemeral("temp")

        assert ok is True
        assert [s["function"]["name"] for s in payload] == ["mcp__temp__q"]
        assert mgr.ephemeral_names() == {"temp"}

    def test_enable_rejects_resident_server(self, mgr, patch_pm):
        """已常驻开启的服务器无需临时开启（工具已在列表里）"""
        patch_pm([{"name": "res", "enabled": True}])
        mgr._connections = {"res": _conn("res", enabled=True, tools=[_FakeTool("t")])}

        ok, err = mgr.enable_ephemeral("res")

        assert ok is False
        assert "常驻" in str(err)
        assert mgr.ephemeral_names() == set()

    def test_repeated_enable_reuses_live_connection(self, mgr, patch_pm):
        """已临时开启且连接正常的服务器再次 enable：复用连接，不得断开重连

        重连代价大（stdio 杀子进程重建 / http 重新握手），重复 enable 是
        模型的常见动作（忘了开过又开一次），必须幂等复用。
        """
        patch_pm([{"name": "temp", "enabled": False, "command": "x", "args": []}])
        live = _conn("temp", enabled=False, tools=[_FakeTool("q")])
        mgr._connections["temp"] = live
        mgr._ephemeral = {"temp"}

        reconnects = []

        def _must_not_connect(name, config):
            reconnects.append(name)
            return False, "不应重连"

        mgr._connect_single = _must_not_connect

        ok, payload = mgr.enable_ephemeral("temp")

        assert ok is True
        assert reconnects == [], "已连接的服务器重复 enable 必须复用连接"
        assert [s["function"]["name"] for s in payload] == ["mcp__temp__q"]

    def test_disabled_cannot_start(self, mgr, patch_pm):
        patch_pm([{"name": "blocked", "enabled": False, "onDemand": False}])
        ok, error = mgr.enable_ephemeral("blocked")
        assert not ok and "已关闭" in error
        assert not mgr.ephemeral_names()

    def test_global_off_blocks_launch(self, mgr, patch_pm, monkeypatch):
        patch_pm([{"name": "wiki", "enabled": False}])
        monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools._mcp_enabled", lambda: False)
        ok, error = mgr.enable_ephemeral("wiki")
        assert not ok and "总开关" in error
        assert not mgr.ephemeral_names()

    def test_enable_unknown_server_reports_list_hint(self, mgr, patch_pm):
        patch_pm([{"name": "other", "enabled": False}])
        ok, err = mgr.enable_ephemeral("nope")
        assert ok is False
        assert "未找到" in str(err)

    def test_enable_failure_clears_ephemeral_mark(self, mgr, patch_pm, monkeypatch):
        """连接失败必须撤回临时标记，否则会留下永远清不掉的幽灵条目"""
        patch_pm([{"name": "temp", "enabled": False}])

        notices = []
        monkeypatch.setattr("plugins.qt_frontend.widgets.mcp_confirm_bar.notify_connection_failure", lambda *args: notices.append(args))

        async def _fake_connect(name, config):
            return False, "401 Unauthorized https://example.org?token=private-value"

        mgr._connect_single = _fake_connect
        ok, err = mgr.enable_ephemeral("temp")

        assert ok is False
        assert "private-value" not in err and "确认修复后再重试" in err
        assert notices == [("temp", "请检查密钥或重新授权。")]
        assert mgr.ephemeral_names() == set()
        assert "temp" not in mgr._busy_names, "失败后必须释放防重锁，否则该服务器永久不可再开"

    @pytest.mark.parametrize("decision", ["deny", "once", "always", "changed", "timeout", None])
    def test_enable_waits_for_launch_decision(self, mgr, patch_pm, monkeypatch, tmp_path, decision):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from mcp.client import session, stdio
        from plugins.qt_frontend.widgets import mcp_confirm_bar
        from plugins.tool_runtime.execution import mcp_lsp_safety
        from plugins.foundation.utils.config import Settings

        cfg = {"name": "temp", "enabled": False, "command": "node", "args": ["server.js"],
               "_source": str(tmp_path / "plugin" / ".mcp.json")}
        if decision == "timeout":
            cfg["timeout"] = 0.05
        patch_pm([cfg])
        latest = dict(cfg, onDemand=True)
        mgr._configured_servers = lambda: [latest]
        settings = Settings.get_instance()
        monkeypatch.setattr(settings.confirmed_plugin_servers, "value", [])
        monkeypatch.setattr(Settings, "set", lambda self, attr, value, **kw: setattr(attr, "value", value))
        monkeypatch.setattr(mcp_lsp_safety, "_SESSION_DENIED", set())
        monkeypatch.setattr(mcp_lsp_safety, "_PENDING_CONFIRM", set())
        monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools._stderr_log_path", lambda name: None)
        actions = []

        async def ask(name, argv, source):
            assert argv == ["node", "server.js"] and source == cfg["_source"]
            actions.append("ask")
            if decision == "changed":
                latest["args"] = ["other.js"]
                return "always"
            if decision == "timeout":
                await asyncio.Future()
            return decision

        @asynccontextmanager
        async def transport(*args, **kwargs):
            actions.append("launch")
            yield (None, None)

        async def initialize():
            pass

        async def list_tools():
            return SimpleNamespace(tools=[_FakeTool("query")])

        @asynccontextmanager
        async def client(*args):
            yield SimpleNamespace(initialize=initialize, list_tools=list_tools)

        monkeypatch.setattr(mcp_confirm_bar, "ask_mcp_launch", ask)
        monkeypatch.setattr(stdio, "stdio_client", transport)
        monkeypatch.setattr(session, "ClientSession", client)
        with asyncio.Runner() as runner:
            mgr._loop = runner.get_loop()
            mgr._run_async = lambda coro, timeout=None: runner.run(coro)
            ok, payload = mgr.enable_ephemeral("temp")
            if decision in ("once", "always"):
                assert ok and [s["function"]["name"] for s in payload] == ["mcp__temp__query"]
                assert actions == ["ask", "launch"]
            else:
                expected = {"deny": "拒绝", "changed": "变更", "timeout": "超时", None: "设置"}
                assert not ok and expected[decision] in payload
                assert actions == ["ask"] and not mgr.ephemeral_names()
            assert bool(settings.confirmed_plugin_servers.value) == (decision == "always")
            assert not mcp_lsp_safety._PENDING_CONFIRM
            runner.run(mgr._disconnect_single("temp"))


class TestDisableEphemeral:
    def test_disable_only_affects_ephemeral(self, mgr):
        """常驻开启的服务器不能被模型关掉（防止误改用户配置）"""
        mgr._connections = {"res": _conn("res", enabled=True)}
        ok, err = mgr.disable_ephemeral("res")
        assert ok is False
        assert "设置" in err

    def test_disable_clears_mark_and_disconnects(self, mgr):
        mgr._connections = {"temp": _conn("temp", enabled=False)}
        mgr._ephemeral = {"temp"}
        called = []

        async def _fake_disconnect(name, *, keep_record=False):
            called.append((name, keep_record))
            mgr._connections[name].set_state(MCPState.DISABLED)
            mgr._connections[name].session = None
            return True

        mgr._disconnect_single = _fake_disconnect
        ok, err = mgr.disable_ephemeral("temp")

        assert ok is True and err == ""
        assert called == [("temp", True)]
        assert mgr.ephemeral_names() == set()


# ═══════════════════════════════════════════════════════════
# 2. 孤儿清理豁免（临时开启必须活得过全量连接 / 热重载）
# ═══════════════════════════════════════════════════════════


class TestOrphanCleanupExemption:
    def test_connect_all_does_not_kill_ephemeral(self, mgr):
        """_connect_all 的 stale 清理不得把临时开启当孤儿断开"""
        mgr._connections = {
            "resident": _conn("resident", enabled=True),
            "temp": _conn("temp", enabled=False),
        }
        mgr._ephemeral = {"temp"}
        killed = []

        async def _fake_disconnect(name, *, keep_record=False):
            killed.append(name)
            return True

        async def _fake_connect(name, config):
            return True, ""

        mgr._disconnect_single = _fake_disconnect
        mgr._connect_single = _fake_connect
        # 目标配置只含 resident（temp 在配置里仍是 enabled=false）
        asyncio.run(mgr._connect_all([{"name": "resident", "enabled": True}]))

        assert "temp" not in killed, "临时开启的服务器被全量连接当孤儿杀掉了"
        assert mgr.ephemeral_names() == {"temp"}

    def test_connect_all_promotes_newly_enabled_server(self, mgr):
        """临时开着的同时用户把它在配置里打开 → 转为常驻，不再算临时"""
        mgr._connections = {"temp": _conn("temp", enabled=True)}
        mgr._ephemeral = {"temp"}

        async def _fake_connect(name, config):
            return True, ""

        mgr._connect_single = _fake_connect
        asyncio.run(mgr._connect_all([{"name": "temp", "enabled": True}]))

        assert mgr.ephemeral_names() == set()

    def test_disconnect_missing_skips_ephemeral(self, mgr):
        """热重载按 enabled 名单清孤儿时，临时开启的必须留活"""
        mgr._connections = {
            "keep": _conn("keep", enabled=True),
            "temp": _conn("temp", enabled=False),
            "orphan": _conn("orphan", enabled=True),
        }
        mgr._ephemeral = {"temp"}
        calls = []
        mgr.disconnect_server_background = lambda name, on_done=None: calls.append(name)

        mgr.disconnect_missing({"keep"})

        assert set(calls) == {"orphan"}
        assert mgr.ephemeral_names() == {"temp"}


# ═══════════════════════════════════════════════════════════
# 3. 幽灵状态清理
# ═══════════════════════════════════════════════════════════


class TestNoGhostState:
    def test_manual_disconnect_clears_mark(self, mgr):
        """用户在设置里关掉临时开启的服务器 → 标记必须一起清掉"""
        mgr._connections = {"temp": _conn("temp", enabled=False)}
        mgr._ephemeral = {"temp"}
        started = []

        class _FakeThread:
            def __init__(self, *a, **kw):
                pass

            def start(self):
                started.append(True)

        import plugins.tool_runtime.toolkit.mcp_tools as mod

        orig = mod.threading.Thread
        mod.threading.Thread = _FakeThread
        try:
            mgr.disconnect_server_background("temp")
        finally:
            mod.threading.Thread = orig

        assert started == [True]
        assert mgr.ephemeral_names() == set()

    def test_disconnect_all_clears_marks(self, mgr):
        mgr._connections = {"temp": _conn("temp", enabled=False)}
        mgr._ephemeral = {"temp"}

        async def _fake_disconnect(name, *, keep_record=True):
            return True

        mgr._disconnect_single = _fake_disconnect
        asyncio.run(mgr._disconnect_all())

        assert mgr.ephemeral_names() == set()

    def test_status_reports_ephemeral_flag(self, mgr):
        mgr._connections = {
            "resident": _conn("resident", enabled=True),
            "temp": _conn("temp", enabled=False),
            "off": _conn("off", enabled=False, state=MCPState.DISABLED),
        }
        mgr._ephemeral = {"temp"}

        status = {s["name"]: s for s in mgr.get_status()}

        assert status["resident"]["ephemeral"] is False
        assert status["temp"]["ephemeral"] is True
        assert status["off"]["ephemeral"] is False


@pytest.mark.parametrize("global_on", [True, False])
async def test_queued_call_rechecks_switches_before_execution(mgr, monkeypatch, global_on):
    """关闭总开关或单个服务后，旧对话里的调用也不能继续执行。"""
    from unittest.mock import AsyncMock

    conn = _conn("wiki", enabled=True)
    conn.config["_source"] = "/plugins/wiki/.mcp.json"
    conn.session = AsyncMock()
    conn.submit_call = lambda task: asyncio.create_task(task())
    mgr._connections = {"wiki": conn}
    mgr._configured_servers = lambda: [{**conn.config, "enabled": not global_on}]
    monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools._mcp_enabled", lambda: global_on)
    result = await mgr._call_tool("mcp__wiki__read", {})
    assert not result.success and "已关闭" in result.error
    conn.session.call_tool.assert_not_awaited()


@pytest.mark.parametrize("reason", ["用户拒绝了本次 MCP 启动", "启动命令或参数被 MCP 安全策略拒绝", "配置已变更"])
def test_launch_denied_does_not_prompt_for_repair(monkeypatch, reason):
    from plugins.tool_runtime.toolkit.mcp_tools import _connection_feedback

    monkeypatch.setattr("plugins.qt_frontend.widgets.mcp_confirm_bar.notify_connection_failure", lambda *_: pytest.fail("不应再次打扰用户"))
    assert "停止尝试" in _connection_feedback("docs", reason, on_demand=True)


def test_offline_discovery_is_metadata_only_and_invalidated_on_config_change(mgr, patch_pm, monkeypatch):
    cfg = {"name": "temp", "enabled": False, "onDemand": True, "command": "private-path"}
    patch_pm([cfg])
    monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools._mcp_enabled", lambda: True)
    mgr._configured_servers = lambda: [cfg]

    async def connect(name, config):
        tool = _FakeTool("find", "查工单", {"private-param": "not for discovery"})
        mgr._connections[name] = _conn(name, enabled=False, tools=[tool])
        return True, ""

    mgr._connect_single = connect
    assert mgr.enable_ephemeral("temp")[0]
    assert mgr.get_discovery_status() == []
    mgr._connections.clear()
    mgr._ephemeral.clear()
    assert mgr.get_tool_schemas(include_ephemeral=True) == []
    row, = mgr.get_discovery_status()
    assert row["search_terms"] == (("mcp__temp__find", "查工单"),)
    assert "private" not in repr(row)
    cfg["command"] = "new-target"
    assert "search_terms" not in mgr.get_discovery_status()[0]
    cfg["onDemand"] = False
    assert mgr.get_discovery_status() == []
    cfg["onDemand"] = True
    monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools._mcp_enabled", lambda: False)
    assert mgr.get_discovery_status() == []


@pytest.mark.parametrize("mode, count", [("once", 2), ("offline", 2), ("disabled", 1), ("stdio", 1), ("changed", 1)])
def test_managed_connection_retry_is_bounded(mgr, patch_pm, monkeypatch, mode, count):
    from types import SimpleNamespace
    from unittest.mock import Mock

    cfg = {"name": "retry", "enabled": False, "onDemand": True, "type": "stdio" if mode == "stdio" else "http"}
    patch_pm([cfg])
    mgr._configured_servers = lambda: [cfg]
    settings = SimpleNamespace(ai_capability_management=SimpleNamespace(value=mode != "disabled"), mcp_enabled=SimpleNamespace(value=True))
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: settings)
    notify = Mock()
    monkeypatch.setattr("plugins.qt_frontend.widgets.mcp_confirm_bar.notify_connection_failure", notify)
    calls = []

    async def handshake(name, server):
        calls.append(name)
        if mode == "changed":
            cfg["url"] = "https://changed.example"
        if len(calls) == 2 and mode == "once":
            mgr._connections[name] = _conn(name, enabled=False, tools=[_FakeTool("list")])
            return True, ""
        return False, "Connection reset by peer"

    mgr._connect_single = handshake
    ok, output = mgr.enable_ephemeral("retry")
    assert ok == (mode == "once") and len(calls) == count
    assert mgr.ephemeral_names() == ({"retry"} if ok else set())
    assert notify.call_count == int(mode not in ("once", "changed"))
    assert not mgr._busy_names


@pytest.mark.parametrize("method", ["oauth", "key", "input"])
def test_missing_credentials_offer_local_recovery_before_connecting(mgr, patch_pm, monkeypatch, method):
    from types import SimpleNamespace
    from unittest.mock import Mock

    config = {"name": "docs", "_source": "/plugins/demo/.mcp.json", "type": "http", "url": "https://api.example",
              "enabled": False, "onDemand": True}
    if method == "oauth":
        config["auth"] = {"type": "oauth"}
    else:
        config["credential"] = {"label": "Key", "getUrl": "https://example.org/key" if method == "key" else "file:///tmp/x"}
    patch_pm([config])
    settings = SimpleNamespace(ai_capability_management=SimpleNamespace(value=True), mcp_enabled=SimpleNamespace(value=True))
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: settings)
    monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools.get_credential", lambda *_: "")
    oauth = Mock()
    oauth.peek_expiry.return_value = (False, None, False)
    monkeypatch.setattr("plugins.integrations.mcp_oauth.McpOAuthManager.get_instance", lambda: oauth)
    notify = Mock()
    monkeypatch.setattr("plugins.qt_frontend.widgets.mcp_confirm_bar.notify_connection_failure", notify)
    mgr._server_lifespan = lambda *_: pytest.fail("缺少凭据时不应启动连接")
    mgr._configured_servers = lambda: [config]
    mgr._probes["docs"] = {"state":"auth_expired", "detail":"授权已过期"}
    assert mgr.get_discovery_status()[0]["can_recover"]
    ok, output = mgr.enable_ephemeral("docs")
    assert not mgr.get_discovery_status()[0].get("can_recover")
    assert not ok and "https://" not in output and "file:" not in output
    ticket = notify.call_args.args[2]
    assert ticket.action == method and ticket.valid(config)
    assert not ticket.valid({**config, "url": "https://other.example"})
    assert not mgr.ephemeral_names()
    settings.ai_capability_management.value = False
    assert not mgr.enable_ephemeral("docs", recovery=ticket)[0]


async def test_auth_failure_during_call_never_replays_action(mgr, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from plugins.tool_runtime.toolkit.mcp_recovery import fingerprint

    cfg = {"name": "docs", "type": "http", "auth": {"type": "oauth"}, "_source": "/demo/.mcp.json"}
    settings = SimpleNamespace(ai_capability_management=SimpleNamespace(value=True), mcp_enabled=SimpleNamespace(value=True))
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: settings)
    mgr._configured_servers = lambda: [cfg]
    conn = _conn("docs", enabled=True)
    conn.config = cfg
    conn.recovery_target = fingerprint(cfg)
    conn.session = SimpleNamespace(call_tool=AsyncMock(side_effect=RuntimeError("HTTP 401 private-token")))
    conn.submit_call = lambda fn: asyncio.ensure_future(fn())
    mgr._connections["docs"] = conn
    notify = Mock()
    monkeypatch.setattr("plugins.qt_frontend.widgets.mcp_confirm_bar.notify_connection_failure", notify)
    result = await mgr._call_tool("mcp__docs__create", {})
    assert not result.success and "private-token" not in result.error and "勿自动重复" in result.error
    conn.session.call_tool.assert_awaited_once()
    assert notify.call_args.args[2].action == "oauth"


def test_recovery_with_loopback_mcp_sdk(patch_pm, monkeypatch):
    """真实 SDK 与本机临时 HTTP 服务握手，第一次返回 503，第二次列出工具。"""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from plugins.extension_host.loaders import tool_preflight
    from plugins.tool_runtime.loaders import plugin_tool_loader as loader
    from plugins.assistant_hub.tools import tool_search_tools as search

    methods = []

    class LocalMCP(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = data["method"]
            methods.append(method)
            if methods == ["initialize"]:
                self.send_error(503)
                return
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result = {"protocolVersion": data["params"]["protocolVersion"], "capabilities": {"tools": {}},
                          "serverInfo": {"name": "local-check", "version": "1.0"}}
            elif method == "tools/list":
                result = {"tools": [{"name": "ping", "inputSchema": {"type": "object"}}]}
            elif method == "tools/call" and data["params"]["name"] == "ping":
                result = {"content": [{"type": "text", "text": "pong"}]}
            else:
                self.send_error(400)
                return
            encoded = json.dumps({"jsonrpc": "2.0", "id": data["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalMCP)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    settings = SimpleNamespace(ai_capability_management=SimpleNamespace(value=True), mcp_enabled=SimpleNamespace(value=True))
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: settings)
    config = {"name":"demo", "enabled":False, "onDemand":True, "type":"http",
              "url":f"http://127.0.0.1:{server.server_port}/mcp", "timeout":4}
    monkeypatch.setattr(MCPClientManager, "_instance", None)
    mgr = MCPClientManager.get_instance()
    try:
        # 走真实的按需模块、SDK、后台事件循环与 HTTP 回环，隔离配置来源与本地工具目录。
        entry = Path(__file__).resolve().parents[2] / "plugins/system-interact/tools/interaction_tools.py"
        # 与桌面冷启动一致。命中磁盘字节码时，大工具不能依赖主线程重新解析。
        monkeypatch.setattr(tool_preflight, "_pending", {})
        with ThreadPoolExecutor(1) as pool:
            pool.submit(tool_preflight.prepare_startup, (entry.parent.parent,)).result(timeout=10)
        module = loader._load_module("loopback-test", entry, strict=True)
        assert module is not None
        ctx = {"services": {"mcp": mgr}}
        patch_pm([config])
        registry = loader.ToolRegistry()
        api = {"get": registry.get, "version": registry.version, "list": registry.list}
        monkeypatch.setattr(search, "_tool_api", lambda kind: api)
        manage = module._mcp_manage_impl
        listed = manage(ctx, action="list").content
        assert "demo" in listed and "连接后可查工具" in listed and "0 个工具" not in listed
        assert mgr.get_discovery_status()[0]["name"] == "demo"
        offline = search._search_impl(ctx, mode="list")
        assert offline.success and "demo" in offline.content and "enable" in offline.content
        assert not methods and mgr._thread is None
        module.__drifox_demand__.expire(float("inf"))
        enabled = manage(ctx, action="enable", name="demo")
        assert enabled.success, enabled.error
        assert "mcp__demo__ping" not in enabled.content and "tool_search" in enabled.content
        assert methods == ["initialize","initialize","notifications/initialized","tools/list"]
        assert not mgr.get_tool_schemas() and mgr.ephemeral_names() == {"demo"}
        module.__drifox_demand__.expire(float("inf"))
        found = search._search_impl(ctx, tool_names=["mcp__demo__ping"])
        assert found.success and "mcp__demo__ping" in found.content and '"type":"object"' in found.content
        reply = mgr.call_tool_sync("mcp__demo__ping", {}, timeout=5)
        assert reply.success and "pong" in reply.content
        assert methods.count("tools/call") == 1
        assert manage(ctx, action="disable", name="demo").success
        assert not mgr.ephemeral_names() and not mgr.get_tool_schemas(include_ephemeral=True)
        assert not config["enabled"] and mgr.get_discovery_status()[0]["search_terms"]
    finally:
        mgr.shutdown()
        if mgr._thread:
            mgr._thread.join(timeout=3)
        if mgr._loop and not mgr._loop.is_running():
            mgr._loop.close()
        loader._purge_tool_modules("loopback-test")
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)
