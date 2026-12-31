# -*- coding: utf-8 -*-
"""sdk 稳定性契约 + 符号可解析性。

两条：
1. 每个收录符号都必须真能 import 到（防止 _SYMBOLS 里的模块路径写错，
   而那要到插件运行时才炸）
2. 稳定面（_STABLE）必须是 _SYMBOLS 的子集，且常用契约在稳定面内
"""

from __future__ import annotations


import pytest

MUST_BE_STABLE = (
    "ToolResult",
    "PARAM_SCHEMA",
    "estimate_tokens",
    "Colors",
    "get_app_data_dir",
    "tool_registry_api",
    "caps_for",
    "pool_for",
    "html_escape",
    "cfg_int",
    "classify_command",
    "create_agent_manager",
    "GitWorktreeDetector",
    "WorktreeInfo",
    "replay_theme_qss",
)


def test_all_symbols_resolvable():
    """_SYMBOLS 里每个符号都能 import 到（路径/符号名没写错）。"""
    from drifox_zero import sdk

    missing = []
    for name in sdk._SYMBOLS:
        try:
            getattr(sdk, name)
        except Exception as e:  # noqa: BLE001
            missing.append(f"{name}: {e}")
    assert not missing, f"sdk 符号无法解析: {missing}"


def test_stable_is_subset_of_symbols():
    from drifox_zero import sdk

    extra = set(sdk._STABLE) - set(sdk._SYMBOLS)
    assert not extra, f"_STABLE 含未收录符号: {sorted(extra)}"


@pytest.mark.parametrize("name", MUST_BE_STABLE)
def test_core_contracts_are_stable(name):
    from drifox_zero import sdk

    assert sdk.sdk_stability(name) == "stable", f"{name} 应在稳定面（插件长期依赖它）"


def test_unknown_symbol_reports_unknown():
    from drifox_zero import sdk

    assert sdk.sdk_stability("definitely_not_a_symbol") == "unknown"


def test_getattr_raises_for_unknown():
    from drifox_zero import sdk

    with pytest.raises(AttributeError):
        sdk.definitely_not_a_symbol


def test_worker_owned_team_manager_is_not_exported_as_a_local_class():
    """团队由 Worker 服务持有，SDK 不应复活无授权、可本地实例化的旧类型。"""
    from drifox_zero import sdk
    from drifox_zero.application import _resolve

    assert "TeamManager" not in sdk.__all__
    assert sdk.sdk_stability("TeamManager") == "unknown"
    with pytest.raises(AttributeError):
        getattr(sdk, "TeamManager")
    # 防止以后只从 SDK 索引删名、却把可裸访问的内部类重新加进接口。
    team_members = _resolve("service.tool_service:team_members")
    with pytest.raises(KeyError):
        team_members("TeamManager")
    assert callable(team_members("member_label"))
