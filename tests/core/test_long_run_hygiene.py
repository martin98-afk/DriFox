# -*- coding: utf-8 -*-
"""长跑小项 #40 回归：日志 retention / 删除配置残留轮询 / 懒态盲区。

三件各自可验：
1. logging_setup.py 的 all.log / mem_diag.log 两路 sink 带 retention="7 days"
   （对齐分系统日志；目录总量判定线 ≤50MB，dev 基线 13.7MB）
2. provider_setting_card._remove_provider 经后端删除命令调用 UsageService.invalidate
   （_active_plan_keys/_active_balance_keys 残留轮询退出）
3. 能力管理热重载不访问未构造的 Hooks 和 MCP 控件
"""
import ast
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _read(rel: str) -> str:
    return (_REPO_ROOT / rel).read_text(encoding="utf-8-sig")


def test_log_retention_on_all_and_mem_diag():
    """条 1：两路 sink 配置 retention=7 days（AST 精确取 _add_sink 调用 kwargs）"""
    tree = ast.parse(_read("plugins/foundation/infra/logging_setup.py"))
    found = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_add_sink"):
            continue
        if node.args and isinstance(node.args[0], ast.Constant):
            name = node.args[0].value
            if name in ("all.log", "mem_diag.log"):
                kws = {kw.arg: (kw.value.value if isinstance(kw.value, ast.Constant) else None) for kw in node.keywords}
                found[name] = kws
    assert set(found) == {"all.log", "mem_diag.log"}, "两路 sink 必须都在 AST 中"
    for name, kws in found.items():
        assert kws.get("retention") == "7 days", f"{name} 缺 retention=7 days（长跑无界累积）"
        assert kws.get("rotation") == "10 MB", f"{name} 轮转口径不变"


def test_log_retention_judgement_line_comment():
    """条 1：判定线注释在案（≤50MB / dev 13.7MB）"""
    src = _read("plugins/foundation/infra/logging_setup.py")
    assert "≤50MB" in src and "13.7MB" in src, "目录总量判定线与 dev 基线注释缺失"


def test_remove_provider_invalidates_usage_service():
    """条 2：删除命令必须从 Qt 经业务域触发 UsageService 的失效清理。"""
    def method_calls(path, name):
        tree = ast.parse(_read(path))
        method = next((node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name), None)
        assert method is not None, f"{name} 未找到"
        return {ast.unparse(node.func) for node in ast.walk(method) if isinstance(node, ast.Call)}

    ui = method_calls("plugins/qt_frontend/widgets/cards/settings/provider_setting_card.py", "_remove_provider")
    assert "editor_settings.remove_provider_v1" in ui
    backend = method_calls("plugins/model_backend/core/modelmeta/editor_settings.py", "remove_provider_v1")
    assert "removed_provider.cleanup_removed" in backend
    cleanup = method_calls("plugins/foundation/services/provider_usage.py", "cleanup_removed")
    assert "invalidate" in cleanup, "删除配置后必须失效 UsageService 活跃轮询 key（残留轮询）"
    invalidate = method_calls("plugins/foundation/services/provider_usage.py", "invalidate")
    assert "UsageService.get_instance().invalidate" in invalidate


def test_usage_invalidate_clears_active_keys():
    """条 2 行为：invalidate(config_id) 清 _active_plan_keys/_active_balance_keys"""
    pytest.importorskip("PyQt5.QtCore")
    from plugins.foundation.infra.usage_service import UsageService

    svc = UsageService.__new__(UsageService)
    svc._plan_cache = {("p", "cfg-1"): (0.0, None)}
    svc._balance_cache = {("p", "cfg-1"): (0.0, None)}
    svc._configs = {"cfg-1": {}}
    svc._active_plan_keys = {("p", "cfg-1"), ("p", "cfg-2")}
    svc._active_balance_keys = {("p", "cfg-1")}
    svc.invalidate("cfg-1")
    assert svc._active_plan_keys == {("p", "cfg-2")}, "被删配置必须从活跃轮询退出"
    assert svc._active_balance_keys == set()
    assert "cfg-1" not in svc._configs


@pytest.mark.parametrize("visible", [False, True])
def test_hot_reload_respects_lazy_capability_pages(visible):
    """Hooks / MCP 属于能力管理插件。后台变更不提前构建列表，只调度当前可见页。"""
    from importlib import import_module
    from types import SimpleNamespace
    from unittest.mock import Mock

    page = import_module("plugins.capability-manager.ui.page").CapabilityPage
    host = SimpleNamespace(
        _suppress_plugin_changed=False,
        _skills_cache=object(),
        isVisible=lambda: visible,
        _reload=Mock(),
        call_js=Mock(),
    )
    # 不给替身添列表控件，热更新如果意外提前访问它们，用例必须失败。
    for event in ("hooks", "mcp"):
        host._reload.reset_mock()
        host._skills_cache = object()
        page.changed(host, {event: "enabled"})
        assert host._skills_cache is None
        if visible:
            host._reload.start.assert_called_once_with()
        else:
            host._reload.start.assert_not_called()
    page.refresh(host)
    if not visible:
        # 隐藏期间可能已有排队的刷新，应该只作废缓存。再次显示时补刷一次。
        host.call_js.assert_not_called()
        host.isVisible = lambda: True
        page.refresh(host)
    host.call_js.assert_called_once_with("refreshCapabilities")
    assert not hasattr(host, "hookListCard") and not hasattr(host, "mcpListCard")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
