# -*- coding: utf-8 -*-
"""设置页与能力管理页共用的 Hook 事件名称、顺序及命令预览。"""

from ....dependencies import hook_events

HOOK_EVENT_ORDER = hook_events.HOOK_EVENT_ORDER

# 事件中文描述（用于 UI 标题显示）
HOOK_EVENT_DISPLAY_NAMES = {
    "BuildSystemPrompt": "构建系统提示词",
    "SessionStart": "会话启动",
    "PreUserMessage": "用户消息处理前",
    "UserPromptSubmit": "用户提交提问",
    "PostUserMessage": "用户消息处理后",
    "PreAssistantMessage": "助手回复前",
    "PostAssistantMessage": "助手回复后",
    "PreToolUse": "工具调用前",
    "PostToolUse": "工具调用后",
    "Stop": "停止流式输出",
    "PluginChanged": "插件变更",
}


def hook_effective_command(hook_data: dict) -> str:
    """取对应类型的预览字段，兼容仅有 command 的旧配置。"""
    t = hook_data.get("type", "command")
    if t == "python":
        return hook_data.get("function", "") or hook_data.get("command", "") or ""
    if t == "http":
        return hook_data.get("url", "") or hook_data.get("command", "") or ""
    if t == "prompt":
        return hook_data.get("prompt", "") or hook_data.get("command", "") or ""
    return hook_data.get("command", "") or ""
