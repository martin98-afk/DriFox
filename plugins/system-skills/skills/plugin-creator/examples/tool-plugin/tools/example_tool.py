"""最小工具示例。纯文本计算，不启动外部进程，不向预览或日志输出原文。"""

from app.plugins.sdk import ToolResult, make_summarize_from_preview


def _count(text: str) -> ToolResult:
    return ToolResult(True, content=f"字符数 {len(text)}，行数 {len(text.splitlines())}")


def _preview(args: dict) -> str:
    return f"统计文本（{len(str(args.get('text', '')))} 字符）"


def _result_view(ctx):
    if not ctx["success"]:
        return None
    return {"version": 1, "items": [{"kind": "text", "text": ctx["result"]}]}


def register(registry):
    name = "example_text_stats"
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": "统计给定文本的 Unicode 字符数和行数，无需文件路径。",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "需要统计的文本"}},
                "required": ["text"],
            },
        },
    }
    registry.register(
        name,
        schema,
        impl=_count,
        danger="safe",
        cn_name="文本统计",
        group="文本处理",
        description="统计字符数与行数",
        aliases=["ExampleTextStats"],
        preview=_preview,
        summarize=make_summarize_from_preview(_preview),
        result_view=_result_view,
        metadata={"ptc_parallel": True},
    )
