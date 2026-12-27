# -*- coding: utf-8 -*-
"""test_schema_filter.py — assistant_hub 工具权限档位过滤测试。"""

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_MODULE = _ROOT / "plugins" / "assistant_hub" / "tools" / "schema_filter.py"

spec = importlib.util.spec_from_file_location("test_assistant_schema_filter_mod", str(_MODULE))
m = importlib.util.module_from_spec(spec)
sys.modules.setdefault("test_assistant_schema_filter_mod", m)
spec.loader.exec_module(m)

# 直接 import：schema_filter.register() 内部就是从 plugins.tool_runtime.toolkit.registry 拿单例，
# 测试必须用同一份模块对象才能断言到注册结果
from plugins.tool_runtime.toolkit.registry import ToolRegistry as _RealRegistry


class _A:
    tool_access = "full"


class _Mgr:
    aid = "a1"
    mode = "full"

    def active_id(self):
        return self.aid

    def get(self, aid):
        a = _A()
        a.tool_access = self.mode
        return a

    def tool_access_for(self, sid):
        return self.mode


def _schemas():
    return [
        {"type": "function", "function": {"name": n, "description": n}}
        for n in ("read", "grep", "bash", "write", "edit", "recall_experience")
    ]


def _patch_manager(monkeypatch, mode):
    mgr = _Mgr()
    mgr.mode = mode
    monkeypatch.setattr(m, "_get_manager", lambda: mgr)
    return mgr


def test_full_no_filter(monkeypatch):
    _patch_manager(monkeypatch, "full")
    schemas = _schemas()
    out = m.filter_tools_schema(schemas, {"session_id": "s1"})
    assert out is schemas and len(out) == 6


def test_minimal_bash_write_edit(monkeypatch):
    _patch_manager(monkeypatch, "minimal")
    out = m.filter_tools_schema(_schemas(), {"session_id": "s1"})
    assert [s["function"]["name"] for s in out] == ["bash", "write", "edit"]


def test_search_meta_only(monkeypatch):
    _patch_manager(monkeypatch, "search")
    schemas = _schemas() + [
        {"type": "function", "function": {"name": n, "description": n}} for n in ("tool_search", "tool_execute")
    ]
    out = m.filter_tools_schema(schemas, {"session_id": "s1"})
    assert [s["function"]["name"] for s in out] == ["tool_search", "tool_execute"]


def test_none_empty(monkeypatch):
    _patch_manager(monkeypatch, "none")
    assert m.filter_tools_schema(_schemas(), {"session_id": "s1"}) == []


def test_readonly_only_safe(monkeypatch):
    _patch_manager(monkeypatch, "readonly")
    # 危险等级来自注册表，不能依赖先前测试是否触发过插件懒加载。
    registry = _RealRegistry()
    monkeypatch.setattr(_RealRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr("plugins.tool_runtime.toolkit._ensure_plugin_tools_loaded", lambda: None)
    for schema in _schemas():
        name = schema["function"]["name"]
        danger = "dangerous" if name in {"write", "edit", "bash"} else "safe"
        registry.register(name, schema, source="plugin:test", danger=danger)
    out = m.filter_tools_schema(_schemas(), {"session_id": "s1"})
    names = [s["function"]["name"] for s in out]
    assert set(names) == {"read", "grep", "recall_experience"}


def test_no_manager_passthrough(monkeypatch):
    monkeypatch.setattr(m, "_get_manager", lambda: None)
    schemas = _schemas()
    out = m.filter_tools_schema(schemas, {"session_id": "s1"})
    assert out is schemas


def test_register_wires_registry(monkeypatch):
    """register() 把过滤器挂到 plugins.tool_runtime.toolkit.registry 的 ToolRegistry 单例。"""
    reg = _RealRegistry()
    monkeypatch.setattr(_RealRegistry, "_instance", reg)
    m.register(None)  # 参数仅占位（真实入口传 proxy，这里直接用单例）
    assert "assistant_hub" in reg._schema_filters
    # 全链路：full 模式不过滤
    _patch_manager(monkeypatch, "full")
    out = reg.apply_schema_filters(_schemas(), {"session_id": "s1"})
    assert len(out) == 6


def test_search_snapshot_advertises_servers_only(monkeypatch):
    _patch_manager(monkeypatch, "search")
    names = ["tool_search", "tool_execute", "mcp__wiki__read_page", "mcp__wiki__find"]
    schemas = [{"function": {"name": name, "description": name}} for name in names]
    result = m.filter_tools_schema(schemas, {})
    assert [s["function"]["name"] for s in result] == names[:2]
    description = result[0]["function"]["description"]
    assert description.count("wiki") == 1 and "read_page" not in description
    assert schemas[0]["function"]["description"] == "tool_search"


def test_coding_exposes_registered_core_tools_and_discovery_in_snapshot_order(monkeypatch):
    _patch_manager(monkeypatch, "coding")
    names = ["mcp__docs__find", "bash", "tool_search", "multi_edit", "webfetch", "read", "tool_execute", "grep"]
    schemas = [{"function": {"name": name, "description": name}} for name in names]
    result = m.filter_tools_schema(schemas, {"session_id": "coding-session"})
    assert [s["function"]["name"] for s in result] == ["bash", "tool_search", "multi_edit", "read", "tool_execute", "grep"]
    assert "docs" in result[1]["function"]["description"]
    assert schemas[2]["function"]["description"] == "tool_search"


def test_disabled_learning_hides_inactive_fields_only_from_new_snapshot(monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace

    from plugins.assistant_hub.tools import tool_search_tools

    _patch_manager(monkeypatch, "full")
    schemas = [deepcopy(tool_search_tools._SCHEMA), deepcopy(tool_search_tools._EXECUTE_SCHEMA)]
    before = deepcopy(schemas)
    entry = SimpleNamespace(source="plugin:assistant_hub", schema=tool_search_tools._SCHEMA)
    monkeypatch.setattr(m, "_tool_api", lambda: {"get": lambda name: entry})
    projected = m.filter_tools_schema(schemas, {"ai_capability_management": False})
    props = projected[0]["function"]["parameters"]["properties"]
    assert props["mode"]["enum"] == ["search", "discover", "list"]
    assert "experience" not in props["mode"]["description"]
    assert set(props) == set(before[0]["function"]["parameters"]["properties"]) - {"checks", "experience_id"}
    assert m.filter_tools_schema(schemas, {"ai_capability_management": True}) == before
    assert m.filter_tools_schema(schemas, {"nested_call": True}) == before
    assert schemas == before
    entry.source = "plugin:custom"
    assert m.filter_tools_schema(schemas, {"ai_capability_management": False}) == before
