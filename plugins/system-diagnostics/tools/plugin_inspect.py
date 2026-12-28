"""面向模型的只读插件自检。常规检查只读宿主元数据，显式请求时附加 Fox 汇总。"""

import json
from collections.abc import Mapping

from drifox_zero.sdk import ToolResult, make_summarize_from_preview

if not callable(ToolResult) or not callable(make_summarize_from_preview):
    raise ImportError("宿主缺少工具结果契约")

_INSPECT = "service.extension_host:inspect"
_SCHEMA = {
    "type": "function",
    "function": {
        "name": "plugin_inspect",
        "description": (
            "只读排查当前 DriFox 进程的插件运行状态、能力池与依赖。"
            "overview 查插件，issues_only=true 查装卸异常、等待及失败绑定；"
            "detail 查组件、已取池的工具入口 active_tool_entries、热更新回执 reload、缺失服务 missing、上下游、占用和耗时。"
            "capabilities 按关键词查能力 ID、提供者、入口、风险与注册情况，指定 plugin 可对照声明。"
            "impact 在重载前查当前注入链上的直接及间接使用者，按 surface 和完整能力 ID 筛选。只覆盖活跃绑定。"
            "已注册不等于获授权。历史统计不代表当前故障。常规检查只读宿主元数据。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["overview", "detail", "capabilities", "impact"]},
                "plugin": {"type": "string", "description": "插件标识名，detail 和 impact 必填"},
                "query": {"type": "string", "description": "impact 精确匹配能力 ID，其他查询可用关键词"},
                "surface": {"type": "string", "enum": ["tool", "ui", "runtime"]},
                "include_runtime": {"type": "boolean", "description": "仅查询 fox-runtime 详情时，读取其只读运行汇总"},
                "issues_only": {"type": "boolean", "description": "overview 仅列当前需关注的插件"},
                "page": {"type": "integer", "minimum": 1, "description": "默认 1，has_more 为真时翻页"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页每组条数，默认 20"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def _runtime_info(pool):
    """服务换代时仍可使用宿主自检。只列协议和本次加载后的汇总。"""
    info = {}
    try:
        # 服务发布于 UI 入口。跨入口沿用当前插件声明、作用域和撤销检查。
        key = "service.fox-runtime:describe"
        if key not in pool and hasattr(pool, "declared"):
            from drifox_zero.sdk import pool_for

            allowed = pool.declared() or set()
            ui = pool_for("system-diagnostics", surface="ui") if callable(pool_for) else None
            if not isinstance(ui, Mapping):
                return info
            pool = {cid: ui[cid] for cid in (key, "service.fox-runtime:totals") if cid in allowed and cid in ui}
        if key in pool and (desc := pool[key]()):
            info.update({k: desc[k] for k in ("version", "read_only", "sections", "bound_hooks")})
        key = "service.fox-runtime:totals"
        if key in pool and (totals := pool[key]()):
            info["since_load"] = {k: v for k, v in totals.items() if type(v) is int}
    except Exception:
        pass
    return info


def _impl(tool_ctx, **kwargs):
    pool = (tool_ctx or {}).get("capabilities")
    if pool is None or _INSPECT not in pool:
        reason = pool.status(_INSPECT) if pool is not None and hasattr(pool, "status") else "missing_pool"
        return ToolResult(False, error=f"当前入口无法查询插件（{reason}），请核对宿主服务与诊断工具的授权。")
    try:
        include_runtime = kwargs.pop("include_runtime", False)
        report = pool[_INSPECT](**kwargs)
        if include_runtime is True and kwargs.get("action") == "detail" and kwargs.get("plugin") == "fox-runtime":
            if runtime := _runtime_info(pool):
                report = dict(report, runtime=runtime)
        content = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
    except ValueError as exc:
        return ToolResult(False, error=str(exc))
    except TypeError:
        return ToolResult(False, error="检查参数无效，请按 plugin_inspect 定义传参。")
    except Exception as exc:
        return ToolResult(False, error=f"插件检查不可用（{type(exc).__name__}），请核对宿主和授权状态。")
    return ToolResult(True, content=content, data=report)


def _preview(args):
    if args.get("action") == "impact":
        return f"检查插件 {args.get('plugin') or ''} 的重载影响"
    if args.get("action") == "capabilities":
        return "查询插件能力池"
    return f"检查插件 {args.get('plugin') or '运行状态'}"


def register(registry):
    registry.register(
        "plugin_inspect",
        _SCHEMA,
        impl=_impl,
        danger="safe",
        icon="工具",
        cn_name="插件自检",
        group="插件诊断",
        description="查询插件运行状态、能力池、依赖、资源和异常",
        metadata={"legacy_services": ()},
        render_mode="inline",
        preview=_preview,
        summarize=make_summarize_from_preview(_preview),
    )
