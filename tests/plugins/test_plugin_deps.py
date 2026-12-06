# -*- coding: utf-8 -*-
"""插件前置依赖（dependencies.plugins）：解析、门禁、拓扑序。

契约文档：docs/plugins/plugin-dependencies.md
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.plugins.managers.plugin_manager import PluginInfo
from app.plugins.plugin_deps import (
    MAX_DECLARED,
    PLUGIN_NAME_RE,
    PluginDep,
    evaluate,
    normalize_declared,
    satisfies,
    topo_order,
)


def _plugin(name: str, version: str = "1.0.0", deps=None) -> SimpleNamespace:
    manifest = {"name": name, "version": version}
    if deps is not None:
        manifest["dependencies"] = {"plugins": deps}
    return SimpleNamespace(name=name, manifest=manifest, version=version)


# ── 解析 ──────────────────────────────────────────────


def test_name_re_matches_manager_rule():
    """两处插件名规则必须一致（本模块不能 import PluginManager，靠断言守）。"""
    from app.plugins.managers.plugin_manager import _PLUGIN_NAME_RE

    assert PLUGIN_NAME_RE.pattern == _PLUGIN_NAME_RE.pattern


def test_normalize_str_and_dict_forms():
    manifest = {
        "dependencies": {
            "plugins": {
                "base": ">=1.2.0",
                "extra": {"version": "^2.0", "optional": True, "reason": "只少一个按钮"},
            }
        }
    }
    out = normalize_declared(manifest, "self")
    assert out["base"] == PluginDep(name="base", constraint=">=1.2.0")
    assert out["extra"].optional is True
    assert out["extra"].constraint == "^2.0"
    assert out["extra"].reason == "只少一个按钮"


def test_normalize_defaults_to_any_version():
    out = normalize_declared({"dependencies": {"plugins": {"base": ""}}}, "self")
    assert out["base"].constraint == "*"


@pytest.mark.parametrize(
    "raw",
    [
        {"base": 123},  # 值类型不符
        {"base": ["1.0"]},  # 值类型不符
        {"../evil": ">=1"},  # 非法插件名
        {"self": ">=1"},  # 自依赖
        {"base": ">=1.0.0 || <2"},  # 非法约束串
        {"base": "latest"},  # 非法约束串
    ],
)
def test_normalize_drops_invalid(raw):
    assert normalize_declared({"dependencies": {"plugins": raw}}, "self") == {}


def test_normalize_truncates_to_limit():
    raw = {f"p{i}": ">=1" for i in range(MAX_DECLARED + 5)}
    assert len(normalize_declared({"dependencies": {"plugins": raw}}, "self")) == MAX_DECLARED


def test_normalize_absent_returns_empty():
    assert normalize_declared({}, "self") == {}
    assert normalize_declared({"dependencies": "oops"}, "self") == {}
    assert normalize_declared({"dependencies": {"pip": {"default": ["httpx"]}}}, "self") == {}


# ── 版本约束 ──────────────────────────────────────────


@pytest.mark.parametrize(
    "version,constraint,expected",
    [
        ("1.2.3", "*", True),
        ("1.2.3", "", True),
        ("1.2.3", ">=1.2.3", True),
        ("1.2.2", ">=1.2.3", False),
        ("1.2.3", ">1.2.3", False),
        ("1.2.4", ">1.2.3", True),
        ("1.2.3", "<2.0.0", True),
        ("2.0.0", "<2.0.0", False),
        ("1.2.3", "<=1.2.3", True),
        ("1.2.3", "==1.2.3", True),
        ("1.2.4", "==1.2.3", False),
        ("1.9.9", "^1.2.3", True),
        ("2.0.0", "^1.2.3", False),
        ("1.2.9", "~1.2.3", True),
        ("1.3.0", "~1.2.3", False),
        ("v1.2.3", ">=1.2.3", True),  # 前缀 v 宽容
        ("1.2.3", ">=1.2.3-beta.1", False),  # 预发布后缀不支持 → 解析失败
        ("not-a-version", ">=1", False),
    ],
)
def test_satisfies(version, constraint, expected):
    assert satisfies(version, constraint) is expected


# ── 门禁 ──────────────────────────────────────────────


def test_evaluate_passes_without_declarations():
    plugins = {"a": _plugin("a"), "b": _plugin("b")}
    assert evaluate(plugins) == {}


def test_evaluate_missing_target():
    plugins = {"a": _plugin("a", deps={"base": ">=1"})}
    assert evaluate(plugins) == {"a": "未安装或已禁用 base"}


def test_evaluate_optional_missing_passes():
    plugins = {"a": _plugin("a", deps={"base": {"version": ">=1", "optional": True}})}
    assert evaluate(plugins) == {}


def test_evaluate_optional_but_version_mismatch_blocks():
    """optional 只豁免「缺失」，不豁免版本不满足（声明了版本就是代码依赖该版本）。"""
    plugins = {
        "a": _plugin("a", deps={"base": {"version": ">=2", "optional": True}}),
        "base": _plugin("base", "1.0.0"),
    }
    assert evaluate(plugins) == {"a": "前置 base 版本 v1.0.0 不满足 >=2"}


def test_evaluate_disabled_target():
    plugins = {"a": _plugin("a", deps={"base": ">=1"}), "base": _plugin("base")}
    assert evaluate(plugins, disabled={"base"}) == {"a": "前置 base 已禁用"}


def test_evaluate_blocked_target():
    plugins = {"a": _plugin("a", deps={"base": ">=1"}), "base": _plugin("base")}
    assert evaluate(plugins, blocked={"base"}) == {"a": "前置 base 被拦截"}


def test_evaluate_version_mismatch():
    plugins = {"a": _plugin("a", deps={"base": ">=2"}), "base": _plugin("base", "1.0.0")}
    assert evaluate(plugins) == {"a": "前置 base 版本 v1.0.0 不满足 >=2"}


def test_evaluate_two_node_cycle_blocks_both():
    plugins = {
        "a": _plugin("a", deps={"b": ">=1"}),
        "b": _plugin("b", deps={"a": ">=1"}),
    }
    reasons = evaluate(plugins)
    assert set(reasons) == {"a", "b"}
    assert all("循环依赖" in r for r in reasons.values())


def test_evaluate_self_cycle_ignored_because_normalize_drops_it():
    """自依赖在解析阶段就被丢弃，不会进环检测。"""
    plugins = {"a": _plugin("a", deps={"a": ">=1"})}
    assert evaluate(plugins) == {}


def test_evaluate_propagates_to_dependents():
    plugins = {
        "top": _plugin("top", deps={"mid": ">=1"}),
        "mid": _plugin("mid", deps={"base": ">=1"}),
    }
    reasons = evaluate(plugins)
    assert reasons["mid"] == "未安装或已禁用 base"
    assert reasons["top"] == "前置 mid 被拦截"


def test_evaluate_three_node_cycle():
    plugins = {
        "a": _plugin("a", deps={"b": ">=1"}),
        "b": _plugin("b", deps={"c": ">=1"}),
        "c": _plugin("c", deps={"a": ">=1"}),
    }
    reasons = evaluate(plugins)
    assert set(reasons) == {"a", "b", "c"}


# ── 拓扑序 ────────────────────────────────────────────


def test_topo_order_no_deps_keeps_input_order():
    names = ["zeta", "alpha", "mid"]
    assert topo_order(names, {}) == names


def test_topo_order_puts_dependency_first():
    names = ["a", "base"]
    assert topo_order(names, {"a": ["base"]}) == ["base", "a"]


def test_topo_order_stable_within_layer():
    names = ["c", "b", "a", "base"]
    out = topo_order(names, {"a": ["base"], "b": ["base"], "c": ["base"]})
    assert out[0] == "base"
    assert out[1:] == ["c", "b", "a"]  # 同层保持输入序


def test_topo_order_ignores_unknown_deps():
    assert topo_order(["a"], {"a": ["ghost"]}) == ["a"]


def test_topo_order_keeps_cyclic_nodes():
    out = topo_order(["a", "b"], {"a": ["b"], "b": ["a"]})
    assert sorted(out) == ["a", "b"]


# ── PluginInfo 集成 ───────────────────────────────────


def test_load_blocked_includes_plugin_deps_reason():
    info = PluginInfo(name="a", manifest={}, path=__import__("pathlib").Path("."))
    assert info.load_blocked is False
    info.plugin_deps_reason = "未安装或已禁用 base"
    assert info.load_blocked is True


def test_plugin_deps_reason_not_persisted_in_discovery_cache():
    """门禁结果不进发现缓存：依赖关系可能随安装/禁用变化，缓存里的判定会过期。"""
    from app.plugins.managers.plugin_manager import PluginManager

    info = PluginInfo(name="a", manifest={}, path=__import__("pathlib").Path("."))
    info.plugin_deps_reason = "未安装或已禁用 base"
    data = PluginManager._serialize_plugin_info(info)
    assert "plugin_deps_reason" not in data
    restored = PluginManager._plugin_info_from_cached(data)
    assert restored is not None
    assert restored.plugin_deps_reason == ""
