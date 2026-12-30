"""通过工具能力池请求本会话的原生 Qt 预览。"""

import json

from drifox_zero.sdk import ToolResult, make_summarize_from_preview


def _preview(tool_ctx, *, target="frontend", image=True):
    pool = tool_ctx.get("capabilities")
    key = "service.qt_frontend:live_preview" if pool and "service.qt_frontend:live_preview" in pool else "service.backend_host:live_preview"
    if pool is None or key not in pool:
        return ToolResult(False, error="当前进程未提供或未授权 Qt 预览")
    try:
        report, png = pool[key](
            session=tool_ctx.get("session_id") or "", target=target, image=image
        )
    except (ValueError, PermissionError, TimeoutError, RuntimeError, ConnectionError) as exc:
        return ToolResult(False, error=str(exc))
    return ToolResult(True, content=json.dumps(report, ensure_ascii=False), data=report, image_data=png)


def _title(args):
    return f"预览 Qt · {args.get('target', 'frontend')}"


def _rebuild(tool_ctx, *, target, generation, frontend_generation):
    pool = tool_ctx.get("capabilities")
    key = "service.qt_frontend:live_rebuild" if pool and "service.qt_frontend:live_rebuild" in pool else "service.backend_host:live_rebuild"
    if pool is None or key not in pool:
        return ToolResult(False, error="当前进程未提供或未授权 Qt 重建")
    try:
        report = pool[key](
            session=tool_ctx.get("session_id") or "",
            target=target,
            generation=generation,
            frontend_generation=frontend_generation,
        )
    except (ValueError, PermissionError, TimeoutError, RuntimeError, ConnectionError) as exc:
        return ToolResult(False, error=str(exc))
    except Exception as exc:
        return ToolResult(False, error=f"Qt 重建未完成（{type(exc).__name__}）")
    return ToolResult(True, content=json.dumps(report, ensure_ascii=False), data=report)


def _rebuild_title(args):
    return f"重建 Qt · {args.get('target', '')}"


def register(registry):
    schema = {
        "type": "function",
        "function": {
            "name": "qt_preview",
            "description": (
                "在当前 DriFox 窗口验证 Qt 热更新。frontend 仅返回版本、目标和状态。"
                "指定可见控件可返回 PNG，含控件显示的数据（如余额）。不读取对话、草稿或整个屏幕。"
                "revision 对照已发布源码和磁盘指纹，pending 表示尚未生效。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "先查 frontend，从 targets 中选择控件，包括热新增的按钮和标签",
                    },
                    "image": {"type": "boolean", "description": "可见控件默认返回局部图像。只核验版本时传 false"},
                },
                "additionalProperties": False,
            },
        },
    }
    registry.register(
        "qt_preview",
        schema,
        impl=_preview,
        danger="dangerous",
        icon="工具",
        cn_name="Qt 实时预览",
        group="插件诊断",
        description="预览当前会话的指定 Qt 控件和热更新版本",
        metadata={"legacy_services": ()},
        render_mode="inline",
        preview=_title,
        summarize=make_summarize_from_preview(_title),
    )
    rebuild_schema = {
        "type": "function",
        "function": {
            "name": "qt_rebuild",
            "description": (
                "在当前 DriFox 进程重建原生 Qt 视图树或单个可重建控件。先调用 qt_preview 核对版本。"
                "只使用已发布代码，保留活动会话和后台任务。失败后重新预览，勿重复提交旧版本。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": ["frontend", "context_usage_ring", "coding_plan_ring", "balance_display", "effort_btn"],
                    },
                    "generation": {"type": "integer", "minimum": 0, "description": "预览中的 revision.generation"},
                    "frontend_generation": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "预览中的 frontend_generation",
                    },
                },
                "required": ["target", "generation", "frontend_generation"],
                "additionalProperties": False,
            },
        },
    }
    registry.register(
        "qt_rebuild",
        rebuild_schema,
        impl=_rebuild,
        danger="dangerous",
        icon="工具",
        cn_name="Qt 前端重建",
        group="插件诊断",
        description="重建原生 Qt 前端或指定控件",
        metadata={"legacy_services": ()},
        render_mode="inline",
        preview=_rebuild_title,
        summarize=make_summarize_from_preview(_rebuild_title),
    )
