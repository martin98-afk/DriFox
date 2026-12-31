"""MCP 工具提供者。只调用当前绑定的服务端目标。"""

from loguru import logger
from ..toolkit import ToolResult


def call_mcp(resources, tool_name, args, expected=None):
    try:
        # [bc697c93 补防] 必须走 property 守卫：未配置 MCP 时返回 None；
        # 裸 ._mcp_manager 绕过守卫恒 None 且不触发 AttributeError 分支，
        # 下方 is_connected 直接抛 AttributeError（LLM 幻觉 mcp__ 前缀名必进此链）
        mcp_manager = resources._builtin_tools.mcp_manager
    except AttributeError:
        logger.error("[MCP] _mcp_manager not accessible")
        return ToolResult(False, error="MCP 管理器不可用")

    if not mcp_manager:
        return ToolResult(False, error="MCP 未连接，请先配置并启用 MCP 连接器")
    if not mcp_manager.is_connected:
        return ToolResult(False, error="MCP 未连接。请用 mcp_manage 的 list 查看配置，再用 enable 请求启动目标服务器。")

    try:
        options = {"expected": expected} if expected is not None else {}
        result = mcp_manager.call_tool_sync(tool_name, args, **options)
    except TimeoutError as e:
        logger.error(f"[MCP] MCP tool '{tool_name}' timeout: {e}")
        err_result = ToolResult(False, error="MCP 工具调用超时，请稍后重试")

        return err_result
    except Exception as exc:
        logger.error(f"[MCP] {tool_name} 调用失败: {exc}")
        return ToolResult(False, error=f"MCP 工具执行异常: {exc}")
    return result
