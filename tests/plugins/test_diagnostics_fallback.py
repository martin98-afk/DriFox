# -*- coding: utf-8 -*-
"""system-diagnostics 工具回归：get_diagnostics 退役后 lsp 必须承接命令行兜底。

get_diagnostics 已从工具表移除，其 CLI 检查能力（pyright/mypy/flake8/tsc/eslint/
shellcheck）并入 ``lsp(operation="diagnostics")``：无 LSP 服务器时回退。
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
TOOL_FILE = ROOT / "plugins" / "system-diagnostics" / "tools" / "diagnostics_tools.py"


@pytest.fixture(scope="module")
def tool_mod():
    from plugins.tool_backend.loaders.plugin_tool_loader import _load_module

    mod = _load_module("system-diagnostics", TOOL_FILE, "system")
    assert mod is not None, "诊断工具模块加载失败"
    return mod


class _NoServerLsp:
    """无 LSP 服务器时的服务桩：返回 get_diagnostics 退役前的同款错误"""

    def __init__(self):
        self.calls = []

    def lsp(self, **kwargs):
        from plugins.tool_backend.toolkit.result import ToolResult

        self.calls.append(kwargs)
        return ToolResult(False, error="无 LSP 服务器支持 .py 文件。已注册 0 个服务器。")


def test_lsp_diagnostics_falls_back_to_cli(tool_mod, monkeypatch):
    seen = []
    monkeypatch.setattr(
        tool_mod, "_get_diagnostics_impl", lambda ctx, **kw: seen.append(kw) or "fallback"
    )
    service = _NoServerLsp()
    out = tool_mod._lsp_impl(
        {"services": {"lsp": service}, "workdir": "."}, path="a.py", operation="diagnostics"
    )
    assert out == "fallback"
    assert seen == [{"path": "a.py", "language": None}]


def test_lsp_other_operations_do_not_fall_back(tool_mod, monkeypatch):
    monkeypatch.setattr(
        tool_mod, "_get_diagnostics_impl", lambda ctx, **kw: pytest.fail("不应触发 CLI 兜底")
    )
    service = _NoServerLsp()
    out = tool_mod._lsp_impl(
        {"services": {"lsp": service}, "workdir": "."}, path="a.py", operation="hover", line=1, column=1
    )
    assert out.success is False
    assert "无 LSP 服务器" in out.error


def test_only_lsp_registered(tool_mod):
    """注册面只剩 lsp，get_diagnostics 不得回魂"""
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    class _Reg:
        def __init__(self):
            self.names = []

        def register(self, name, *args, **kwargs):
            self.names.append(name)

    reg = _Reg()
    tool_mod.register(reg)
    assert reg.names == ["lsp"]
