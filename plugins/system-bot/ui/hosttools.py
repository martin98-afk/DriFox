"""只接入可脱离编码窗口运行的宿主工具。每次审批后重新核对注册项和权限。"""

from __future__ import annotations

import json
from pathlib import Path

from app.core.tools.tool_permission_controller import resolve_tool_off_policy
from app.tools import get_builtin_tools_schema
from app.tools.registry import ToolRegistry
from app.utils.config import Settings

from . import skills
from .model import ToolFailure

SOURCES = {
    "plugin:system-interact": {"skill"},
    "plugin:system-core": {"list", "read", "glob", "grep", "scan_repo", "write", "edit", "multi_edit", "bash"},
    "plugin:system-web": {"websearch", "webfetch"},
}


def permitted(name: str) -> bool:
    settings = Settings.get_instance()
    if (settings.tool_toggles.value or {}).get(name, True) is not False:
        return True
    return (
        resolve_tool_off_policy(
            name, None, settings.tool_permission_policy.value or {}, settings.tool_off_behavior.value or "deny"
        )
        == "ask"
    )


def available(session: str):
    """单独的 Bot 会话也使用宿主过滤后的 schema，不能直接把整个注册表喂给模型。"""
    schemas = get_builtin_tools_schema(session_id=session)
    entries = ToolRegistry.get_instance().snapshot()
    result = {}
    for schema in schemas:
        name = schema["function"]["name"]
        entry = entries.get(name)
        if (
            entry
            and entry.impl
            and entry.metadata.get("_plugin_root_kind") == "system"
            and name in SOURCES.get(entry.source, ())
            and permitted(name)
        ):
            result[name] = (schema, entry)
    return result


def options(bot, room_id=None):
    enabled = bot.get("hostTools")
    return [
        dict(
            name=name,
            label=entry.display_cn_name,
            group=entry.display_group,
            description=entry.description,
            enabled=enabled is None or name in enabled,
        )
        for name, (_, entry) in available(f"bot-{room_id or bot['id']}-{bot['id']}").items()
    ]


class Session:
    """每个成员独立使用一个执行器，保留本轮 read/grep 的快照供 edit 校验。"""

    def __init__(self):
        self.executor = None
        self.cwd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.executor:
            self.executor.cleanup()

    def execute(self, name, args, folder, session, call_id, entry, ask, token, skill_folders=None):
        from app.core.tools.tool_executor import ToolExecutor

        cwd = Path(folder).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("工作目录不存在，请检查 Bot 设置")
        detail = f"{entry.display_cn_name} · {name}\n工作目录  {cwd}\n\n" + json.dumps(
            args, ensure_ascii=False, indent=2
        )
        if not ask(name, detail):
            return ToolFailure("用户已拒绝")
        token.check()
        current = available(session).get(name)
        if not current or current[1] is not entry:
            return ToolFailure("工具未授权或已变更，请重新申请")
        if cwd != Path(folder).expanduser().resolve(strict=True) or self.cwd not in (None, cwd):
            raise ValueError("工作目录已变更，请重新发起任务")
        if name == "skill":
            skills.check_request(args, str(cwd), skill_folders or {})
        if self.executor is None:
            self.cwd = cwd
            self.executor = ToolExecutor(workdir=str(cwd))
        token.check()
        result = self.executor.execute(
            name,
            args,
            call_id=call_id,
            hook_context={
                "session_id": session,
                "_expected_entry": entry,
                "_cancelled": token.stopped.is_set,
            },
        )
        token.check()
        if not result.success:
            return ToolFailure(f"工具无法执行：{result.error or result.content}")
        return str(result.content or "执行成功")
