"""命令执行共享的输出解码、Windows 编码与进程配额。"""

import os
import sys
from pathlib import Path
from typing import Optional

from loguru import logger

from app.tools.command_safety import _extract_cmd_name
from app.tools.process_job import ProcessJob


def _smart_decode(data: bytes, command: str = "") -> str:
    """
    智能解码：根据命令类型选择正确的编码

    Windows 平台编码规则:
    - Git/npm/Node 等现代工具: 输出 UTF-8
    - Windows 原生命令 (dir, type 等): 输出 GBK/CP936
    - 带管道的命令: 可能是混合编码，用 errors='replace' 容错
    """
    if not data:
        return ""

    # 常见现代工具（输出 UTF-8）
    UTF8_TOOLS = frozenset(
        {
            "git",
            "npm",
            "yarn",
            "pnpm",
            "node",
            "deno",
            "bun",
            "python",
            "python3",
            "pip",
            "uv",
            "cargo",
            "rustc",
            "go",
            "java",
            "javac",
            "mvn",
            "gradle",
            "docker",
            "kubectl",
            "helm",
            "terraform",
            "curl",
            "wget",
            "gh",
            "aws",
            "gcloud",
            "az",
            "ruby",
            "gem",
            "php",
            "composer",
            "lua",
            "perl",
            "R",
            "julia",
            "ruff",
            "mypy",
            "pytest",
            "eslint",
            "tsc",
            "flutter",
            "dart",
            "swift",
            "make",
            "cmake",
            "ninja",
            "meson",
            "npx",
            "pip3",
            "pipx",
        }
    )

    cmd_name = _extract_cmd_name(command)
    is_utf8_tool = cmd_name is not None and cmd_name in UTF8_TOOLS

    if is_utf8_tool:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("gbk", errors="replace")

    try:
        decoded = data.decode("utf-8")
        printable_ratio = sum(c.isprintable() or c.isspace() for c in decoded) / max(len(decoded), 1)
        if printable_ratio > 0.8:
            return decoded
    except UnicodeDecodeError:
        pass

    return data.decode("gbk", errors="replace")


def create_quota_job():
    """按安全中心配置创建带资源配额的 ProcessJob（非 Windows / 不支持时返回 None）

    配额来源：SandboxConfig["job_limits"]（memory_mb / active_process / cpu_time_ms，
    0 表示不限）。读取失败一律回退无限额 Job，不阻断命令执行。
    """
    if not ProcessJob.is_supported():
        return None
    memory_mb = active_process = cpu_time_ms = 0
    try:
        from app.tools.sandbox import SandboxConfig

        limits = SandboxConfig.get_instance().get("job_limits") or {}
        memory_mb = int(limits.get("memory_mb") or 0)
        active_process = int(limits.get("active_process") or 0)
        cpu_time_ms = int(limits.get("cpu_time_ms") or 0)
    except Exception as e:  # noqa: BLE001 - 配额读取失败不阻断命令执行
        logger.debug(f"[ProcessJob] 配额读取失败，使用无限额 Job: {e}")
    return ProcessJob(memory_mb=memory_mb, active_process=active_process, cpu_time_ms=cpu_time_ms)


_UTF8_PREFIX_ENV = "DRIFOX_CMD_UTF8_PREFIX"


def _utf8_prefix_mode() -> str:
    """UTF-8 代码页前缀策略：auto（默认）/ always / never。"""
    return (os.environ.get(_UTF8_PREFIX_ENV) or "auto").strip().lower()


def _windows_utf8_prefix(command: str, workdir: Optional[Path] = None) -> str:
    """Windows cmd.exe 前置：UTF-8 代码页（按需）+ venv Scripts 的 PATH。

    chcp 65001 是额外的 cmd 内建调用，纯 ASCII 命令的输出与代码页无关，
    默认 auto 只在命令含非 ASCII 时添加；DRIFOX_CMD_UTF8_PREFIX=always
    强制始终添加（排障用），=never 关闭。venv PATH 前缀与代码页无关，始终保留。
    """
    if sys.platform != "win32":
        return command

    mode = _utf8_prefix_mode()
    parts = []
    if mode == "always" or (mode != "never" and not command.isascii()):
        parts.append("chcp 65001 >nul")

    if workdir:
        venv_scripts = workdir / ".venv" / "Scripts"
        if venv_scripts.is_dir():
            vs = str(venv_scripts).replace("\\", "/")
            parts.append(f'set "PATH={vs};%PATH%"')

    if not parts:
        return command
    return " && ".join([*parts, command])


def _prepare_windows_encoding(command: str, workdir: Optional[Path] = None) -> str:
    """旧入口（terminal_tools 导入）→ 委托 _windows_utf8_prefix。"""
    return _windows_utf8_prefix(command, workdir)
