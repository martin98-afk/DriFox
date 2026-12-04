# -*- coding: utf-8 -*-
"""assistant_tools.py — create_assistant（欢迎卡片「新建助手」的落地通道）

欢迎卡片点「新建助手」会把向导提示词填进输入框，模型采访完用户后调用本工具
落盘：``<app_data>/assistant_hub/<id>/assistant.yaml`` + ``AGENTS.public.md``，
与助手中心「新建助手」完全同一条 create 路径，不手写 yaml。

约定：
- 名字唯一（重名直接拒绝，避免用户看到两个同名助手）；
- 人格必须是已注册 id（``none`` 表示不注入人格）；不传默认 ``build``；
- 新助手默认开记忆、关经验（与 Assistant 默认一致），要改在参数里显式给。
"""

import re
import sys
from typing import Any, Dict

from app.plugins.sdk import ToolResult

_MANAGER_MODULE_NAME = "assistant_hub_manager"
_GROUP = "助手管理"
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_MAX_NAME = 16


def _get_manager():
    """只读共享 manager（loader AST 安全网禁止工具写 sys.modules）。"""
    mod = sys.modules.get(_MANAGER_MODULE_NAME)
    if mod is None:
        return None
    return mod.AssistantManager.get_instance()


def _create_impl(tool_ctx, **kw):
    mgr = _get_manager()
    if mgr is None:
        return ToolResult(False, error="assistant_manager 不可用（插件未加载）")

    name = str(kw.get("name") or "").strip()
    if not name:
        return ToolResult(False, error="name 不能为空")
    if len(name) > _MAX_NAME:
        return ToolResult(False, error=f"name 太长（≤{_MAX_NAME} 字）")

    for a in mgr.list_assistants():
        if (a.name or "").strip() == name:
            return ToolResult(False, error=f"已存在同名助手：{name}")

    yuan = str(kw.get("yuan") or "build").strip() or "build"
    if yuan != "none":
        try:
            if mgr.persona_registry().get(yuan) is None:
                return ToolResult(
                    False,
                    error=f"人格不存在：{yuan}（可用 none 表示不注入人格，或先用 persona-creator 建人格）",
                )
        except Exception as e:
            return ToolResult(False, error=f"人格表读取失败：{e}")

    try:
        a = mgr.create(name, yuan=yuan)
    except Exception as e:
        return ToolResult(False, error=f"创建失败：{e}")

    desc = str(kw.get("description") or "").strip()
    if desc:
        a.public_description = desc[:80]
    color = str(kw.get("color") or "").strip()
    if _COLOR_RE.match(color):
        a.color = color
    if "memory_enabled" in kw:
        a.memory_enabled = bool(kw.get("memory_enabled"))
    if "experience_enabled" in kw:
        a.experience_enabled = bool(kw.get("experience_enabled"))
    try:
        mgr.update(a)
    except Exception as e:
        return ToolResult(False, error=f"元数据写入失败：{e}")

    try:
        root = getattr(mgr, "root", None)
        root_txt = str(root() if callable(root) else root)
    except Exception:
        root_txt = "?"

    return ToolResult(
        True,
        content=(
            f"已创建助手：{a.name}（id={a.id}，人格={a.yuan}，"
            f"记忆={'开' if a.memory_enabled else '关'}，经验={'开' if a.experience_enabled else '关'}）。\n"
            f"目录：{root_txt}/{a.id}\n"
            "欢迎卡片与助手中心需要重新打开（或切换页签）才会列出新助手；"
            "把它设为主助手要在助手中心操作。"
        ),
    )


_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "create_assistant",
        "description": (
            "新建一个助手（人格 + 私域记忆的封装）。用户要「新建助手 / 加一个助手 / 做一个新人设」"
            "且已问清名字、人格取向、用途后调用。不要猜：名字与人格没确认就问。"
            "创建后助手会立刻落盘，但已打开的欢迎卡片与助手中心需要重开才刷新。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": f"助手名（中文 2~{_MAX_NAME} 字，唯一）"},
                "yuan": {
                    "type": "string",
                    "description": "人格 id（build / hanako / ming / viper / none）；none = 不注入人格。默认 build",
                },
                "description": {"type": "string", "description": "对外简介，一句话（≤80 字）"},
                "color": {"type": "string", "description": "主色，十六进制如 #7C3AED（可选）"},
                "memory_enabled": {"type": "boolean", "description": "是否启用记忆，默认 true"},
                "experience_enabled": {"type": "boolean", "description": "是否启用经验，默认 false"},
            },
            "required": ["name"],
        },
    },
}


def register(registry):
    """工具插件化注册入口（PluginToolLoader 调用）"""
    registry.register(
        "create_assistant",
        _CREATE_SCHEMA,
        impl=_create_impl,
        danger="safe",
        icon="add",
        cn_name="新建助手",
        group=_GROUP,
        description="新建一个助手（写 assistant_hub 配置目录）",
        aliases=["新建助手", "创建助手"],
    )
