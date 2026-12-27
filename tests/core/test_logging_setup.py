# -*- coding: utf-8 -*-
"""logging_setup 路由逻辑测试。

路由规则在进程内验证；异常日志落盘在独立进程中验证。
"""

from plugins.foundation.infra.logging_setup import LOG_ROUTES, _match_prefix, make_module_filter


def test_match_prefix_exact():
    """前缀本身精确命中。"""
    assert _match_prefix("plugins.integrations.gateway", ("plugins.integrations.gateway",))


def test_match_prefix_submodule():
    """子模块按路径段命中；尾下划线字面前缀（插件网关模块名）同样生效。"""
    assert _match_prefix("plugins.integrations.gateway.manager", ("plugins.integrations.gateway",))
    assert _match_prefix("system_im_core.manager", ("system_im_",))


def test_match_prefix_no_substring_false_positive():
    """子串不误命中：gateway_service 不是 gateway 子模块。"""
    assert not _match_prefix("system_im_service", ("plugins.conversation_engine.core.gateway",))


def test_match_prefix_multiple_prefixes():
    """任一前缀命中即通过。"""
    assert _match_prefix("plugins.tool_runtime.lsp.client", ("plugins.tool_runtime.team", "plugins.tool_runtime.lsp"))


def test_route_filter_include_exclude():
    """tools.log 命中 plugins.tool_runtime.toolkit 但排除 plugins.tool_runtime.toolkit.mcp_tools。"""
    f = make_module_filter(("plugins.tool_runtime.toolkit",), ("plugins.tool_runtime.toolkit.mcp_tools",))
    assert f({"name": "plugins.tool_runtime.toolkit.registry"})
    assert not f({"name": "plugins.tool_runtime.toolkit.mcp_tools"})


def test_route_filter_exclude_wins_over_include():
    """排除优先于包含：排除前缀同时出现在包含列表时仍被拒绝。"""
    f = make_module_filter(("plugins.tool_runtime.toolkit", "plugins.tool_runtime.toolkit.mcp_tools"), ("plugins.tool_runtime.toolkit.mcp_tools",))
    assert not f({"name": "plugins.tool_runtime.toolkit.mcp_tools"})


def test_mcp_prefix_excluded_from_tools():
    """mcp.log 的包含前缀必须被 tools.log 排除，保证二者互斥。"""
    mcp_includes = set()
    tools_excludes = set()
    for file_name, include, exclude in LOG_ROUTES:
        if file_name == "mcp.log":
            mcp_includes.update(include)
        elif file_name == "tools.log":
            tools_excludes.update(exclude)
    assert mcp_includes <= tools_excludes


def test_routes_structure_valid():
    """路由表结构有效性：文件名合法、包含前缀非空。"""
    file_names = set()
    for file_name, include, _exclude in LOG_ROUTES:
        assert file_name.endswith(".log")
        assert include, f"{file_name} 的包含前缀不能为空"
        file_names.add(file_name)
    assert "all.log" not in file_names, "all.log 是兜底 sink，不应出现在路由表中"


def test_key_modules_routed():
    """关键子系统模块均应命中对应分文件。"""
    expectations = {
        "plugins.conversation_engine.core.conversation.backend": "llm.log",
        "system_im_core.manager": "gateway.log",
        "plugins.tool_runtime.toolkit.mcp_tools": "mcp.log",
        "plugins.tool_runtime.lsp.lsp_client": "lsp.log",
        "plugins.tool_runtime.execution.tool_executor": "tools.log",
        "plugins.system-core.tools.terminal_tools": "plugins.log",
        "plugins.qt_frontend.main_widget": "ui.log",
        "plugins.tool_runtime.team.team_manager": "team.log",
        "plugins.session_storage.store.session_store": "store.log",
    }
    for module_name, expected_file in expectations.items():
        routed = [
            file_name
            for file_name, include, exclude in LOG_ROUTES
            if make_module_filter(include, exclude)({"name": module_name})
        ]
        assert expected_file in routed, f"{module_name} 未命中 {expected_file}（实际: {routed}）"


def test_match_prefix_underscore_literal():
    """尾下划线前缀字面匹配：插件运行时模块名（下划线拼接）可被路由。"""
    assert _match_prefix(
        "drifox_rt_gateways_gateway-feishu_feishu", ("drifox_rt_gateways_",)
    )
    # 不带尾下划线的普通前缀仍按点号分段，不误吞同前缀兄弟模块
    assert not _match_prefix("app.gateway_manager", ("plugins.integrations.gateway",))


def test_plugin_gateway_modules_routed_to_gateway_log():
    """插件网关组件日志须落 gateway.log（否则平台启动/消息日志只在 all.log）。"""
    routed = [
        file_name
        for file_name, include, exclude in LOG_ROUTES
        if make_module_filter(include, exclude)(
            {"name": "drifox_rt_gateways_gateway-wechat_wechat"}
        )
    ]
    assert "gateway.log" in routed


def _log_error_with_private_config(config):
    from loguru import logger

    try:
        int(config["model"])
    except ValueError:
        logger.exception("model configuration error")


def test_exception_files_omit_frame_locals(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    marker = "synthetic-private-setting-123"
    code = """
import runpy, sys
from pathlib import Path
from loguru import logger
from plugins.foundation.infra.logging_setup import setup_logging
logger.remove()
setup_logging(Path(sys.argv[1]))
runpy.run_path(sys.argv[2])["_log_error_with_private_config"]({"model": "test", "private": sys.argv[3]})
logger.complete()
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path), str(Path(__file__).resolve()), marker], check=True)
    output = (tmp_path / "all.log").read_text("utf8")
    assert "model configuration error" in output and "ValueError" in output
    assert marker not in output
