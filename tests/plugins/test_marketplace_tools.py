# -*- coding: utf-8 -*-
"""plugin-marketplace 工具组件回归（零网络、零磁盘写入）

覆盖：
- manifest 声明 tools 组件与 module_prefixes（AST 安全网放行所必需）
- 2 个工具（marketplace / marketplace_manage）注册成功、danger 分级正确、schema name 与注册名一致
- 保护分支：插件市场自身不可操作、系统/内置插件不可卸载
- 已装列表分组输出（用户插件详列 / 内置系统折叠）
- 详情工具：输出完整信息/本地目录，未知插件报错
"""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN = ROOT / "plugins" / "plugin-marketplace"
TOOL_FILE = PLUGIN / "tools" / "marketplace_tools.py"

_TOOL_NAMES = {
    "marketplace",
    "marketplace_manage",
}
_DANGEROUS = {
    "marketplace_manage",
}


@pytest.fixture(scope="module")
def tool_mod():
    from plugins.tool_backend.loaders.plugin_tool_loader import _load_module

    mod = _load_module("plugin-marketplace", TOOL_FILE, "system")
    assert mod is not None, "工具模块加载失败（AST guard / 语法）"
    return mod


class _FakeInstaller:
    """只读桩：不扫盘、不联网"""
    last_error = ""

    def __init__(self, status_map, inst_map=None):
        self._status_map = status_map
        self._inst_map = inst_map or {}

    def get_status_map(self):
        return dict(self._status_map)

    def get_installed_map(self):
        return dict(self._inst_map)

    def get_installed_version(self, name):
        return self._inst_map.get(name)

    def get_manifest_map(self):
        return {}


def test_manifest_declares_tools_and_module_prefix():
    data = json.loads((PLUGIN / ".drifox-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert data["components"].get("tools") is True
    # AST 安全网按声明放行工具模块内的私有包注册，缺声明会被拒载
    assert "_plugin_marketplace_ui" in data.get("module_prefixes", [])


def test_registers_two_tools(tool_mod):
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    tool_mod.register(_PluginRegistryProxy(registry, "plugin-marketplace", ROOT / "plugins"))
    tools = registry._tools
    assert set(tools) == _TOOL_NAMES
    for name, reg in tools.items():
        fn = reg.schema["function"]
        assert fn["name"] == name
        assert fn["parameters"]["type"] == "object"
        assert reg.danger == ("dangerous" if name in _DANGEROUS else "safe")
        assert reg.source.startswith("plugin:")


def test_rejects_self_operation(tool_mod):
    res = tool_mod._set_enabled_impl({}, plugin="plugin-marketplace", enabled=False)
    assert res.success is False
    assert "自身" in res.error


def test_rejects_system_uninstall(tool_mod, monkeypatch):
    monkeypatch.setattr(
        tool_mod, "_installer", lambda: _FakeInstaller({"system-tools": "system"})
    )
    res = tool_mod._uninstall_impl({}, plugin="system-tools")
    assert res.success is False
    assert "不能卸载" in res.error


def test_install_short_circuits_when_installed(tool_mod, monkeypatch):
    monkeypatch.setattr(
        tool_mod,
        "_installer",
        lambda: _FakeInstaller({"browser": "enabled"}, {"browser": "1.4.4"}),
    )
    res = tool_mod._install_impl({}, plugin="browser")
    assert res.success is True
    assert "已安装" in res.content and "未重复安装" in res.content


def test_installed_list_folds_builtin(tool_mod, monkeypatch):
    monkeypatch.setattr(
        tool_mod,
        "_installer",
        lambda: _FakeInstaller(
            {"demo": "enabled", "system-tools": "system"}, {"demo": "1.0.0", "system-tools": "1.0.0"}
        ),
    )
    res = tool_mod._installed_impl({}, check_update=False)
    assert res.success is True
    assert "1. demo | 已安装·启用 v1.0.0" in res.content
    assert "另有 1 个内置/系统插件" in res.content


def test_detail_reports_unknown_plugin(tool_mod, monkeypatch):
    monkeypatch.setattr(tool_mod, "_installer", lambda: _FakeInstaller({}))
    monkeypatch.setattr(tool_mod, "_find_market_plugin", lambda name, force=False: None)
    res = tool_mod._detail_impl({}, plugin="no-such-plugin")
    assert res.success is False
    assert "没有任何名为" in res.error or "都没有名为" in res.error


def test_detail_outputs_fields_and_local_dir(tool_mod, monkeypatch, tmp_path):
    plugin_dir = tmp_path / "demo"
    (plugin_dir / ".drifox-plugin").mkdir(parents=True)
    (plugin_dir / ".drifox-plugin" / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": "1.2.3"}), encoding="utf-8"
    )

    class _Inst(_FakeInstaller):
        _plugins_dir = tmp_path
        _disabled_dir = tmp_path / "nope"
        _system_dir = tmp_path / "nope2"

        def get_manifest_map(self):
            return {"demo": {"name": "demo", "version": "1.2.3", "components": {"ui": True}}}

    monkeypatch.setattr(
        tool_mod,
        "_installer",
        lambda: _Inst({"demo": "enabled"}, {"demo": "1.2.3"}),
    )
    monkeypatch.setattr(
        tool_mod,
        "_find_market_plugin",
        lambda name, force=False: {
            "name": "demo",
            "version": "1.2.3",
            "description": "演示插件",
            "min_host_version": "0.1.0",
        },
    )
    res = tool_mod._detail_impl({}, plugin="demo")
    assert res.success is True
    assert "插件 demo v1.2.3" in res.content
    assert "描述：演示插件" in res.content
    assert "兼容：平台与宿主版本均满足" in res.content
    assert "组件：ui" in res.content
    assert f"本地目录：{plugin_dir.resolve()}" in res.content


# ── 展示名（display_name）解析回归 ──────────────────────
# 市场条目 name 是英文 slug 主键，display_name.zh 是中文展示名；
# 搜索结果只展示中文名，工具必须两者都收，否则「搜得到装不了」。

_MARKET_STUB = [
    {"name": "demo-a", "display_name": {"zh": "演示插件"}, "version": "1.0.0", "downloads": 3},
    {"name": "demo-b", "display_name": {"zh": "另一个"}, "version": "2.0.0", "downloads": 9},
]


def test_find_market_plugin_by_display_name(tool_mod, monkeypatch):
    monkeypatch.setattr(tool_mod, "_market_plugins", lambda force=False: list(_MARKET_STUB))
    assert tool_mod._find_market_plugin("demo-a")["name"] == "demo-a"
    assert tool_mod._find_market_plugin("演示插件")["name"] == "demo-a"
    assert tool_mod._find_market_plugin("不存在的名字") is None


def test_find_market_plugin_display_ambiguous_takes_top_downloads(tool_mod, monkeypatch):
    plugins = [
        {"name": "low", "display_name": {"zh": "同名"}, "downloads": 3},
        {"name": "high", "display_name": {"zh": "同名"}, "downloads": 9},
    ]
    monkeypatch.setattr(tool_mod, "_market_plugins", lambda force=False: list(plugins))
    assert tool_mod._find_market_plugin("同名")["name"] == "high"


class _FakeMarketData:
    """search 链路桩：fetch 返回预置插件列表，零网络"""

    def __init__(self, plugins):
        self._plugins = plugins

    def get_marketplace(self):
        return self

    def fetch(self, force=False):
        return {"plugins": list(self._plugins), "_errors": []}


def test_search_line_includes_slug(tool_mod, monkeypatch):
    monkeypatch.setattr(tool_mod, "_market_data", lambda: _FakeMarketData(list(_MARKET_STUB)))
    monkeypatch.setattr(tool_mod, "_installer", lambda: _FakeInstaller({}, {}))
    res = tool_mod._search_impl({})
    assert res.success is True
    assert "演示插件 (demo-a)" in res.content
    assert "标识名" in res.content


def test_resolve_local_name_by_display(tool_mod):
    class _Inst(_FakeInstaller):
        def get_manifest_map(self):
            return {"demo-a": {"name": "demo-a", "display_name": {"zh": "演示插件"}}}

    inst = _Inst({"demo-a": "enabled"}, {"demo-a": "1.0.0"})
    assert tool_mod._resolve_local_name("demo-a", inst) == "demo-a"
    assert tool_mod._resolve_local_name("演示插件", inst) == "demo-a"
    assert tool_mod._resolve_local_name("no-such", inst) == "no-such"


def test_install_resolves_display_name_short_circuit(tool_mod, monkeypatch):
    class _Inst(_FakeInstaller):
        def get_manifest_map(self):
            return {"browser": {"name": "browser", "display_name": {"zh": "内置浏览器"}}}

    monkeypatch.setattr(
        tool_mod, "_installer", lambda: _Inst({"browser": "enabled"}, {"browser": "1.7.1"})
    )
    monkeypatch.setattr(
        tool_mod,
        "_find_market_plugin",
        lambda name, force=False: {"name": "browser", "version": "1.7.1"}
        if name == "内置浏览器"
        else None,
    )
    res = tool_mod._install_impl({}, plugin="内置浏览器")
    assert res.success is True
    assert "已安装" in res.content and "未重复安装" in res.content


def test_detail_resolves_display_name(tool_mod, monkeypatch):
    class _Inst(_FakeInstaller):
        def get_manifest_map(self):
            return {"demo-a": {"name": "demo-a", "version": "1.0.0"}}

    monkeypatch.setattr(
        tool_mod, "_installer", lambda: _Inst({"demo-a": "enabled"}, {"demo-a": "1.0.0"})
    )
    monkeypatch.setattr(
        tool_mod,
        "_find_market_plugin",
        lambda name, force=False: {"name": "demo-a", "version": "1.0.0"}
        if name == "演示插件"
        else None,
    )
    res = tool_mod._detail_impl({}, plugin="演示插件")
    assert res.success is True
    assert "插件 demo-a v1.0.0" in res.content
    assert "已安装·启用" in res.content


def test_installed_keyword_matches_display_name(tool_mod, monkeypatch):
    class _Inst(_FakeInstaller):
        def get_manifest_map(self):
            return {"demo-a": {"name": "demo-a", "display_name": {"zh": "演示插件"}}}

    monkeypatch.setattr(
        tool_mod, "_installer", lambda: _Inst({"demo-a": "enabled"}, {"demo-a": "1.0.0"})
    )
    res = tool_mod._installed_impl({}, keyword="演示", check_update=False)
    assert res.success is True
    assert "demo-a（演示插件）" in res.content

# ── action 分派 ────────────────────────────────────────

def test_query_action_dispatch(tool_mod, monkeypatch):
    seen = []

    def _impl(ctx, **kwargs):
        seen.append(kwargs)
        return "ok"

    monkeypatch.setitem(tool_mod._QUERY_ACTIONS, "search", _impl)
    assert tool_mod._marketplace_query_impl({}, action="search", keyword="x") == "ok"
    assert seen == [{"keyword": "x"}], "action 不应透传给子实现"


def test_unknown_action_rejected(tool_mod):
    res = tool_mod._marketplace_query_impl({}, action="install")
    assert res.success is False
    assert "不支持 action" in res.error


def test_preview_dispatches_by_action(tool_mod):
    assert tool_mod._preview_marketplace({"action": "search", "keyword": "git"}) == '搜索插件 "git"'
    assert tool_mod._preview_marketplace({"action": "installed"}) == "列出已安装插件"
    assert tool_mod._preview_marketplace({"action": "detail", "plugin": "browser"}) == "插件详情 browser"
    assert tool_mod._preview_manage({"action": "install", "plugin": "browser"}) == "安装插件 browser"
    assert (
        tool_mod._preview_manage({"action": "set_enabled", "plugin": "browser", "enabled": False})
        == "禁用插件 browser"
    )
