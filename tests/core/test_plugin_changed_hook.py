# -*- coding: utf-8 -*-
"""PluginChanged hook 事件测试

覆盖：
- matcher 按子事件 action pipe 匹配（installed|enabled 等）
- trigger_plugin_changed_hook 全局触发辅助（diff 附加 + 无 backend 静默）
- PluginHostService._infer_plugin_changed_action 推断
"""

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


def test_builtin_hooks_do_not_push_changed_tool_schemas():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "plugins/system-hooks/hooks/hooks.json"
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    assert "builtin_format_tool_changes" not in str(hooks)
    assert "format_tool_changes" not in str(hooks)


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
