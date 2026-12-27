# -*- coding: utf-8 -*-
"""首次可能写入时随工具结果提醒收尾。团队任务仍由 Stop 检查汇报。"""

from __future__ import annotations

import sys
import threading
import time
import types

# 写操作标记的保鲜期：跨轮残留（如进程长时间空闲）后不再触发收尾检查
_DIRTY_TTL_S = 1800
_DIRTY_MAX = 256

# Bash 只读命令降噪：首命令命中白名单、且无重定向/命令替换时，不标记 dirty。
# 按 ; | && 换行 切段逐段判定：所有段都只读才算只读，任一写命令即照旧打标。
# 保守原则：拿不准一律返回 False（照旧打标），宁可多提醒也不漏收尾。
import re as _re

_READONLY_COMMANDS = frozenset(
    {
        # 文件/目录列举与查看
        "ls",
        "dir",
        "find",
        "cat",
        "type",
        "head",
        "tail",
        "wc",
        "stat",
        "tree",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "sed",
        "awk",
        "less",
        "more",
        "pwd",
        "which",
        "where",
        "echo",
        "printf",
        "true",
        "false",
        "test",
        "hg",
        "svn",
        # PowerShell 只读 cmdlet（大小写不敏感匹配）
        "get-childitem",
        "get-content",
        "get-item",
        "get-command",
        "get-location",
        "select-object",
        "where-object",
        "foreach-object",
        "measure-object",
        "format-list",
        "format-table",
        "write-output",
        "write-host",
        "out-string",
        "resolve-path",
        "test-path",
    }
)
# git 只认只读子命令；commit/push/add 等写子命令不在集合内 → 照旧打标
_GIT_READONLY_SUBCMDS = frozenset(
    {
        "status",
        "diff",
        "log",
        "show",
        "branch",
        "blame",
        "ls-files",
        "ls-tree",
        "grep",
        "remote",
        "tag",
        "rev-parse",
        "config",
        "describe",
        "cat-file",
        "count-objects",
    }
)
# 命令替换/重定向视为有副作用；管道与分号是只读组合，改为分段处理
_WRITE_OPS = (">>", ">", "$(", "`")
_CMD_SEPARATORS = _re.compile(r"[;|&]+|\n")
_ENV_PREFIX = _re.compile(r"^\$?[A-Za-z_]\w*=")


def _is_readonly_command(ctx: dict) -> bool:
    """Bash 工具：命令是否为纯只读。非 Bash 或无命令返回 False。"""
    tool = str(ctx.get("tool_name") or ctx.get("tool_name_native") or "")
    if tool.lower() not in ("bash", "shell", "powershell", "pwsh"):
        return False
    cmd = str(ctx.get("command") or "")
    if not cmd.strip():
        return False
    if any(op in cmd for op in _WRITE_OPS):
        return False
    for seg in _CMD_SEPARATORS.split(cmd):
        toks = seg.strip().split()
        while toks and _ENV_PREFIX.match(toks[0]):
            toks = toks[1:]
        if not toks:
            continue
        exe = toks[0].strip("\"'").lower()
        exe = exe.replace("\\", "/").rsplit("/", 1)[-1]
        if exe.endswith(".exe"):
            exe = exe[:-4]
        if exe == "git":
            sub = toks[1].strip("\"'").lower() if len(toks) > 1 else ""
            if sub not in _GIT_READONLY_SUBCMDS:
                return False
        elif exe not in _READONLY_COMMANDS:
            return False
    return True


# 状态挂 sys.modules 固定键（见 _state 注释），不能用模块级 dict
_STATE_KEY = "_drifox_stop_guidance_state"


def _state():
    """取跨模块实例共享的状态（DIRTY / LOCK）

    同一文件的不同 Hook 可能由独立模块执行，需要跨实例去重。
    """
    state = sys.modules.get(_STATE_KEY)
    if state is not None:
        return state
    created = types.ModuleType(_STATE_KEY)
    created.DIRTY = {}
    created.LOCK = threading.Lock()
    return sys.modules.setdefault(_STATE_KEY, created)


def record_write(event: str, context: dict) -> str:
    """每轮只在首次可能写入时提示，和下一轮必需的工具结果一起发送。"""
    if event != "PreToolUse":
        return ""
    ctx = context or {}
    if ctx.get("current_role", "primary") != "primary":
        return ""
    # 只读命令降噪：Bash 的纯查询命令不改变文件状态，不标记 dirty
    if _is_readonly_command(ctx):
        return ""
    session_id = str(ctx.get("session_id") or "")
    if not session_id:
        return ""
    state = _state()
    with state.LOCK:
        now = time.monotonic()
        last = state.DIRTY.get(session_id)
        if last is not None and now - last < _DIRTY_TTL_S:
            return ""
        state.DIRTY[session_id] = now
        while len(state.DIRTY) > _DIRTY_MAX:
            state.DIRTY.pop(next(iter(state.DIRTY)), None)
    return "交付前核对改动和未完成项，只清理自建临时文件。已回读的内容无需再读。逻辑改动应验证，命令受限就停止尝试，说明未跑的测试。"


def reset_round(event: str, context: dict) -> str:
    """新用户轮次允许再次提醒。"""
    if event != "PreUserMessage":
        return ""
    session_id = str((context or {}).get("session_id") or "")
    if session_id:
        state = _state()
        with state.LOCK:
            state.DIRTY.pop(session_id, None)
    return ""


def hook(event: str, context: dict) -> str:
    """仅团队成员可能需要补报进度，不为常规收尾或追问单独续轮。"""
    ctx = context or {}
    if event != "Stop" or ctx.get("reason", "completed") != "completed" or ctx.get("stop_hook_active"):
        return ""
    if ctx.get("is_team_member") and not ctx.get("is_team_leader"):
        from drifox_zero.sdk import caps_for

        tools = caps_for("tool.read")
        if not tools or not tools()["has"]("team_task"):
            return ""
        return (
            "本轮若推进了团队任务，检查该 task_id 的状态和进度是否已用 team_task 更新。"
            "需要交付或协调时，用 team_send_message 关联该编号发送尚未汇报的结果。"
        )
    return ""
