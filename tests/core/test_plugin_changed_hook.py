# -*- coding: utf-8 -*-
"""PluginChanged hook 事件测试

覆盖：
- matcher 按子事件 action pipe 匹配（installed|enabled 等）
- trigger_plugin_changed_hook 全局触发辅助（diff 附加 + 无 backend 静默）
- PluginHostService._infer_plugin_changed_action 推断
"""

import pytest

from plugins.conversation_engine.core.hooks.hook_manager import HookManager, HookMatchRule


def _rule(matcher: str) -> HookMatchRule:
    return HookMatchRule(matcher=matcher)


class TestPluginChangedMatcher:
    """matcher 按 context["action"] pipe 匹配"""

    def _ctx(self, action: str) -> dict:
        return {"event_name": "PluginChanged", "action": action}

    def test_single_action_match(self):
        assert _rule("installed").matches(self._ctx("installed")) is True
        assert _rule("installed").matches(self._ctx("updated")) is False

    def test_pipe_multi_action(self):
        rule = _rule("installed|enabled|mcp_failed")
        assert rule.matches(self._ctx("enabled")) is True
        assert rule.matches(self._ctx("mcp_failed")) is True
        assert rule.matches(self._ctx("uninstalled")) is False

    def test_empty_matcher_matches_all(self):
        assert _rule(None).matches(self._ctx("anything")) is True
        assert _rule("").matches(self._ctx("anything")) is True

    def test_empty_action_no_match(self):
        """context 缺 action（异常场景）时非空 matcher 不匹配"""
        assert _rule("installed").matches({"event_name": "PluginChanged"}) is False

    def test_sub_actions_match(self):
        """工具级子动作（sub_actions）匹配：matcher 可精确到工具增删改"""
        rule = _rule("tools_added|tools_removed|tools_updated")
        # action 未命中但 sub_actions 命中 → 触发
        assert (
            rule.matches({"event_name": "PluginChanged", "action": "enabled", "sub_actions": ["tools_added"]}) is True
        )
        assert (
            rule.matches({"event_name": "PluginChanged", "action": "installed", "sub_actions": ["tools_updated"]})
            is True
        )
        # 仅 MCP 变化（子动作不在 matcher）→ 不触发
        assert rule.matches({"event_name": "PluginChanged", "action": "enabled", "sub_actions": ["mcp_added"]}) is False
        # action 与 matcher 都不相关 → 不触发
        assert rule.matches({"event_name": "PluginChanged", "action": "installed", "sub_actions": []}) is False

    def test_action_and_sub_actions_mixed(self):
        """插件级 action 与子动作混合 matcher"""
        rule = _rule("installed|tools_removed")
        assert rule.matches({"event_name": "PluginChanged", "action": "installed"}) is True
        assert (
            rule.matches({"event_name": "PluginChanged", "action": "updated", "sub_actions": ["tools_removed"]}) is True
        )
        assert rule.matches({"event_name": "PluginChanged", "action": "updated", "sub_actions": []}) is False


class TestTriggerPluginChangedHook:
    """全局触发辅助：无 backend / 无注册 hook 静默，diff 基线刷新"""

    def test_no_backend_silent(self, monkeypatch):
        """无活跃 backend 时不抛异常（快照基线仍刷新）"""
        from plugins.conversation_engine.core.conversation.backend import ChatBackend
        from plugins.conversation_engine.core.hooks import hook_manager as hm

        monkeypatch.setattr(ChatBackend, "_active_instances", [])
        hm.trigger_plugin_changed_hook({"action": "mcp_added", "server_name": "x"})
        # 首次调用建立基线
        assert hm._plugin_snapshot_tools is not None

    def test_no_registered_hook_skips_trigger(self, monkeypatch):
        """PluginChanged 无注册 hook 时不投递线程池（基线仍刷新）"""
        from plugins.conversation_engine.core.conversation.backend import ChatBackend
        from plugins.conversation_engine.core.hooks import hook_manager as hm

        submitted: list = []
        monkeypatch.setattr(
            hm,
            "_get_parallel_executor",
            lambda: type("E", (), {"submit": staticmethod(lambda f, *a: submitted.append(a))})(),
        )
        fake_hm = type("FakeHookManager", (), {"_hooks": {}})()
        fake_backend = type("B", (), {"_hook_manager": fake_hm})()
        monkeypatch.setattr(ChatBackend, "_active_instances", [fake_backend])
        hm.trigger_plugin_changed_hook({"action": "enabled"})
        assert submitted == []

    def test_reload_broadcasts_through_service_before_ui(self, monkeypatch):
        """真实调用插件服务，确保热更同步广播、只计算一次差异，并隔离已关闭的窗口。"""
        from types import SimpleNamespace

        from plugins.conversation_engine.core.conversation.backend import ChatBackend
        from plugins.conversation_engine.core.hooks import hook_manager as hm
        from plugins.extension_host.host import PluginHostService

        events = []

        def instance(name, active=True):
            def notify(event, data):
                assert event == "PluginChanged"
                events.append((name, data))
                if name == "closing":
                    raise RuntimeError("window closed")

            hooks = SimpleNamespace(_hooks={"PluginChanged": []}, trigger_event=notify)
            return SimpleNamespace(_ui_valid=active, _hook_manager=hooks)

        monkeypatch.setattr(
            ChatBackend,
            "_active_instances",
            [
                instance("closed", False),
                instance("a"),
                instance("closing"),
                instance("b"),
            ],
        )
        diffs = [{"tools_updated": ["example"]}]
        monkeypatch.setattr(hm, "_compute_plugin_snapshot_diff", lambda: diffs.pop())
        service = PluginHostService.__new__(PluginHostService)
        service._trigger_plugin_changed_hook({"services": True, "_event_seq": 42}, "qt_frontend", "updated")
        assert [name for name, _ in events] == ["a", "closing", "b"]
        assert not diffs
        assert events[0][1] is not events[-1][1]
        assert all(
            data
            == {
                "action": "updated",
                "plugin_name": "qt_frontend",
                "components": {"services": True},
                "diff": {"tools_updated": ["example"]},
                "sub_actions": ["tools_updated"],
            }
            for _, data in events
        )


class TestInferAction:
    """PluginHostService._infer_plugin_changed_action 推断"""

    def test_sentinel_is_installed(self):
        from plugins.extension_host.host import PluginHostService

        svc = PluginHostService.__new__(PluginHostService)
        assert svc._infer_plugin_changed_action(PluginHostService._NEW_PLUGIN_SENTINEL) == "installed"

    def test_empty_name_is_updated(self):
        from plugins.extension_host.host import PluginHostService

        svc = PluginHostService.__new__(PluginHostService)
        assert svc._infer_plugin_changed_action("") == "updated"

    def test_missing_plugin_is_uninstalled(self, monkeypatch):
        from plugins.extension_host.host import PluginHostService

        svc = PluginHostService.__new__(PluginHostService)
        monkeypatch.setattr(
            "plugins.extension_host.managers.plugin_manager.PluginManager.get_instance",
            staticmethod(lambda: type("PM", (), {"has_plugin": staticmethod(lambda n: False)})()),
        )
        assert svc._infer_plugin_changed_action("gone") == "uninstalled"


class TestFormatToolChangesSchema:
    """注入 hook 的 schema 获取：本地工具必须注入完整 schema，禁止误标 MCP 工具

    回归背景：hook 经 caps_for 走 manifest 声明裁剪，system-hooks 一旦漏声明
    tool.read，所有 tools_added 的 schema 都查不到，全部退化成「MCP 工具」回退文案。
    """

    @pytest.fixture()
    def hook_module(self):
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[2] / "plugins" / "system-hooks" / "hooks" / "format_tool_changes.py"
        spec = importlib.util.spec_from_file_location("format_tool_changes_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @pytest.fixture()
    def real_manifest_plugin_manager(self, monkeypatch):
        """真实调用方解析还需核对已启用的插件目录和清单。"""
        import json
        from pathlib import Path
        from types import SimpleNamespace

        from plugins.extension_host.managers.plugin_manager import PluginManager

        root = Path(__file__).resolve().parents[2] / "plugins" / "system-hooks"
        manifest = json.loads((root / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
        pm = PluginManager()
        pm._initialized = True
        pm._plugins = {"system-hooks": SimpleNamespace(name="system-hooks", manifest=manifest, path=root)}
        monkeypatch.setattr(PluginManager, "_instance", pm)
        return manifest

    def test_local_tool_injects_full_schema_not_mcp_fallback(
        self, monkeypatch, hook_module, real_manifest_plugin_manager
    ):
        """manifest 声明了 tool.read 时，新增本地工具必须带完整 schema 注入"""
        from plugins.tool_runtime.toolkit.registry import ToolRegistry

        tr = ToolRegistry.get_instance()
        probe = "___test_probe_local_tool"
        schema = {
            "type": "function",
            "function": {
                "name": probe,
                "description": "回归探针",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        assert tr.register(name=probe, schema=schema, impl=lambda: None, danger="safe", source="plugin:test")
        try:
            # manifest 必须声明 tool.read（否则 hook 拿不到注册表，全部误标 MCP）
            assert "tool.read" in real_manifest_plugin_manager.get("capabilities", []), (
                "system-hooks manifest 必须声明 tool.read，否则工具变更注入全部误标为 MCP 工具"
            )
            out = hook_module.hook(
                "PluginChanged",
                {"action": "enabled", "plugin_name": "some-plugin", "diff": {"tools_added": [probe]}},
            )
            assert probe in out
            assert "完整 schema" in out
            assert "MCP 工具" not in out
        finally:
            tr.unregister(probe)


def test_snapshot_detects_nested_edits_and_mcp_changes(monkeypatch):
    from types import SimpleNamespace

    from plugins.conversation_engine import dependencies
    from plugins.conversation_engine.core.hooks import hook_manager as hm

    params = {"properties": {"a": {"type": "string"}}, "type": "object"}
    tool = SimpleNamespace(name="edit", schema={"description": "编辑", "input_schema": params})
    entries = [tool, SimpleNamespace(name="old", schema={})]
    servers = [{"name": "a"}, {"name": "b", "enabled": False}]
    monkeypatch.setattr(dependencies, "tools_registry", lambda: SimpleNamespace(list=entries.copy))
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: SimpleNamespace(get_mcp_servers=servers.copy))
    monkeypatch.setattr(hm, "_plugin_snapshot_tools", None)
    monkeypatch.setattr(hm, "_plugin_snapshot_mcp", None)
    diff = hm._compute_plugin_snapshot_diff
    assert diff() is None
    tool.schema = {"function": {"description": "编辑", "parameters": dict(reversed(params.items()))}}
    assert diff() is None
    params["properties"]["a"]["type"] = "integer"
    entries[1:] = [SimpleNamespace(name=name, schema={}) for name in ("z", "b")]
    servers[0]["enabled"], servers[1]["enabled"] = False, True
    assert diff() == {
        "tools_added": ["b", "z"],
        "tools_removed": ["old"],
        "tools_updated": ["edit"],
        "mcp_added": ["b"],
        "mcp_removed": ["a"],
    }
    assert diff() is None
    servers.clear()
    removed = diff()
    assert removed is not None and removed["mcp_removed"] == ["b"]
