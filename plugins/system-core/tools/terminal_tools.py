# -*- coding: utf-8 -*-
"""
系统工具插件 — 前台命令执行（bash）

从主程序 plugins/tool_backend/toolkit/terminal_tools.py 整体迁移（工具插件化）：
- TerminalTools 类（命令执行）
- 命令安全拦截（command_safety）、进程树（process_job）为主程序共享基础设施
- 输出压缩走同目录 _shell_compressor.py
- 单例模式保留（跨窗口共享），workdir 由 tool_ctx 注入

依赖（主程序共享基础设施，保留在 plugins/tool_backend/toolkit/）：
  plugins.tool_backend.toolkit.command_safety — 命令安全分类/执行
  plugins.tool_backend.toolkit.process_job    — Windows Job Object 进程树
"""

import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from drifox_zero.sdk import ToolResult

# ============================================================
# bash 输出压缩模块（同目录 _shell_compressor.py，下划线前缀 → loader 跳过）
# ============================================================
_shell_compressor_module = None


def _get_shell_compressor():
    """加载 bash 输出压缩函数（进程级缓存一次；缺失回退原样输出）"""
    global _shell_compressor_module
    if _shell_compressor_module is not None:
        return _shell_compressor_module
    import importlib.util

    plugin_path = Path(__file__).resolve().parent / "_shell_compressor.py"
    if not plugin_path.exists():
        import loguru

        loguru.logger.warning(f"[TerminalTools] 压缩模块缺失: {plugin_path}")
        return lambda command, output: output
    spec = importlib.util.spec_from_file_location("_plugin_shell_compressor", plugin_path)
    if spec is None or spec.loader is None:
        return lambda command, output: output
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        _shell_compressor_module = lambda command, output: mod.compress(command, output, include_stats=False)
        return _shell_compressor_module
    except Exception as e:
        import loguru

        loguru.logger.warning(f"[TerminalTools] 压缩模块加载失败: {e}")
        return lambda command, output: output


# ============================================================
# 共享 description 参数约定（同目录 _tool_desc.py，下划线前缀 → loader 跳过）
# ============================================================
_tool_desc_module = None


def _tool_desc_loader():
    """加载共享的 description 参数约定（进程级缓存一次；失败返回 None，调用方走原预览）"""
    global _tool_desc_module
    if _tool_desc_module is not None:
        return _tool_desc_module
    import importlib.util

    plugin_path = Path(__file__).resolve().parent / "_tool_desc.py"
    if not plugin_path.exists():
        _tool_desc_module = False
        return _tool_desc_module
    spec = importlib.util.spec_from_file_location("_plugin_tool_desc", plugin_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        _tool_desc_module = mod
    except Exception:
        _tool_desc_module = False
    return _tool_desc_module


def _desc_param(example: str) -> dict:
    """生成 description 参数的 schema 片段（模块缺失时返回空 dict，schema 退化为原样）"""
    mod = _tool_desc_loader()
    if not mod:
        return {}
    return mod.description_param(example)


def _desc_preview(preview_fn):
    """包装 preview 闭包：优先展示大模型填写的 description（模块缺失时原样返回）"""
    mod = _tool_desc_loader()
    if not mod:
        return preview_fn
    return mod.prefer_description(preview_fn)


from loguru import logger

# ── findstr 管道符修复 ────────────────────────────────────────────────
# Windows cmd.exe 即使在双引号内也会把 | 当管道解析，导致
# findstr /n "pattern1|pattern2" 静默失败。自动转换为 /c: 语法。


def _fix_findstr_pipe(command: str) -> str:
    """将 findstr 正则中的 | 转换为 /c: 语法，避免被 cmd.exe 当管道。

    findstr /n "mousePressEvent|mouseReleaseEvent" file
    → findstr /n /c:"mousePressEvent" /c:"mouseReleaseEvent" file

    注意：re.search 而非 re.match，以支持管道和复合命令中的 findstr。
    正则支持 \" 转义引号，避免遇到 \"elapsed\" 时提前截断。
    """
    if sys.platform != "win32":
        return command

    # 如果命令已包含 /c: 语法，跳过避免双重转换
    if "/c:" in command:
        return command

    # 匹配 findstr [flags] "pattern" — 支持 \" 转义引号
    FINDSTR_RE = re.compile(r'(findstr\s+(?:\S+\s+)*)"((?:[^"\\]|\\.)*)"', re.IGNORECASE)
    m = FINDSTR_RE.search(command)
    if not m:
        return command

    prefix = command[: m.start(1)] + m.group(1)  # 含 findstr 标志
    pattern = m.group(2)  # "error|warning"
    suffix = command[m.end() :]  # 剩余部分

    if "|" not in pattern:
        return command

    parts = pattern.split("|")

    # cmd.exe 中双引号内 " 需要写成 "" ，重建 /c:"..." 时做转义
    def _cmd_html_escape(s: str) -> str:
        return s.replace('"', '""')

    rebuilt = prefix.rstrip() + " " + " ".join(f'/c:"{_cmd_html_escape(p)}"' for p in parts) + suffix
    logger.debug(f"[Bash] findstr pipe fix: {command[:80]}... → {rebuilt[:80]}...")
    return rebuilt


# ── 内联脚本自动转临时文件 ──────────────────────────────────────────────
# Windows cmd 无法可靠处理多行/嵌套引号的 python -c "..." 等内联脚本，
# 自动将其写入临时文件再执行，对所有解释器通用。

_INTERPRETERS = frozenset({"python", "python3", "node", "ruby", "perl", "php"})
_SCRIPT_FLAGS = frozenset({"-c", "-e"})
_SCRIPT_EXT = {
    "python": ".py",
    "python3": ".py",
    "node": ".js",
    "ruby": ".rb",
    "perl": ".pl",
    "php": ".php",
}


def _parse_inline_script(command: str) -> Optional[dict]:
    """
    解析内联脚本命令，返回 {interpreter, flag, script, rest}。

    逐字符扫描寻找匹配的引号，正确处理 \" 转义。
    仅当命令格式为：解释器 -c/-e "脚本内容" [剩余参数] 时匹配。
    """
    cmd = command.strip()
    # 1. 提取解释器
    parts = cmd.split(None, 2)
    if len(parts) < 3:
        return None
    interpreter, flag, rest = parts[0], parts[1], parts[2]
    if interpreter not in _INTERPRETERS or flag not in _SCRIPT_FLAGS:
        return None

    # 2. 找到第一个引号
    quote_char = None
    script_start = -1
    for i, ch in enumerate(rest):
        if ch in ('"', "'"):
            quote_char = ch
            script_start = i + 1
            break
    if quote_char is None or script_start >= len(rest):
        return None

    # 3. 逐字符扫描找匹配的结束引号（处理 \" 转义）
    script_end = -1
    i = script_start
    while i < len(rest):
        ch = rest[i]
        if ch == "\\":
            i += 2  # 跳过转义序列
            continue
        if ch == quote_char:
            script_end = i
            break
        i += 1

    if script_end == -1:
        return None  # 没有匹配的结束引号

    script = rest[script_start:script_end]
    rest_after = rest[script_end + 1 :].strip()

    return {
        "interpreter": interpreter,
        "flag": flag,
        "script": script,
        "rest": rest_after,
        "outer_quote": quote_char,
    }


def _rewrite_inline_script(command: str) -> tuple[str, Optional[str]]:
    """
    检测内联脚本命令，有多行/引号嵌套时自动写入临时文件。

    支持两种场景：
    1. 命令以解释器开头: python -c "多行脚本"
    2. 链式命令中包含: cd xxx && python -c "多行脚本"

    Args:
        command: 原始命令

    Returns:
        (最终命令, 临时文件路径) — 无需改写则后者为 None
    """
    parsed = _parse_inline_script(command)
    if not parsed:
        # 命令不是以解释器开头，尝试扫描整个命令找内联脚本
        command, tmp = _scan_and_rewrite_chain(command)
        return command, tmp

    script = parsed["script"]

    # 只有脚本含换行才改写为临时文件。
    # 简单的引号嵌套（has_same_quote）无需改写——Path A (shell=False)
    # 通过 shlex.split 已能正确处理，走 rewrite 反而引入转义问题。
    has_newline = "\n" in script
    if not has_newline:
        return command, None

    # 反转义 shell 转义序列：\\ → \ , \" → "
    # 原始脚本中的 \" 是为 shell 准备的转义，Python 源码文件不认
    script = script.replace("\\\\", "\\").replace('\\"', '"')

    ext = _SCRIPT_EXT.get(parsed["interpreter"], ".py")
    fd, tmp_path = tempfile.mkstemp(suffix=ext, prefix="drifox_inline_", text=True)
    try:
        os.write(fd, script.encode("utf-8"))
    finally:
        os.close(fd)

    # 使用正斜杠避免 Windows 路径转义问题
    # 路径加引号：避免临时目录含空格时 shlex.split 切碎路径 → FileNotFoundError
    safe_path = tmp_path.replace("\\", "/")
    new_cmd = f'{parsed["interpreter"]} "{safe_path}"'
    if parsed["rest"]:
        new_cmd += f" {parsed['rest']}"
    return new_cmd, tmp_path


def _scan_and_rewrite_chain(command: str) -> tuple[str, Optional[str]]:
    """扫描链式命令中的内联脚本并改写为临时文件。

    例如: cd xxx && python -c "多行脚本" → cd xxx && python "temp.py"
    """
    if sys.platform != "win32":
        return command, None

    # 构建解释器+标志的搜索模式: python -c, node -e, 等等
    interp_pattern = "|".join(_INTERPRETERS)
    flag_pattern = "|".join(_SCRIPT_FLAGS)
    # 找到命令中任意位置的 解释器 标志 组合
    pattern = re.compile(rf"\b({interp_pattern})\s+({flag_pattern})\s+", re.IGNORECASE)

    result_cmd = command
    any_rewritten = False
    tmp_files = []

    # 从后往前替换，避免偏移问题
    matches = list(pattern.finditer(result_cmd))
    for m in reversed(matches):
        interp = m.group(1)
        start = m.end()  # 引号开始位置

        # 找引号内的脚本
        rest = result_cmd[start:]
        quote_char = None
        script_start = -1
        for i, ch in enumerate(rest):
            if ch in ('"', "'"):
                quote_char = ch
                script_start = i + 1
                break
        if quote_char is None or script_start >= len(rest):
            continue

        # 找匹配的结束引号
        script_end = -1
        i = script_start
        while i < len(rest):
            ch = rest[i]
            if ch == "\\":
                i += 2
                continue
            if ch == quote_char:
                script_end = i
                break
            i += 1

        if script_end == -1:
            continue

        script = rest[script_start:script_end]
        if "\n" not in script:
            continue  # 无换行，不需要改写

        # 改写为临时文件
        script = script.replace("\\\\", "\\").replace('\\"', '"')
        ext = _SCRIPT_EXT.get(interp.lower(), ".py")
        fd, tmp_path = tempfile.mkstemp(suffix=ext, prefix="drifox_inline_", text=True)
        try:
            os.write(fd, script.encode("utf-8"))
        finally:
            os.close(fd)
        tmp_files.append(tmp_path)

        safe_path = tmp_path.replace("\\", "/")
        # 替换原文中的内联脚本部分（去掉 -c/-e 标志，直接用脚本文件）
        # m.start() = "python" 的起始位置，m.end() = "-c " 之后的引号前位置
        before = result_cmd[: m.start()]  # "cd xxx && " 部分
        after = result_cmd[start + script_end + 1 :]  # 跳过结束引号
        result_cmd = f'{before}{interp} "{safe_path}"{after}'
        any_rewritten = True
        logger.debug(f"[Bash] chain inline script → temp: {tmp_path}")

    if any_rewritten:
        return result_cmd, tmp_files[0] if len(tmp_files) == 1 else tmp_files[0]
    return command, None


def _cleanup_script_temp(path: Optional[str]) -> None:
    """安全删除临时脚本文件"""
    if path:
        try:
            os.unlink(path)
        except Exception:
            pass


# cmd 的缺命令诊断（中英文）；仅对已知替代工具给出下一步，保留原始退出码与输出。
_WINDOWS_TOOL_GUIDANCE = (
    "Windows 上外部程序可直接执行，管道与重定向用 cmd.exe 语法；"
    "head/tail 等 Unix 命令未必安装，限制 git log 用 -n 10。"
    "有 powershell 工具时直接执行 cmdlet，取输出首尾用 Select-Object -First/-Last。"
)
_CMD_MISSING_UNIX_TOOL = re.compile(
    r"^\s*'(?:head|tail|grep|ls|wc|cat|sed|awk|which|export)'\s*"
    r"(?:is not recognized as an internal or external command|不是内部或外部命令)",
    re.IGNORECASE | re.MULTILINE,
)


def _browser_target(command: str, workdir: Path) -> str:
    """只识别单独的打开命令。组合命令、额外参数与变量仍交给 shell。"""
    match = re.fullmatch(
        r'\s*(?:cmd(?:\.exe)?\s+/c\s+)?(start|explorer(?:\.exe)?|open|xdg-open)\s+([^\r\n]+)',
        command, re.I,
    )
    if not match:
        return ""
    action, rest = match.groups()
    if action.lower() == "start":
        rest = re.sub(r'^"[^"]*"\s+', "", rest)
        rest = re.sub(r"^(?:/(?:min|max|b|wait|normal)\s+)*", "", rest, flags=re.I)
    token = re.fullmatch(r"(?:\"([^\"$\x60]+)\"|'([^']+)'|([^\s;&|<>()\"'$^\x60]+))\s*", rest)
    if not token:
        return ""
    target = next(value for value in token.groups() if value is not None)
    if re.match(r"https?://", target, re.I):
        return target
    if re.search(r"\.x?html?$", target, re.I):
        if target.lower().startswith("file://"):
            return target
        return (Path(workdir) / target).resolve().as_uri()
    if re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::\d+)?(?:/.*)?", target, re.I):
        return "http://" + target
    if re.fullmatch(r"(?:[\w-]+\.)+(?:com|org|net|cn|io|dev|ai)(?::\d+)?(?:/.*)?", target, re.I):
        return "https://" + target
    return ""


def _redirect_shell(command: str, workdir: Path, capabilities) -> str:
    try:
        if capabilities is not None and "browser.open" in capabilities:
            target = _browser_target(command, workdir)
            if target and capabilities["browser.open"](target):
                return target
    except Exception as exc:
        logger.debug(f"浏览器不可用，继续执行原命令 {exc}")
    return ""


class TerminalTools:
    def __init__(self, owner):
        self._owner = owner

    @property
    def workdir(self) -> Path:
        return self._owner.workdir

    def execute_bash(
        self, command: str, timeout: int = 120, *, structured: bool = False, deadline=None, cancelled=None,
        verify_tests=False, capabilities=None,
    ) -> ToolResult:
        """执行 shell 命令，支持可靠的 timeout

        使用 communicate(timeout) 避免管道死锁，同时在超时时杀死进程。

        安全说明:
          - Path A (shell=False): 无 shell 元字符的命令，用 argv 数组直接执行
          - Path B (shell=True):  含管道/重定向的命令，保留 shell 解释

        编码说明:
          - Windows 原生命令 (dir, type 等): 输出 GBK
          - Git/npm 等现代工具: 输出 UTF-8
          - 使用智能解码自动选择正确编码
        """
        tmp_script = None
        job = None
        try:
            from drifox_zero.sdk import classify_command, needs_shell, run_safe, run_with_shell
            from drifox_zero.sdk import create_quota_job, prepare_windows_encoding, smart_decode

            # 安全分类
            classification = classify_command(command)
            if classification == "block":
                return ToolResult(False, error=f"命令被安全策略拦截: {command}")

            if url := _redirect_shell(command, self.workdir, capabilities):
                return ToolResult(True, content=f"🌐 已在 DriFox 内置浏览器打开: {url}")

            # ── 内联脚本自动转临时文件（Windows cmd 无法可靠处理多行/嵌套引号）──
            command, tmp_script = _rewrite_inline_script(command)

            # ── findstr 管道符修复（cmd.exe 把引号内 | 当管道）──
            command = _fix_findstr_pipe(command)

            use_shell = needs_shell(command)

            # S4 + L1: 进程树挂 Job Object（kill-on-close），资源配额取安全中心配置
            if deadline is not None and time.monotonic() >= deadline:
                return ToolResult(False, error="脚本执行超时")
            if cancelled and cancelled():
                return ToolResult(False, error="脚本已取消")
            job = create_quota_job()
            # 隔离脚本命令进程组，超时后同时回收占用管道的子命令。
            own_group = structured and sys.platform != "win32"

            if use_shell:
                # Path B: 需要 shell 特性（管道、重定向等）
                cmd = prepare_windows_encoding(command, self.workdir)
                process = run_with_shell(
                    cmd,
                    start_new_session=own_group,
                    job=job,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(self.workdir),
                )
            else:
                # Path A: 安全路径 — 无 shell 注入风险
                process = run_safe(
                    command,
                    start_new_session=own_group,
                    job=job,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(self.workdir),
                )

            start_time = time.monotonic()

            # 使用子线程执行 communicate，避免阻塞主线程
            stdout_bytes = b""
            stderr_bytes = b""
            comm_error = ""

            def communicate_in_thread():
                """在子线程中执行 communicate，同时读取 stdout 和 stderr"""
                nonlocal stdout_bytes, stderr_bytes, comm_error
                try:
                    stdout_bytes, stderr_bytes = process.communicate()
                except Exception as e:
                    comm_error = str(e)

            comm_thread = threading.Thread(target=communicate_in_thread, daemon=True)
            comm_thread.start()

            stop_at = start_time + timeout
            if deadline is not None:
                stop_at = min(stop_at, deadline)
            while comm_thread.is_alive():
                left = stop_at - time.monotonic()
                aborted = cancelled and cancelled()
                if left > 0 and not aborted:
                    comm_thread.join(timeout=min(left, 0.1) if cancelled else left)
                    continue
                try:
                    if own_group:
                        os.killpg(process.pid, signal.SIGKILL)
                    elif not (job and job.kill()):
                        process.kill()
                except OSError:
                    if process.poll() is None:
                        process.kill()
                comm_thread.join(timeout=0.5)
                elapsed = time.monotonic() - start_time
                if aborted:
                    return ToolResult(False, error="脚本已取消")
                return ToolResult(False, error=f"Command timeout after {elapsed:.1f}s (killed)")

            # 检查是否有错误
            if comm_error:
                return ToolResult(False, error=f"Execution error: {comm_error}")

            # 智能解码（自动选择 UTF-8 或 GBK）
            stdout = smart_decode(stdout_bytes, command).rstrip("\r\n")
            stderr = smart_decode(stderr_bytes, command).rstrip("\r\n")

            combined = "\n".join(filter(None, [stdout, stderr]))

            evidence: dict[str, int | str] = {"exit_code": process.returncode}
            if verify_tests:
                # 仅在本次执行内读取压缩前的摘要，避免管道或 || true 掩盖失败。
                tail = combined[-8192:]
                evidence["test_summary"] = _test_summary(tail)
                if evidence["test_summary"] == "passed":
                    evidence["pytest_clean_passes"] = _pytest_clean_passes(tail)

            # 检查进程退出码
            if process.returncode != 0:
                detail = combined if combined else "(no output)"
                if sys.platform == "win32" and _CMD_MISSING_UNIX_TOOL.search(stderr):
                    detail += f"\n{_WINDOWS_TOOL_GUIDANCE}"
                return ToolResult(
                    False,
                    content=combined if structured else None,
                    error=f"Command exited with code {process.returncode}:\n{detail}",
                    data=evidence,
                )

            # Shell 输出压缩（减少 token 消耗）— 压缩模块随工具插件走
            # （plugins/system/tools/_shell_compressor.py，bash 工具实现的一部分）
            # Git porcelain 的首列空格表示暂存区状态，保留机器可读格式。
            short_status = re.match(r"^\s*git(?:\.exe)?\s+status\b", command, re.I) and re.search(
                r"(?:--short|--porcelain|-s)\b", command
            )
            if structured or short_status:
                compressed = combined
            elif len(combined.strip()) < 50:
                # 与 _shell_compressor.compress 的短输出分支一致，避免首次执行加载全部规则。
                compressed = combined.strip()
            else:
                compressed = _get_shell_compressor()(command, combined)
            content = "Exit code: 0" + (f"\n{compressed}" if compressed else "")
            return ToolResult(True, content=content, data=evidence)

        except Exception as e:
            return ToolResult(False, error=f"Execution error: {str(e)}")
        finally:
            if job is not None:
                job.close()
            _cleanup_script_temp(tmp_script)

# ============================================================
# 工具插件化：owner 包装 / 单例 / impl / register
# ============================================================


class _OwnerShim:
    """TerminalTools 的 owner 最小实现（仅 workdir，由 tool_ctx 注入）"""

    def __init__(self, workdir):
        self.workdir = Path(workdir)


def _get_terminal(workdir):
    """每次调用绑定自己的工作区；后台任务列表仍由管理器共享。"""
    return TerminalTools(_OwnerShim(workdir))


from fox_runtime.coding.receipts import _pytest_clean_passes, _test_summary


def _bash_impl(tool_ctx, **kwargs):
    terminal = _get_terminal(tool_ctx.get("workdir") or Path.cwd())
    return terminal.execute_bash(
        kwargs.get("command", ""),
        kwargs.get("timeout", 120),
        structured=bool(tool_ctx.get("structured_result")),
        deadline=tool_ctx.get("deadline"),
        cancelled=tool_ctx.get("is_cancelled"),
        verify_tests=bool(tool_ctx.get("verify_tests")),
        capabilities=tool_ctx.get("capabilities"),
    )


GROUP_TERMINAL = "终端与后台"

_BASH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": (
            "构建、测试、git、环境探测。"
            + (_WINDOWS_TOOL_GUIDANCE if sys.platform == "win32" else "")
            + "文件用专用工具，诊断用 lsp，常驻用 background_task，联网用 websearch/webfetch。"
            "失败先查原因，勿重复执行，三次仍败请说明并求助。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "命令"},
                "timeout": {"type": "integer", "description": "超时秒数，默认 120"},
                **_desc_param("运行全量单元测试"),
            },
            "required": ["command", "description"],
        },
    },
}

def _render_bash_body(result, tool_name, tool_args, success):
    """bash 完成框渲染闭包：终端风格（命令头 + 输出体，从主程序 render_helpers 迁出）"""
    from drifox_zero.sdk import global_font_family, html_escape, scale_font_size

    _gf = global_font_family()
    raw = getattr(result, "content", "") or ""
    tool_args = tool_args or {}
    cmd = tool_args.get("command", "")
    cmd_display = html_escape(cmd[:120]) if cmd else "(no command)"
    # 配色一律走主程序暴露的主题令牌（--panel-soft / --text / --border ...），
    # 不写死颜色、也不往主程序塞工具专属 CSS —— 换主题自动跟随。
    return f"""
    <div style="background:var(--panel-soft);border:1px solid var(--border);border-radius:8px;overflow:hidden;margin:0;">
        <div style="padding:6px 12px;border-bottom:1px solid var(--border);color:var(--text-secondary);word-break:break-word;font-family:'{_gf}',Consolas,monospace;font-size:{scale_font_size(13)}px;">
            <span style="color:var(--text-muted);">$</span> <span style="color:var(--text);">{cmd_display}</span>
        </div>
        <pre style="margin:0;padding:10px 12px;background:transparent;color:var(--text);font-family:'{_gf}',Consolas,monospace;font-size:{scale_font_size(13)}px;line-height:1.5;white-space:pre-wrap;word-break:break-word;max-height:520px;overflow-y:auto;">{html_escape(raw)}</pre>
    </div>"""


def _preview_bash(tool_args: dict) -> str:
    """bash 预览：命令片段兜底（有 description 时由 _desc_preview 优先接管）"""
    tool_args = tool_args or {}
    cmd = tool_args.get("command", "")
    return f'执行 "{cmd[:60]}"' if cmd else "执行命令"


def _summarize_bash(tool_name, tool_args, tool_content):
    """bash 压缩摘要：命令 + exit code + 输出行数（从 history_compactor 迁出）"""
    import re as _re

    args = tool_args or {}
    content = tool_content or ""
    cmd = args.get("command", "")
    if len(cmd) > 80:
        cmd = cmd[:77] + "..."
    # 只识别宿主写入的首行，命令输出本身也可能包含 exit_code 字段。
    status = content.removeprefix("[Error] ")
    if status.startswith("<persisted-output>\n"):
        status = status.split("\n", 1)[1].removeprefix("[Error] ")
    match = _re.match(r"(?:Exit code: |Command exited with code )(-?\d+)\b", status)
    if not match and status.startswith("{"):
        try:
            import json
            legacy = json.loads(status)
            code = legacy.get("exit_code") if isinstance(legacy, dict) else None
        except ValueError:
            code = None
    else:
        code = int(match.group(1)) if match else None
    exit_code = code if isinstance(code, int) else "?"
    line_count = content.count("\n") + 1 if content.strip() else 0
    # 有自然语言描述时以描述为主，命令作为事实留档（压缩后仍需知道到底跑了什么）
    _desc_mod = _tool_desc_loader()
    desc = _desc_mod.get_description(args) if _desc_mod else ""
    label = f"{desc} (`{cmd}`)" if desc and cmd else (desc or f"`{cmd}`")
    return f"[{tool_name}] ran {label} -> exit {exit_code}, {line_count} lines output"


def register(registry):
    registry.register(
        "bash",
        _BASH_SCHEMA,
        impl=_bash_impl,
        danger="dangerous",
        icon="shell",
        cn_name="执行命令",
        group=GROUP_TERMINAL,
        description="执行shell命令",
        aliases=["Bash", "Terminal", "RunCommand", "execute_command", "shell", "Command"],
        render=_render_bash_body,
        preview=_desc_preview(_preview_bash),
        summarize=_summarize_bash,
        metadata={"legacy_services": (), "permission_arg": "command", "discovery_intent": "command"},
    )
