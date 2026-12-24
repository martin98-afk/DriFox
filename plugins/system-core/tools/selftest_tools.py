"""固定场景的 DriFox 后台自测工具，仅在源码版宿主注册。"""

import json
import os
import sys
import threading

from app.plugins.sdk import ToolResult


def _selftest_impl(tool_ctx, action="run", case="all", **kwargs):
    from tools.ui_selftest import request

    # 同步工具通常在工作线程中执行，主线程直接调用时避免阻塞事件循环。
    if action == "run" and threading.current_thread() is threading.main_thread():
        action = "start"
    try:
        result = request(action, case)
    except (ValueError, OSError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))
    artifacts = []
    if report := result.get("report"):
        artifacts.append({"path": report, "description": result["summary"]})
    # 已执行的测试即使有失败，也保留每项诊断和报告给模型。
    return ToolResult(True, content=json.dumps(result, ensure_ascii=False), data=result, artifacts=artifacts)


def register(registry):
    if getattr(sys, "frozen", False) or os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
        return
    try:
        from tools.ui_selftest import CASES
    except ImportError:
        return
    description = (
        "在独立离屏窗口自测 DriFox 源码版，使用临时数据。默认 run 一次返回结果、截图文件名和报告路径，"
        "start 异步运行，status 查进度，stop 停止。以返回的 status 判断测试是否通过。"
    )
    schema = {
        "type": "function",
        "function": {
            "name": "ui_selftest",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["run", "start", "status", "stop"]},
                    "case": {
                        "type": "string",
                        "enum": ["all", *CASES],
                        "description": "默认 all 全部运行。" + "，".join(f"{k} {v[0]}" for k, v in CASES.items()),
                    },
                },
                "additionalProperties": False,
            },
        },
    }
    registry.register(
        "ui_selftest",
        schema,
        impl=_selftest_impl,
        danger="dangerous",
        icon="shell",
        cn_name="后台自测",
        group="开发工具",
        description="离屏验证 DriFox 常用操作并生成报告",
    )
