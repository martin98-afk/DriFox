"""仅执行插件自己声明的设置动作，轮询中禁止切换注册项。"""

from copy import deepcopy
import inspect
import re
from typing import Any, Dict, Optional

from ..dependencies import config_schemas
from ..toolkit.registry import ToolRegistry
from ..toolkit.result import ToolResult


def _resolve_templates(value: Any, last_data: Dict[str, Any]) -> Any:
    """字符串值中 {data.<key>} 占位符 → 上次结果 data 字段值；未命中保留原样"""
    if not isinstance(value, str) or "{" not in value:
        return value

    def _sub(m: "re.Match") -> str:
        path = m.group(1)
        if path.startswith("data.") and path[5:] in last_data:
            return str(last_data[path[5:]])
        return m.group(0)

    return re.sub(r"\{([a-zA-Z0-9_.]+)\}", _sub, value)


def _match_stop(stop_when: Dict[str, Any], result) -> Optional[str]:
    """终止条件命中检查：路径 data.<key> / error；返回命中描述或 None"""
    rd = getattr(result, "data", None) or {}
    for path, hits in (stop_when or {}).items():
        hit_set = {str(h) for h in hits}
        if path == "error":
            if not result.success and result.error:
                return f"error={result.error[:120]}"
        elif path.startswith("data.") and path[5:] in rd:
            if str(rd[path[5:]]) in hit_set:
                return f"{path}={rd[path[5:]]}"
    return None


def run(plugin, spec, cancelled, emit):
    schema = config_schemas.get(plugin)
    if not schema:
        return "error", "插件没有声明设置动作"
    declared = next((f.action for f in schema.fields if f.type == "action" and f.action == spec), None)
    if declared is None:
        return "error", "插件设置动作未声明或已更改"
    spec = deepcopy(declared)
    registry = ToolRegistry.get_instance()
    entry = registry.get(spec.tool)
    if not entry or entry.source != f"plugin:{plugin}" or not callable(entry.impl):
        return "error", "未找到本插件声明的工具"
    try:
        has_ctx = "tool_ctx" in inspect.signature(entry.impl).parameters
    except TypeError, ValueError:
        has_ctx = True

    def invoke(kwargs):
        if cancelled.is_set() or registry.get(spec.tool) is not entry or config_schemas.get(plugin) is not schema:
            raise RuntimeError("设置动作已取消或插件已更新")
        ctx = {"workdir": "", "session_id": "", "call_id": "", "env": {}, "services": {}}
        value = entry.impl(tool_ctx=ctx, **kwargs) if has_ctx else entry.impl(**kwargs)
        return value if isinstance(value, ToolResult) else ToolResult(True, content=str(value))

    poll = spec.poll
    result = invoke(spec.args)
    emit(result)
    if not result.success:
        return ("error", str(result.error or "调用失败"))
    last_data = result.data or {}

    if poll is None:
        return ("done", "执行完成")

    for _ in range(poll.max_rounds):
        if cancelled.is_set():
            return ("stopped", "已取消")
        cancelled.wait(poll.interval_ms / 1000.0)
        if cancelled.is_set():
            return ("stopped", "已取消")

        kwargs = {k: _resolve_templates(v, last_data) for k, v in (poll.args or {}).items()}
        result = invoke(kwargs)
        emit(result)
        last_data = result.data or last_data if result.success else last_data

        hit = _match_stop(poll.stop_when, result)
        if hit:
            return (
                "done" if result.success else "error",
                f"终止: {hit}" + ("" if result.success else f" | {str(result.error or '')[:120]}"),
            )
        # 未命中终止条件：单轮失败（网络抖动/长轮询超时）不终止，继续下一轮；
        # 仅连续失败达 max_rounds 才止，保证扫码确认这类长等待不丢

    return ("stopped", f"达最大轮次 {poll.max_rounds}")
