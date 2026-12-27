"""只接入可脱离编码窗口运行的宿主工具。每次审批后重新核对注册项和权限。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from drifox_zero.sdk import use

from . import skills
from .model import ToolFailure

_schemas_service = use("service.tool_runtime:schemas")
base_settings = use("service.foundation:settings")
executors = use("service.tool_runtime:executors")
tool_permission_controller = use("service.tool_runtime:tool_permission_controller")
tools_registry = use("service.tool_runtime:registry")

SOURCES = {
    "plugin:system-interact": {"skill"},
    "plugin:system-core": {"list", "read", "glob", "grep", "scan_repo", "write", "edit", "multi_edit", "bash"},
    "plugin:system-web": {"websearch", "webfetch"},
}


def permitted(name: str) -> bool:
    settings = base_settings()
    if (settings.tool_toggles.value or {}).get(name, True) is not False:
        return True
    return (
        tool_permission_controller.resolve_tool_off_policy(
            name, None, settings.tool_permission_policy.value or {}, settings.tool_off_behavior.value or "deny"
        )
        == "ask"
    )


def read_scope(name, args, folder, host):
    """可复用的只读授权范围。工具仍在执行前重新检查注册项和宿主权限。"""
    if name in host:
        if name not in {"list", "read", "scan_repo", "glob", "grep"}:
            return None
        if (base_settings().tool_toggles.value or {}).get(name, True) is False:
            return None  # 关闭但配置为 ask 的工具必须单独询问。
    elif name not in {"list_files", "read_file"}:
        return None
    try:
        root = Path(folder).expanduser().resolve(strict=True)
        path = args.get("path") or "."
        if name in host:
            path = Path(os.path.expandvars(path)).expanduser()
        target = (root / path).resolve(strict=True)
        if not target.is_relative_to(root):
            return None
        # 目录内容搜索和多段 glob 可能沿子项中的链接读取其他目录。
        if name == "grep" and not target.is_file():
            return None
        if name == "glob" and any(char in args.get("pattern", "") for char in ("/", "\\")):
            return None
        return root
    except OSError, ValueError, TypeError:
        return None


def available(session: str):
    """单独的 Bot 会话也使用宿主过滤后的 schema，不能直接把整个注册表喂给模型。"""
    schemas = _schemas_service.get_builtin_tools_schema(session_id=session)
    entries = tools_registry().snapshot()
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


        cwd = Path(folder).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("工作目录不存在，请检查 Bot 设置")
        # 一般读请求直接展示位置；复杂参数原样保留，避免省略命令或写入内容。
        if name in {"list", "read", "scan_repo"} and args.keys() <= {"path"}:
            detail = f"工作目录  {cwd}\n目标路径  {args.get('path') or '.'}"
        else:
            detail = f"工作目录  {cwd}\n" + json.dumps(args, ensure_ascii=False)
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
            self.executor = executors.ToolExecutor(workdir=str(cwd))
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
