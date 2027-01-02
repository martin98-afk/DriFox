# -*- coding: utf-8 -*-
"""
MCP 工具模块 - 管理 MCP Server 连接、工具发现与调用

核心设计：
- MCPClientManager 是全局单例，多窗口共享连接池
- 所有 MCP 异步操作在一个专用后台线程的事件循环中执行
- 每个连接由一个持久 Task 管理，__aenter__/__aexit__ 在同一 Task 中
- 断开连接通过 Event 信号通知 Task 自然退出 async with 块
"""

import asyncio
import copy
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from loguru import logger

from . import mcp_recovery
from .result import ToolResult

if TYPE_CHECKING:
    from mcp.client.session import ClientSession


def __getattr__(name: str):
    """兼容插件显式导入旧版透出的 SDK 名称，访问时才加载传输模块。"""
    from importlib import import_module

    modules = {
        "mcp_types": ("mcp", "types"),
        "ClientSession": ("mcp.client.session", "ClientSession"),
        "StdioServerParameters": ("mcp.client.stdio", "StdioServerParameters"),
        "stdio_client": ("mcp.client.stdio", "stdio_client"),
        "sse_client": ("mcp.client.sse", "sse_client"),
        "streamablehttp_client": ("mcp.client.streamable_http", "streamablehttp_client"),
    }
    if name not in modules:
        raise AttributeError(name)
    # 首次导入串行化：避免与插件加载/后台预热线程并发首导 mcp 而死锁
    # （见 plugins/tool_backend/runtime/mcp_sdk_bootstrap.py）
    try:
        from ..runtime.mcp_sdk_bootstrap import ensure_warmup

        ensure_warmup()
    except Exception:
        pass

    module, attr = modules[name]
    value = getattr(import_module(module), attr)
    globals()[name] = value
    return value


class MCPState:
    """MCP 服务器连接状态（与 UI 指示灯颜色一一对应）

    DISABLED   → 黑色：用户关闭 / 未启动
    CONNECTING → 黄色：正在启动（进程拉起、握手、list_tools 全过程）
    CONNECTED  → 绿色：握手成功且工具已发现
    FAILED     → 红色：启动失败（超时 / 进程崩溃 / 协议错误）
    AUTH_EXPIRED → 红色：服务可达但凭据 / 授权失效（401/403），需重新授权
    """

    DISABLED = "disabled"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    FAILED = "failed"
    AUTH_EXPIRED = "auth_expired"


def settings_reconnect_indices(servers: list[dict], statuses: list[dict], global_on: bool) -> list[int]:
    """Select existing configured rows eligible for automatic reconnect.

    This is read-only and never starts a server, approves a launch or clears a
    denial. The actual launch still goes through its existing authorization gate.
    Returning row indices keeps the caller's single configuration snapshot intact.
    """
    from ..execution import mcp_lsp_safety

    if not global_on:
        return []
    connected = {row["name"] for row in statuses if row.get("connected")}
    selected = []
    for index, server in enumerate(servers):
        name = server.get("name", "")
        if not server.get("enabled", True) or name in connected:
            continue
        key = mcp_lsp_safety.derive_gate_key("mcp", name, server) if server.get("command") else ""
        if mcp_lsp_safety.is_pending_confirm_by_key(key) or mcp_lsp_safety.is_session_denied(key):
            continue
        selected.append(index)
    return selected


def settings_usage_snapshot(servers: list[dict], global_on: bool) -> dict:
    """Only return aggregate counts for the settings pane, not tool schemas.

    Disabled global MCP avoids reading live schemas; the regular schema query
    excludes ephemeral connections, preserving existing token estimation semantics.
    """
    counts = {}
    if global_on:
        from ..dependencies import base_tokens

        manager = MCPClientManager.get_instance()
        for name, schemas in manager.get_tool_schemas_by_server().items():
            if schemas:
                counts[name] = base_tokens.estimate_tokens(json.dumps(schemas, ensure_ascii=False))
    return {"enabled": sum(1 for server in servers if server.get("enabled", True)),
            "total": len(servers), "tokens": sum(counts.values()), "by_server": counts}


def _extract_real_error(exc: Exception) -> Exception:
    """
    从嵌套的 ExceptionGroup/BaseExceptionGroup 中提取最底层的真实错误。
    如果无法提取，返回原异常。
    """
    group = exc
    while isinstance(group, ExceptionGroup):
        for error in group.exceptions:
            if not isinstance(error, ExceptionGroup):
                return error
        group = group.exceptions[0]
    return exc


def _stderr_log_path(name: str) -> Optional[str]:
    """返回该 server 的 stderr 日志文件路径（用于捕获子进程启动错误）

    子进程的 stderr 必须是真实文件描述符，因此不能直接接管到 loguru，
    只能落到文件，失败时再读取尾部内容拼进错误信息。
    """
    try:
        from ..dependencies import base_paths

        log_dir = base_paths.get_app_data_dir() / "logs" / "mcp"
        log_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w.\-]", "_", name) or "unnamed"
        return str(log_dir / f"{safe}.stderr.log")
    except Exception as e:  # pragma: no cover - 目录不可写等极端情况
        logger.debug(f"[MCP] 无法创建 stderr 日志目录: {e}")
        return None


def _read_stderr_tail(path: Optional[str], max_chars: int = 600) -> str:
    """读取 stderr 日志尾部，用于把子进程真实报错带回 UI"""
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        content = content.strip()
        if not content:
            return ""
        if len(content) > max_chars:
            content = "..." + content[-max_chars:]
        return content
    except OSError:
        return ""


# Windows 下单个环境变量值上限约 32767 字符（含结尾 \0）。超出时
# subprocess.Popen 会直接抛 ValueError: the environment variable is longer
# than 32767 characters，导致整个 stdio MCP 子进程创建失败 → 服务起不来。
# 宿主（CodeBuddy/WorkBuddy）可能注入 ACC_PRODUCT_CONFIG_V3 等超大变量，
# 必须丢弃，避免“经常有些 MCP 启动不起来”。
_MAX_ENV_VALUE_LEN = 32766


def _build_stdio_env(env: Optional[dict]) -> dict:
    """构造 stdio 子进程环境变量

    MCP SDK 默认只继承 DEFAULT_INHERITED_ENV_VARS（PATH/APPDATA 等十来个），
    会丢掉 HTTP_PROXY / HTTPS_PROXY / NODE_EXTRA_CA_CERTS / npm 镜像等关键变量，
    导致 npx / uvx 拉包失败 → 启动超时。这里显式继承完整父进程环境；
    但丢弃超长变量（见 _MAX_ENV_VALUE_LEN 说明）避免子进程创建失败。
    """
    merged = {}
    for k, v in os.environ.items():
        if not isinstance(v, str):
            continue
        # 跳过 bash 导出的函数定义（安全风险，SDK 同样过滤）
        if v.startswith("()"):
            continue
        # 跳过超长变量（Windows 子进程创建硬限制，见 _MAX_ENV_VALUE_LEN）
        if len(v) > _MAX_ENV_VALUE_LEN:
            continue
        merged[k] = v
    if env:
        for k, v in env.items():
            if v is None:
                continue
            s = str(v)
            if len(s) <= _MAX_ENV_VALUE_LEN:
                merged[k] = s
    return merged


# ── stdio 命令跨平台回落 ────────────────────────────────
# `py` 是 Windows Python launcher 专属命令，macOS / Linux 不存在，配置写死
# `command: py` 时子进程直接 [Errno 2] No such file or directory: 'py'。
# 这类配置多数是从 Windows 习惯照搬过来的，插件作者未必有意绑定平台。
# 只在原命令本机确实不存在时回落到别名，不动正常运行路径。
_STDIO_COMMAND_FALLBACKS = {
    "py": ("python3", "python"),
    "python3": ("python",),
    "python": ("python3",),
}

# py launcher 的版本选择参数（-3 / -3.11），回落到真实解释器时无意义
_PY_LAUNCHER_VERSION_ARG_RE = re.compile(r"-3(?:\.\d+)?")

# 解释器可用性探测结果缓存（命令名 → 可用）。连接失败重试时不必重复 spawn
_PY_USABLE_CACHE: Dict[str, bool] = {}

def _is_store_stub(cmd: str) -> bool:
    """判断命令是否指向 Microsoft Store 的 Python 占位 stub。

    stub 装在 `%LOCALAPPDATA%\\Microsoft\\WindowsApps\\python3.exe`，是个
    应用执行别名（reparse point）：执行它会弹出应用商店，而不是跑 Python。
    必须靠路径识别后跳过，不能靠试跑探测——试跑本身就会弹窗骚扰用户。
    """
    if os.name != "nt":
        return False
    try:
        resolved = Path(cmd).resolve()
    except OSError:
        return False
    return "windowsapps" in str(resolved).lower()

def _is_usable_python(cmd: str) -> bool:
    """探测命令能否真正跑起 Python（结果按命令名缓存）。

    Windows 上 `python3` 常命中 Microsoft Store 的占位 stub：shutil.which
    能找到，但执行时弹商店或直接失败（退出码非 0）。这类 stub 按路径直接
    判否，其余情况才实际试跑。
    """
    import subprocess

    cached = _PY_USABLE_CACHE.get(cmd)
    if cached is not None:
        return cached
    if _is_store_stub(cmd):
        _PY_USABLE_CACHE[cmd] = False
        return False
    kwargs = {}
    if os.name == "nt":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flag:
            kwargs["creationflags"] = flag
    try:
        r = subprocess.run(
            [cmd, "-c", "import sys; sys.exit(0)"],
            capture_output=True,
            timeout=10,
            **kwargs,
        )
        ok = r.returncode == 0
    except Exception:
        ok = False
    _PY_USABLE_CACHE[cmd] = ok
    return ok

def _resolve_stdio_command(command: str, args: List[str]) -> Tuple[str, List[str]]:
    """command 不可用时按别名回落；返回 (command, args)。

    只处理 python 家族（py / python / python3）——它们最容易因平台差异或
    PATH 上的占位 stub 失效。其它命令原样返回，不替用户做主。
    """
    import shutil

    if not command:
        return command, args
    name = _normalize_stdio_command_name(command)
    if name not in _STDIO_COMMAND_FALLBACKS:
        return command, args

    if shutil.which(command) and _is_usable_python(command):
        return command, args

    for alt in _STDIO_COMMAND_FALLBACKS[name]:
        if not shutil.which(alt) or not _is_usable_python(alt):
            continue
        logger.warning(f"[MCP] 命令 '{command}' 不可用，回落到 '{alt}'")
        # py launcher 的 -3 / -3.x 对真实解释器无意义，一并剔除
        if name == "py" and args and _PY_LAUNCHER_VERSION_ARG_RE.fullmatch(str(args[0])):
            args = args[1:]
        return alt, args
    return command, args


# ── MCP stdio 子进程安全校验 ─────────────────────────────
# 参考 AstrBot(AGPL-3.0) core/agent/mcp_client.py 的 validate_mcp_stdio_config
# 设计移植（GPL-3.0-or-later 协议下的独立实现）：
#   1. 命令名白名单 — 只允许可信的运行时（python/node/deno/uv 等）拉起 MCP server
#   2. 危险命令黑名单 — 禁止用 shell / 网络 / 文件破坏类命令当 launcher
#   3. Shell 元字符检查 — 防止 command 字段里夹带 `;`/`>`/`$()` 等注入
#   4. 参数安全 — 禁止 inline 代码标志（python -c / node -e）、拒绝控制字符
# 校验在任何子进程 spawn 之前执行，失败时连接直接置 FAILED（不启动进程）。

# 允许作为 MCP stdio launcher 的命令（不含扩展名，小写比较）
_STDIO_ALLOWED_COMMANDS = frozenset(
    {
        "python",
        "python3",
        "py",
        "node",
        "npx",
        "npm",
        "pnpm",
        "yarn",
        "bun",
        "bunx",
        "deno",
        "uv",
        "uvx",
    }
)

# 明确禁止的 stdio launcher（shell / 网络 / 危险文件操作 / 提权 / 关机类）
_STDIO_DENIED_COMMANDS = frozenset(
    {
        "bash",
        "sh",
        "zsh",
        "fish",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "osascript",
        "open",
        "curl",
        "wget",
        "nc",
        "netcat",
        "telnet",
        "ssh",
        "scp",
        "sftp",
        "rm",
        "mv",
        "cp",
        "dd",
        "mkfs",
        "sudo",
        "su",
        "chmod",
        "chown",
        "kill",
        "killall",
        "pkill",
        "shutdown",
        "reboot",
        "poweroff",
        "halt",
        "docker",
        "podman",
    }
)

# 命令中出现的 shell 元字符：包含这些字符说明 command 本身不可信
# （注意：stdio MCP 的 command 是"可执行文件"字段，正常情况下不会含这些）
_STDIO_SHELL_META_RE = re.compile(r"[\r\n\x00;&|<>\`$]")

# python -c / node -e 等 inline 代码标志
_STDIO_INLINE_PYTHON_FLAGS = frozenset({"-c"})  # 只禁 -c；-m 合法（模块启动）
_STDIO_INLINE_JS_FLAGS = frozenset({"-e", "--eval", "-p", "--print", "eval"})


def _normalize_stdio_command_name(command: str) -> str:
    """归一化命令名为小写裸名（去路径、去 Windows 扩展名）

    "C:\\Python312\\python.exe" → "python"
    "uvx" → "uvx"
    "npx.cmd" → "npx"
    """
    name = command.strip().replace("\\", "/")
    name = name.rsplit("/", 1)[-1]
    lower = name.lower()
    for ext in (".exe", ".cmd", ".bat", ".com", ".ps1"):
        if lower.endswith(ext):
            lower = lower[: -len(ext)]
    return lower


def _validate_stdio_config(config: dict) -> str:
    """校验 stdio 型 MCP 配置，返回空串表示通过，否则返回错误原因。

    只对「含 command 字段的配置」做校验（stdio / http_from_stdio 都走子进程）；
    纯 url 型（sse/streamable http）不涉及本地子进程，直接放行。
    """
    command = config.get("command")
    if not command:
        return ""  # 无 command → 非 stdio（url 型），放行

    if not isinstance(command, str) or not command.strip():
        return "MCP stdio server 必须提供非空 command。"

    # 1) shell 元字符检查（command 字段本身不能被当成 shell 脚本执行）
    if _STDIO_SHELL_META_RE.search(command):
        return "MCP stdio command 含不安全的 shell 元字符（# 示例: `;` `&` `|` `>` `$()` 等）。"

    cmd_name = _normalize_stdio_command_name(command)

    # 2) 危险命令黑名单
    if cmd_name in _STDIO_DENIED_COMMANDS:
        return f"MCP stdio command `{cmd_name}` 被安全策略禁止。"

    # 3) 白名单
    if cmd_name not in _STDIO_ALLOWED_COMMANDS:
        allowed = ", ".join(sorted(_STDIO_ALLOWED_COMMANDS))
        return (
            f"MCP stdio command `{cmd_name}` 不在允许列表中。"
            f"允许的命令: {allowed}。建议改用 uvx / npx / python 等方式启动。"
        )

    # 4) args 校验：控制字符 + inline 代码标志
    args = config.get("args") or []
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return "MCP stdio args 必须为字符串列表。"

    for arg in args:
        if "\x00" in arg or "\r" in arg or "\n" in arg:
            return "MCP stdio args 不能包含控制字符（\\x00 / \\r / \\n）。"

    if cmd_name.startswith("python") or cmd_name == "py":
        if any(flag in args for flag in _STDIO_INLINE_PYTHON_FLAGS):
            return "MCP stdio Python server 禁止使用 `-c` inline 代码；应从模块或文件启动。"

    if cmd_name in {"node", "npx", "npm", "pnpm", "yarn", "bun", "bunx", "deno"}:
        if any(flag in args for flag in _STDIO_INLINE_JS_FLAGS):
            return "MCP stdio 禁止使用 inline eval 标志启动 server（应使用包或文件入口）。"

    return ""


# ── 插件路径占位符兜底解析 ──────────────────────────────
# PluginManager.get_mcp_servers() 已在读取 .mcp.json 时把 ${CLAUDE_PLUGIN_ROOT} /
# ${CLAUDE_PLUGIN_DATA} 占位符展开为绝对路径。但以下情况下配置可能以字面量占位符到达
# 启动层（导致子进程报 "can't open file '${CLAUDE_PLUGIN_ROOT}/...'"）：
#   1. 运行中的旧进程（热重载前加载的缓存）尚未失效；
#   2. 用户通过 UI 直接新增含占位符的服务器（未走 get_mcp_servers）；
#   3. 旧版打包产物（dist）不含展开逻辑。
# 在真正拉起子进程前做一次兜底解析，保证子进程永远拿到绝对路径。
#
# ${env.VAR} 展开：docs/mcp.md 的参考示例一直写着 headers 里用
# ${env.GITHUB_TOKEN}，但代码侧从未实现，该写法会带着字面量发往服务端，
# 鉴权必然失败。这里补上：命中环境变量则替换，未设置则保留原样，
# 让下游按字面量处理，便于识别是漏配而非静默变成空串。
_ENV_PLACEHOLDER = re.compile(r"\$\{env\.([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_placeholder(value: str) -> str:
    """把字符串中的 ${env.VAR} 替换为环境变量的值；未设置则原样保留。"""
    if not isinstance(value, str) or "${env." not in value:
        return value
    return _ENV_PLACEHOLDER.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)


def _expand_mcp_placeholder(value: str, plugin_root: Path) -> str:
    """展开单个字符串中的 ${CLAUDE_PLUGIN_ROOT} / ${CLAUDE_PLUGIN_DATA} / ${env.VAR}。"""
    if not isinstance(value, str) or not value:
        return value
    root = plugin_root.as_posix()
    data = (plugin_root / "data").as_posix()
    normalized = value.replace("\\", "/")
    # 先替换长的（DATA 含 ROOT 前缀），避免 ${CLAUDE_PLUGIN_ROOT}/data 被部分替换
    normalized = normalized.replace("${CLAUDE_PLUGIN_DATA}", data).replace("${CLAUDE_PLUGIN_ROOT}", root)
    return _expand_env_placeholder(normalized)


def _resolve_plugin_paths(config: dict) -> dict:
    """启动前兜底解析 config 中的占位符（防御旧缓存 / 热重载竞态 / UI 直增）。

    两类占位符分两条路：
    - ${CLAUDE_PLUGIN_ROOT} / ${CLAUDE_PLUGIN_DATA}：需经 config["_source"]
      反推 plugin_root，拿不到就跳过（原样返回）。
    - ${env.VAR}：只依赖进程环境变量，与插件根无关，任何时候都能展开。
    """
    source = config.get("_source", "")
    plugin_root = None
    if source and source.endswith(".json"):
        p = Path(source)
        if p.parent.exists():
            plugin_root = p.parent

    url = config.get("url", "")
    if plugin_root is None and not (isinstance(url, str) and "${LOCAL_MCP}" in url):
        fields = (url, *config.get("headers", {}).values())
        if not any(isinstance(value, str) and "${env." in value for value in fields):
            return config

    cfg = copy.deepcopy(config)
    # ${LOCAL_MCP}：宿主进程内 gateway 地址，端口 :0 运行时分配，连接前才确定
    if isinstance(url, str) and "${LOCAL_MCP}" in url:
        from ..runtime.local_mcp_gateway import get_gateway

        base = f"http://127.0.0.1:{get_gateway().port}/mcp"
        cfg["url"] = url.replace("${LOCAL_MCP}", base)
    if plugin_root is not None:
        cfg["command"] = _expand_mcp_placeholder(cfg.get("command", ""), plugin_root)
        cfg["args"] = [_expand_mcp_placeholder(a, plugin_root) for a in cfg.get("args", [])]
        cfg["url"] = _expand_mcp_placeholder(cfg.get("url", ""), plugin_root)
        cfg["env"] = {
            k: _expand_mcp_placeholder(v, plugin_root) if isinstance(v, str) else v
            for k, v in cfg.get("env", {}).items()
        }
        cfg["headers"] = {
            k: _expand_mcp_placeholder(v, plugin_root) if isinstance(v, str) else v
            for k, v in cfg.get("headers", {}).items()
        }
        return cfg

    # 无 plugin_root：至少把 env 占位符展开掉，避免字面量 "${env.X}" 发往服务端
    cfg["url"] = _expand_env_placeholder(cfg.get("url", ""))
    cfg["headers"] = {
        k: _expand_env_placeholder(v) if isinstance(v, str) else v for k, v in cfg.get("headers", {}).items()
    }
    return cfg


# ── MCP 凭据（API Key）存储与注入 ───────────────────────────
# .mcp.json 可声明 credential 段，让用户在设置界面直接填 Key 并一键打开申请页，
# 不必去配环境变量。形态与 Hana 的 connector.json 对齐：
#
#   "credential": {
#     "label": "API Key",           # 输入框前的标签（缺省 "Key"）
#     "placeholder": "sk-...",      # 输入框占位提示
#     "getUrl": "https://...",      # 「获取 Key」按钮打开的申请页；缺省不显示按钮
#     "inject": {
#       "type": "header",           #   header → 写成 headers[name]
#       "name": "Authorization",    #     header 名
#       "scheme": "Bearer"          #     可选前缀；缺省原样写入
#     },
#     "inject": {                   #   query → 追加为 URL 查询参数
#       "type": "query",
#       "name": "key"
#     },
#     "inject": {                   #   url → 整条端点由用户提供
#       "type": "url"
#     }
#   }
#
# 存储走 PluginConfigStore（与 OAuth token 同一处），键名 _mcp_cred_<server>。
# 同为明文存储，风险口径与 OAuth token 一致。
_CRED_KEY_PREFIX = "_mcp_cred_"


def credential_storage_key(server_name: str) -> str:
    """该 server 在插件 config.json 中的 Key 存储键。"""
    return f"{_CRED_KEY_PREFIX}{server_name}"


def get_credential(plugin_name: str, server_name: str) -> str:
    """读取已保存的 Key；无则空串。异常一律按「无凭据」处理，不阻断连接。"""
    if not plugin_name:
        return ""
    try:
        from ..dependencies import plugin_config_store

        raw = plugin_config_store.PluginConfigStore()._read_raw(plugin_name)
        val = raw.get(credential_storage_key(server_name))
        return val if isinstance(val, str) else ""
    except Exception as e:
        logger.debug(f"[MCP] 读取凭据失败 {plugin_name}/{server_name}: {e}")
        return ""


def set_credential(plugin_name: str, server_name: str, value: str) -> bool:
    """保存 Key；空串表示清除。"""
    if not plugin_name:
        return False
    try:
        from ..dependencies import plugin_config_store

        return plugin_config_store.PluginConfigStore().set_values(plugin_name, {credential_storage_key(server_name): value or ""})
    except Exception as e:
        logger.warning(f"[MCP] 保存凭据失败 {plugin_name}/{server_name}: {e}")
        return False


def _inject_credential(config: dict, cred: dict) -> dict:
    """把已保存的 Key 按 credential.inject 注入 config，返回新 dict。

    无 credential 声明或无已存 Key 时原样返回。优先级高于 ${env.VAR}：
    用户在界面显式填的 Key 应覆盖占位符。
    """
    if not isinstance(cred, dict):
        return config
    key = get_credential(_plugin_name_from_source(config), config.get("name", ""))
    if not key:
        return config

    cfg = copy.deepcopy(config)
    inject = cred.get("inject") or {}
    kind = inject.get("type", "header")

    if kind == "url":
        # 整条端点由用户提供（服务方签发的专属链接），Key 即 URL
        cfg["url"] = key
    elif kind == "query":
        name = inject.get("name") or "key"
        base, _, query = cfg.get("url", "").partition("?")
        # 剥掉同名旧参数与 ${cred.url} 占位，避免重复追加
        parts = [p for p in query.split("&") if p and not p.startswith(f"{name}=")] if query else []
        parts = [p for p in parts if p != "${cred.url}"]
        url = f"{base}?{'&'.join(parts)}" if parts else base
        sep = "&" if "?" in url else "?"
        cfg["url"] = f"{url}{sep}{name}={key}"
    else:
        header = inject.get("name") or "Authorization"
        scheme = inject.get("scheme")
        headers = dict(cfg.get("headers") or {})
        headers[header] = f"{scheme} {key}" if scheme else key
        cfg["headers"] = headers
    return cfg


def _resolve_mcp_credentials(config: dict) -> dict:
    """连接前注入 credential 声明的 Key（若用户已保存）。"""
    return _inject_credential(config, config.get("credential") or {})


def _find_unresolved_env(config: dict) -> list:
    """列出 config 的 url / headers 中仍未解析的 ${env.VAR} 变量名。

    供 _connect_single 在连接前预检：变量未设置时提前失败，避免远端把
    缺凭据响应成 200 + 业务错误 JSON，导致 mcp SDK 挂到超时才报错。
    """
    missing: list = []

    def _scan(value) -> None:
        if not isinstance(value, str):
            return
        for name in _ENV_PLACEHOLDER.findall(value):
            if name not in missing:
                missing.append(name)

    _scan(config.get("url"))
    for v in (config.get("headers") or {}).values():
        _scan(v)
    return missing


# ── MCP OAuth 支持 ────────────────────────────────────
# .mcp.json 里声明 "auth": {"type": "oauth", ...} 的 server 走 OAuth 授权码流程。
# 核心实现见 plugins/integrations/mcp_oauth/，这里只负责从 config 反推归属插件并取 provider。


def _plugin_name_from_source(config: dict) -> str:
    """从 config["_source"]（.mcp.json 路径）反推插件名，取不到返回空串。"""
    source = config.get("_source", "")
    if source and source.endswith(".json"):
        return Path(source.replace("\\", "/")).parent.name
    return ""


def _get_oauth_provider(config: dict):
    """按 config 里的 auth 声明取得 OAuthClientProvider；非 oauth 型返回 None。"""
    auth = config.get("auth")
    if not isinstance(auth, dict) or auth.get("type") != "oauth":
        return None

    from ..dependencies import oauth as _oauth_service

    plugin_name = _plugin_name_from_source(config)
    if not plugin_name:
        raise ValueError("OAuth 型 MCP 服务器必须来自插件（.mcp.json），无法确定 token 存储位置")

    return _oauth_service().get_provider(
        plugin_name,
        config.get("name", ""),
        config.get("url", ""),
        auth,
    )


def _is_loopback_url(url: str) -> bool:
    """是否本地回环地址。这类连接必须绕过系统代理。

    macOS 上 httpx 默认 trust_env=True，经 urllib.getproxies() 读到系统代理
    （实测 MacPacket 127.0.0.1:1082），连宿主进程内 gateway 的请求也被塞进代理，
    代理直接关连接 → RemoteProtocolError: Server disconnected without sending a response.
    """
    from urllib.parse import urlparse

    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "::1") or host.startswith("127.")

def _loopback_httpx_client_factory(headers=None, timeout=None, auth=None):
    """本地 MCP 连接专用的 httpx client：不读系统/环境代理。

    签名对齐 mcp.shared._httpx_utils.McpHttpClientFactory（1.28/1.30 均为
    (headers, timeout, auth)），供 streamablehttp_client / sse_client 注入。
    """
    import httpx

    kwargs: dict = {"follow_redirects": True, "trust_env": False}
    kwargs["timeout"] = timeout if timeout is not None else httpx.Timeout(30.0, read=300.0)
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx.AsyncClient(**kwargs)

def _http_client_kwargs(url: str) -> dict:
    """本地 URL 时注入绕代理的 client 工厂，外部 URL 保持 SDK 默认（走代理）。"""
    if _is_loopback_url(url):
        return {"httpx_client_factory": _loopback_httpx_client_factory}
    return {}

_HTTP_START_SECONDS = 15


@asynccontextmanager
async def _streamable_http(url: str, *, headers=None, auth=None, terminate_on_close=True):
    """新 SDK 由调用方管理 HTTP 客户端，旧 SDK 仍由工厂创建并回收。"""
    import httpx
    from mcp.client import streamable_http

    transport = getattr(streamable_http, "streamable_http_client", None)
    if transport is None:
        async with streamable_http.streamablehttp_client(
            url=url, headers=headers, auth=auth, terminate_on_close=terminate_on_close, **_http_client_kwargs(url)
        ) as streams:
            yield streams
        return

    async with httpx.AsyncClient(
        headers=headers,
        auth=auth,
        timeout=httpx.Timeout(30.0, read=300.0),
        follow_redirects=True,
        trust_env=not _is_loopback_url(url),
    ) as client:
        async with transport(url=url, http_client=client, terminate_on_close=terminate_on_close) as streams:
            yield streams


async def _read_http_output(stream: asyncio.StreamReader, ready: asyncio.Future[str | None]) -> None:
    """按块读取启动提示。地址只交付一次，此后继续排空日志，防止子进程阻塞在写管道。"""
    pattern = re.compile(r"""https?://[^\s"']+""")
    tail = b""
    try:
        while chunk := await stream.read(65536):
            if not ready.done():
                lines, _, pending = (tail + chunk).rpartition(b"\n")
                # 地址可能跨块。只解析完整行，超长提示最多保留末尾 64 KiB。
                tail = pending[-65536:]
                if match := pattern.search(lines.decode("utf-8", errors="replace")):
                    ready.set_result(match.group(0))
                    tail = b""
            # 即使子进程持续刷日志，启动超时和其他连接也应获得执行机会。
            await asyncio.sleep(0)
        if not ready.done():
            match = pattern.search(tail.decode("utf-8", errors="replace"))
            ready.set_result(match.group(0) if match else None)
    except Exception as exc:
        if not ready.done():
            ready.set_exception(exc)
        else:
            logger.debug(f"[MCP] 进程日志读取已结束: {exc}")


async def _probe_http(url: str, headers: Optional[dict], timeout: float = 8.0) -> tuple:
    """无 OAuth 的 HTTP 探活：发一次 initialize，只判可达与鉴权。

    Returns:
        ("ok" | "auth_expired" | "unreachable", detail)
    """
    import httpx

    from ..dependencies import provider as _provider_service

    request = _provider_service.build_probe_request(url)
    if headers:
        request.headers.update({str(k): str(v) for k, v in headers.items()})
    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=True, trust_env=not _is_loopback_url(url)
        ) as client:
            response = await client.send(request)
    except Exception as e:
        msg = str(e).strip()
        return "unreachable", f"{type(e).__name__}: {msg}" if msg else type(e).__name__
    if response.status_code in (200, 202):
        return "ok", ""
    if response.status_code in (401, 403):
        return "auth_expired", f"HTTP {response.status_code}（凭据无效）"
    return "unreachable", f"HTTP {response.status_code}"


class MCPServerConnection:
    """单个 MCP Server 的连接管理"""

    def __init__(self, name: str, config: dict):
        self.name = name
        self.config = config
        self.session: Optional[ClientSession] = None
        self.tools = ()
        # 状态机（供 UI 指示灯直接消费）
        self.state: str = MCPState.CONNECTING
        self.last_error: str = ""
        self.recovery_target: int | None = None
        self.recovery_attempted: int | None = None
        self.updated_at: float = time.time()
        # 持久 Task 管理（__aenter__/__aexit__ 在同一 Task 中）
        self._task: Optional[asyncio.Task] = None
        self._disconnect_event: Optional[asyncio.Event] = None
        self._ready_event: Optional[asyncio.Event] = None
        self._connect_error: Optional[Exception] = None
        self._stderr_path: Optional[str] = None
        # 调用队列：session 及底层 anyio stream 由 lifespan Task 创建，
        # 有 Task 亲和性。跨 Task 直接 await session.call_tool 会永久挂死
        # （实测同 Task 9.8s 成功、跨 Task 30s 超时无响应）。
        # 所有 session 操作必须经此队列丢回 lifespan Task 执行。
        self._loop: asyncio.AbstractEventLoop | None = None
        self._call_queue: Optional[asyncio.Queue] = None
        self._active_call: asyncio.Future | None = None

    @property
    def tools(self) -> tuple:
        return self._catalog[0]

    @tools.setter
    def tools(self, tools):
        # list_tools 每次全量替换。序列与索引一起发布，不缓存会话、权限或生成的 schema。
        items = tuple(tools)
        index = {tool.name: tool for tool in items}
        # 非规范目录可能同名。保留原始次序和全部候选，不能把歧义误判成唯一命中。
        self._catalog = (items, index if len(index) == len(items) else None)

    def submit_call(self, coro_factory) -> "asyncio.Future":
        """把一个 session 调用提交给 lifespan Task 执行，返回 awaitable future。

        Args:
            coro_factory: 无参可调用，返回协程。延迟到 lifespan Task 内
                才调用它，避免在提交方 Task 里提前创建协程对象。

        Returns:
            当前 MCP 事件循环的 Future。调用方可等待结果或取消本次调用。

        Raises:
            RuntimeError: 连接未就绪 / 队列不存在（已断开）
        """
        if (
            self._call_queue is None
            or self._loop is None
            or (self._disconnect_event is not None and self._disconnect_event.is_set())
        ):
            raise RuntimeError(f"服务器 '{self.name}' 未就绪，无法提交调用")
        future: asyncio.Future = self._loop.create_future()
        self._call_queue.put_nowait((coro_factory, future))
        return future

    def _close_calls(self) -> None:
        """在 MCP 循环上撤销尚未完成的调用，断开后的连接不再接收新任务。"""
        queue, self._call_queue = self._call_queue, None
        if self._active_call is not None:
            self._active_call.cancel()
        if queue is not None:
            while not queue.empty():
                _, future = queue.get_nowait()
                future.cancel()

    def set_state(self, state: str, error: str = "") -> None:
        """更新连接状态（mcp 事件循环线程调用）

        状态迁移时触发 PluginChanged hook（mcp_connected/mcp_failed/mcp_disconnected）：
        - CONNECTING 不触发（频繁且无语义价值）
        - 同态重复设置过滤（避免抖动重报）
        - CONNECTED 附带发现的 MCP 工具名列表（mcp_tools）
        - FAILED 附带错误信息（last_error）
        """
        prev = self.state
        self.state = state
        self.last_error = error
        self.updated_at = time.time()

        if prev == state:
            return  # 同态重复，不重复上报
        try:
            from ..dependencies import hook_events

            if state == MCPState.CONNECTED:
                context = {
                    "action": "mcp_connected",
                    "server_name": self.name,
                    "server_type": self.server_type,
                    "mcp_tools": [t.name for t in self.tools],
                }
                hook_events.trigger_plugin_changed_hook(context)
            elif state == MCPState.FAILED:
                hook_events.trigger_plugin_changed_hook(
                    {"action": "mcp_failed", "server_name": self.name, "error": error}
                )
            elif state == MCPState.DISABLED:
                hook_events.trigger_plugin_changed_hook({"action": "mcp_disconnected", "server_name": self.name})
            # CONNECTING → 不触发
        except Exception as e:
            logger.debug(f"[MCP] trigger mcp state hook failed: {e}")

    @property
    def server_type(self) -> str:
        return self.config.get("type", "stdio")

    @property
    def enabled(self) -> bool:
        return self.config.get("enabled", True)


def _mcp_enabled() -> bool:
    from ..dependencies import base_settings

    return bool(base_settings().mcp_enabled.value)


def _connection_feedback(name: str, error: str, *, on_demand: bool, config=None) -> str:
    """只向助手和提示条发送可操作的说明，避免回显 URL、凭据或子进程输出。"""
    if "用户拒绝" in error or "安全策略拒绝" in error:
        return "MCP 启动请求已被拒绝，请停止尝试，等待用户主动要求。"
    if "配置已变更" in error or "启动已取消" in error:
        return "MCP 配置已变更或启动已取消，请停止尝试。"
    if "未提供 MCP 启动确认能力" in error or "无法完成启动确认" in error:
        return "未完成启动确认，请用户在桌面检查 MCP 设置，暂勿重试。"

    recovery = mcp_recovery.Recovery.for_server(config) if mcp_recovery.auth_failure(error) else None
    detail = error.casefold()
    if recovery:
        hint = {
            "oauth": "需要重新授权。请在浏览器完成授权，成功后会重新连接。",
            "key": "请在申请页获取 API Key，回到此服务填写。保存后会重新连接。",
            "input": "请在服务设置中填写 API Key，保存后会重新连接。",
        }[recovery.action]
    elif "环境变量未设置" in error:
        hint = "请检查服务需要的环境变量。"
    elif any(key in detail for key in ("凭据", "授权", "401", "403", "unauthorized", "forbidden")):
        hint = "请检查密钥或重新授权。"
    elif any(key in detail for key in ("超时", "timeout", "timed out")):
        hint = "连接超时，请检查网络和服务是否正常运行。"
    elif any(key in detail for key in ("no such file", "enoent", "启动命令", "找不到")):
        hint = "请检查启动命令和程序安装路径。"
    else:
        hint = "请检查服务配置和运行状态。"
    if on_demand or recovery:
        try:
            from ..dependencies import dispatch, mcp_confirm_bar

            if mcp_confirm_bar and dispatch.frontend_attached():
                if recovery:
                    mcp_confirm_bar.notify_connection_failure(name, hint, recovery)
                else:
                    mcp_confirm_bar.notify_connection_failure(name, hint)
        except Exception as exc:
            logger.debug(f"[MCP] 无法显示连接提示：{exc}")
    if recovery:
        return (
            f"MCP「{name}」连接失败。{hint}请用户点击桌面授权提示，未看到提示时在「能力管理 → MCP」检查。"
            "不要在聊天中索取密钥。等待用户完成操作，勿重复连接或重放业务调用。"
        )
    return (
        f"MCP「{name}」连接失败。{hint}请告知用户在「能力管理 → MCP」中检查，"
        "不要在聊天中索取密钥。等用户确认修复后再重试，可先继续其他工作。"
    )


def matching_tools(conn, names):
    """查当前目录，旧连接对象和含重复名称的目录沿用顺序匹配。"""
    if isinstance(conn, MCPServerConnection):
        items, index = conn._catalog
        if index is not None:
            for name in names:
                tool = index.get(name)
                if tool is not None and tool.name == name:
                    yield tool
            return
    else:
        items = conn.tools
    for tool in items:
        if tool.name in names:
            yield tool


class _MCPEventLoop(asyncio.EventLoop):
    """记录 SDK 在本循环为 stdio 创建的进程，避免全局替换 SDK 或扫描系统进程。"""

    def __init__(self, lifespans):
        super().__init__()
        self._lifespans = lifespans
        self._stdio = {}

    async def subprocess_exec(self, protocol_factory, program, *args, **kwargs):
        task = asyncio.current_task()
        conn = self._lifespans.get(task)
        transport, protocol = await super().subprocess_exec(protocol_factory, program, *args, **kwargs)
        if task is not None and conn is not None and conn.server_type == "stdio":
            self._stdio[task] = transport, kwargs.get("start_new_session", False)
            task.add_done_callback(self._forget_stdio)
        return transport, protocol

    def _forget_stdio(self, task):
        # 启动器已退出也可能留下同组后代，尤其是 npx/uvx 等包装命令。
        self.signal_stdio(task, force=True)
        self._stdio.pop(task, None)

    def signal_stdio(self, task, *, force):
        if task not in self._stdio:
            return
        transport, own_group = self._stdio[task]
        exited = transport.get_returncode() is not None
        if own_group:
            from .child_process import signal_group

            signal_group(transport.get_pid(), force=force, leader_exited=exited)
        elif not exited:
            try:
                # Windows 的进程树由 SDK 自己持有的 Job 一并回收。
                if force:
                    transport.kill()
                else:
                    transport.terminate()
            except ProcessLookupError:
                pass


class MCPClientManager:
    """
    MCP 客户端管理器（全局单例）

    所有异步 MCP 操作在专用后台线程的持久事件循环中执行。
    每个服务器连接由一个持久 asyncio.Task 管理：
    - Task 内部用 async with 持有 transport + session
    - 断开时设置 Event 信号，Task 自然退出 async with 块
    - 确保 __aenter__ / __aexit__ 在同一 Task 中执行
    """

    TOOL_PREFIX = "mcp__"

    _instance = None
    _ref_count = 0
    _instance_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "MCPClientManager":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = MCPClientManager()
        return cls._instance

    def __init__(self):
        if MCPClientManager._instance is not None and MCPClientManager._instance is not self:
            raise RuntimeError("请使用 MCPClientManager.get_instance() 获取单例")

        # 注册表：保存所有已尝试过的 server（含失败/断开态），
        # 这样 UI 才能区分"启动中/失败/关闭"，而不是统统显示"未连接"。
        self._connections: Dict[str, MCPServerConnection] = {}
        self._connected = False

        # 按 name 加锁：同一 server 只允许一个进行中的连接/断开操作
        self._busy_names: set = set()
        self._busy_lock = threading.Lock()

        # 临时开启的服务器名（模型按需 mcp_manage(action="enable") 建立，
        # 用完 action="disable" 回收）。纯内存态：进程重启即清空，
        # 所以「重启后不会自动重连」是结构性保证，不依赖额外开关。
        # 语义：不进 get_tool_schemas_by_server() 的注入列表（config 仍为
        # enabled=false），但连接本身可用 tool_execute 中转调用；
        # _connect_all / disconnect_missing 的孤儿清理必须豁免它。
        self._ephemeral: set = set()
        # 只在本次运行中索引已成功连接过的按需工具，不保留参数和连接配置。
        self._discovery_index: dict[str, tuple[int, tuple]] = {}
        # 全局 connect_all 去重：多窗口同时启动时只允许一次全量连接
        self._connect_all_running = False
        # 全量连接正在占用的服务器名（登记进 _busy_names，
        # 防止 connect_server_background 在启动路径连接中时踩踏杀进程）
        self._connect_all_names: set = set()

        # 保护 _connections / _connected 多线程访问（UI 线程 + 事件循环线程）
        self._lock = threading.Lock()

        # 探活结果（仅内存）：name → {"state": ok/auth_expired/unreachable,
        # "detail": str, "probed_at": float}。不进 _connections，避免污染
        # 连接事实与孤儿清理；_probe_last_at 控制批次 TTL。
        self._probes: Dict[str, dict] = {}
        self._probe_last_at = 0.0
        self._probe_thread: Optional[threading.Thread] = None

        # 专用后台线程 + 持久事件循环
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        # 读取目录、权限和离线索引不需要导入 SDK 或占用事件循环。
        self._startup_lock = threading.Lock()
        self._shutdown = threading.Event()
        self._stop_requested = asyncio.Event()
        # 只在 MCP 循环上增删。热断开会先从连接表摘除，进程尚未必已回收。
        self._lifespans: dict[asyncio.Task, MCPServerConnection] = {}

    def _ensure_loop(self):
        with self._startup_lock:
            if self._shutdown.is_set():
                raise RuntimeError("MCP 已关闭")
            if self._thread is None:
                self._start_loop()
            loop = self._loop
            if loop is None or loop.is_closed() or self._shutdown.is_set():
                raise RuntimeError("MCP 事件循环未运行")
            return loop

    def _start_loop(self):
        # 后台事件循环线程启动前先完成 mcp 首次导入：否则它会与插件加载
        # （bili-scroll 导入期 import mcp.server.fastmcp）并发首导，触发
        # _ModuleLock('mcp.server') 死锁。见 services/mcp_sdk_bootstrap。
        try:
            from ..runtime.mcp_sdk_bootstrap import ensure_warmup

            ensure_warmup(timeout=8.0)
        except Exception:
            pass
        if self._shutdown.is_set():
            raise RuntimeError("MCP 已关闭")
        self._loop_ready = threading.Event()

        def _run():
            loop = self._loop = _MCPEventLoop(self._lifespans)
            asyncio.set_event_loop(loop)
            self._loop_ready.set()
            try:
                if not self._shutdown.is_set():
                    loop.run_until_complete(self._stop_requested.wait())
                # 仍在原事件循环内退出各自的 async with，不能让 Qt 线程直接关闭传输。
                loop.run_until_complete(self._drain_at_exit())
            finally:
                loop.close()

        self._thread = threading.Thread(target=_run, name="mcp-eventloop", daemon=True)
        self._thread.start()
        self._loop_ready.wait(timeout=5)
        logger.info("[MCP] 后台事件循环已启动")

    def _run_async(self, coro, timeout: Optional[float] = 60):
        """在后台事件循环中执行协程，同步等待结果

        Args:
            coro: 协程对象
            timeout: 超时时间（秒），默认 60 秒；传 None 表示不设外层超时
                     （用于 connect_all —— 内层每个 server 各自有超时，
                     外层再叠一个 60s 会在服务器较多时提前放弃并误报失败）

        Returns:
            协程执行结果

        Raises:
            TimeoutError: 执行超时
            RuntimeError: 事件循环未运行
        """
        try:
            future = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())
        except BaseException:
            coro.close()
            raise
        try:
            return future.result(timeout=timeout)
        except asyncio.TimeoutError:
            if future.done():
                # 上游自己抛出的超时与等待后台循环超时是同一异常类型。
                raise
            # 必须真正 cancel，不能只放弃等待。否则协程仍挂在后台循环里
            # 继续跑（典型：MCP session.call_tool 等读流），变成孤儿协程，
            # 它持有的 stream 引用会把 lifespan TaskGroup 拖崩。
            future.cancel()
            raise TimeoutError(f"协程执行超时（{timeout}秒）")
        except asyncio.CancelledError:
            # 🛡️ 透传取消信号，不拦截
            # 强制停止对话时 asyncio 会抛出 CancelledError（Python 3.11+ 是 BaseException），
            # 必须透传而非捕获，否则取消语义丢失并导致 Qt 事件循环收到未预期异常。
            raise
        except ExceptionGroup as e:
            # 处理 ExceptionGroup（Python 3.11+）
            raise _extract_real_error(e)
        except Exception as e:
            raise _extract_real_error(e)

    # ── 连接生命周期（持久 Task 模式）──────────────

    async def _server_lifespan(self, conn: MCPServerConnection) -> None:
        """
        连接生命周期 — 在专属 Task 中运行。

        用 async with 管理 transport 和 session，
        保证 __aenter__/__aexit__ 在同一 Task 中执行。
        断开时通过 _disconnect_event 信号自然退出。
        """
        ready, closing = conn._ready_event, conn._disconnect_event
        if ready is None or closing is None:
            raise RuntimeError("MCP 连接尚未初始化")
        server_type = conn.server_type
        # 调用循环：单独 Task，但在本 lifespan Task 的 scope 内创建，
        # 因此与 session 同属一个 anyio TaskGroup，满足 stream 的 Task 亲和性。
        call_loop_task = asyncio.ensure_future(self._call_loop(conn), loop=self._loop)
        try:
            if server_type == "stdio":
                await self._lifespan_stdio(conn)
            elif server_type == "sse":
                await self._lifespan_sse(conn)
            elif server_type == "http":
                # 如果 http 类型但含有 command 字段(无预设 URL)，需要先启动进程获取 URL
                if conn.config.get("command"):
                    await self._lifespan_http_from_stdio(conn)
                else:
                    await self._lifespan_http(conn)
            else:
                conn._connect_error = ValueError(f"不支持的 MCP 服务器类型: {server_type}")
                ready.set()
        except asyncio.CancelledError:
            if not ready.is_set():
                conn._connect_error = RuntimeError("MCP 启动已取消")
                ready.set()
            logger.debug(f"[MCP] 服务器 '{conn.name}' 的生命周期 Task 被取消")
        except Exception as e:
            if not ready.is_set():
                # 尝试从 ExceptionGroup 中提取真实错误信息
                actual = _extract_real_error(e)
                conn._connect_error = actual
                ready.set()
            elif not closing.is_set():
                # 已就绪后才异常 → 运行中掉线，标记失败让指示灯转红
                # anyio TaskGroup 会把真实异常包成 ExceptionGroup，str(e) 只有
                # "unhandled errors in a TaskGroup (N sub-exception)"，
                # 真实原因（stream closed / read timeout / auth 失败）全在子异常里。
                # 必须先提取再记日志，否则掉线原因不可诊断。
                actual = _extract_real_error(e)
                logger.warning(f"[MCP] 服务器 '{conn.name}' 运行中断开: {type(actual).__name__}: {actual}")
                conn.set_state(MCPState.FAILED, f"运行中断开: {actual}")
        finally:
            # 调用循环先停，避免 session 已置空后它还去碰
            conn._close_calls()
            if not call_loop_task.done():
                call_loop_task.cancel()
            was_connected = conn.state == MCPState.CONNECTED
            conn.session = None
            conn.tools = []
            if not ready.is_set():
                conn._connect_error = RuntimeError("MCP 在初始化完成前已退出")
                ready.set()
            if not closing.is_set():
                if was_connected:
                    detail = _read_stderr_tail(conn._stderr_path)
                    conn.set_state(MCPState.FAILED, f"服务器进程意外退出{(': ' + detail) if detail else ''}")
                # 掉线时同步更新总状态，其他仍然健康的服务继续保持连接。
                with self._lock:
                    self._connected = any(c.state == MCPState.CONNECTED for c in self._connections.values())
            await asyncio.gather(call_loop_task, return_exceptions=True)
            logger.info(f"[MCP] 已断开服务器 '{conn.name}'")

    async def _call_loop(self, conn: MCPServerConnection) -> None:
        """在 lifespan Task 的 scope 内消费调用队列。

        为什么需要它：ClientSession 及其底层 anyio memory stream 由
        lifespan Task 创建，有 Task 亲和性。call_tool_sync 来自 ToolResources
        所在线程，经 run_coroutine_threadsafe 会把协程丢进一个新 Task；
        在新 Task 里 await session.call_tool 会永久挂死（实测同 Task 9.8s
        成功、跨 Task 30s 无响应超时）。因此所有 session 操作都必须在这里执行。

        队列项为 (coro_factory, future)：coro_factory 延迟到本 Task 内调用，
        避免在提交方 Task 提前创建协程对象导致 "coroutine was never awaited"。

        每次调用单独起 Task 执行，调用方取消 future 时能把取消传播进去，
        避免 session.call_tool 变成挂在读流上的孤儿协程拖崩 lifespan。
        """
        queue = conn._call_queue
        if queue is None:
            return
        while conn._call_queue is queue:
            coro_factory, future = await queue.get()
            if future.done():
                continue

            async def _run(factory=coro_factory, request=future):
                if request.cancelled() or conn._call_queue is not queue:
                    raise asyncio.CancelledError
                return await factory()

            conn._active_call = future
            task = asyncio.create_task(_run())

            def _propagate_cancel(f, t=task):
                if f.cancelled() and not t.cancelling():
                    t.cancel()

            future.add_done_callback(_propagate_cancel)

            try:
                result = await task
            except asyncio.CancelledError:
                future.cancel()
                # 单次调用取消后继续接单，连接的消费任务被取消时必须退出。
                if (consumer := asyncio.current_task()) is not None and consumer.cancelling():
                    raise
            except Exception as e:
                if not future.done():
                    future.set_exception(_extract_real_error(e))
            else:
                if not future.done():
                    future.set_result(result)
            finally:
                conn._active_call = None

    async def _confirm_launch(self, conn: MCPServerConnection, command: str, args: list) -> None:
        """在执行本次启动命令前等待用户决定。连接超时或取消会一并撤销弹窗。"""
        from ..execution.mcp_lsp_safety import (
            clear_pending_confirm,
            config_hash,
            confirm_by_key,
            derive_gate_key,
            gate_server_launch,
            plugin_from_source,
            server_key,
        )

        source = conn.config.get("_source")
        plugin = plugin_from_source(source)
        argv = [command, *args]
        verdict = gate_server_launch("mcp", plugin, conn.name, argv, source=source, command=command)
        if verdict == "proceed":
            return
        if verdict == "denied":
            raise PermissionError("启动命令或参数被 MCP 安全策略拒绝")

        key = server_key("mcp", plugin, conn.name, config_hash(command, argv))
        try:
            decision = await self._ask_launch_consent(conn.name, argv, source)
            if decision == "deny":
                confirm_by_key(key, allow=False)
                raise PermissionError("用户拒绝了本次 MCP 启动。请等待用户再次要求使用此服务器。")
            if decision not in ("once", "always"):
                raise PermissionError("当前无法完成启动确认，请在桌面设置 → MCP 连接器中重新开启")
            latest = next((s for s in self._configured_servers() if s.get("name") == conn.name), None)
            if (
                latest is None
                or latest.get("_source") != source
                or latest.get("type", "stdio") != conn.server_type
                or not _mcp_enabled()
                or latest.get("enabled", True) != conn.enabled
                or latest.get("onDemand", False) != conn.config.get("onDemand", False)
                or derive_gate_key("mcp", conn.name, latest) != key
            ):
                raise PermissionError("等待确认期间 MCP 配置已变更，请按当前配置重新开启")
            if decision == "always":
                confirm_by_key(key, allow=True)
        finally:
            clear_pending_confirm(key)

    @staticmethod
    async def _ask_launch_consent(name, argv, source):
        """工作进程只等待桌面用户的回执，断线或超时均拒绝启动。"""
        from drifox_zero.application import notification
        from ..dependencies import dispatch, mcp_confirm_bar, mcp_launch_consent

        if dispatch.frontend_attached() and mcp_confirm_bar:
            return await mcp_confirm_bar.ask_mcp_launch(name, argv, source)
        if mcp_launch_consent:
            loop = asyncio.get_running_loop()
            outcome = loop.create_future()

            def settled(decision):
                def deliver():
                    if not outcome.done():
                        outcome.set_result(decision)

                try:
                    loop.call_soon_threadsafe(deliver)
                except RuntimeError:
                    pass

            try:
                cancel = mcp_launch_consent(name, argv, source, notification(settled))
            except (LookupError, PermissionError, RuntimeError, OSError) as exc:
                raise PermissionError("未提供 MCP 启动确认能力") from exc
            if not callable(cancel):
                raise PermissionError("未提供 MCP 启动确认能力")
            try:
                return await asyncio.wait_for(outcome, timeout=120)
            finally:
                try:
                    cancel()
                except (ConnectionError, OSError, RuntimeError, PermissionError):
                    pass
        # 无 UI 或远端断线不会默认放行。
        raise PermissionError("未提供 MCP 启动确认能力")

    @staticmethod
    async def _serve_session(conn: MCPServerConnection, read_stream, write_stream) -> None:
        """三种传输按同一顺序发布工具目录和就绪信号，已停用的连接不能重新就绪。"""
        from mcp.client.session import ClientSession

        ready, closing = conn._ready_event, conn._disconnect_event
        if ready is None or closing is None:
            raise RuntimeError("MCP 连接尚未初始化")
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            if closing.is_set():
                return
            result = await session.list_tools()
            if closing.is_set():
                return
            conn.session = session
            conn.tools = result.tools
            ready.set()
            await closing.wait()

    async def _lifespan_stdio(self, conn: MCPServerConnection) -> None:
        command = conn.config.get("command", "")
        args = list(conn.config.get("args") or [])
        # 跨平台回落：Windows py launcher 在 mac/linux 不存在，审计门禁用实际命令
        command, args = _resolve_stdio_command(command, args)
        env = conn.config.get("env")

        await self._confirm_launch(conn, command, args)

        from mcp.client.stdio import StdioServerParameters, stdio_client

        # 显式继承完整父进程环境（代理/证书/镜像源），否则 npx、uvx 常拉包失败
        params = StdioServerParameters(command=command, args=args, env=_build_stdio_env(env))

        # 子进程 stderr 落盘，失败时可回读真实报错（打包后无控制台，否则信息全丢）
        conn._stderr_path = _stderr_log_path(conn.name)
        errlog = None
        try:
            if conn._stderr_path:
                # 每次连接截断，避免日志无限增长且只保留本次启动的错误
                errlog = open(conn._stderr_path, "w", encoding="utf-8", errors="replace")
        except OSError as e:
            logger.debug(f"[MCP] '{conn.name}' 无法打开 stderr 日志: {e}")
            errlog = None

        try:
            client = stdio_client(params, errlog=errlog) if errlog else stdio_client(params)
            async with client as (read_stream, write_stream):
                await self._serve_session(conn, read_stream, write_stream)
        finally:
            if errlog:
                try:
                    errlog.close()
                except OSError:
                    pass

    async def _lifespan_sse(self, conn: MCPServerConnection) -> None:
        from mcp.client.sse import sse_client

        url = conn.config.get("url", "")
        headers = conn.config.get("headers")

        async with sse_client(url=url, headers=headers, **_http_client_kwargs(url)) as (read_stream, write_stream):
            await self._serve_session(conn, read_stream, write_stream)

    async def _lifespan_http(self, conn: MCPServerConnection) -> None:
        auth = _get_oauth_provider(conn.config)
        headers = conn.config.get("headers") if auth is None else None
        await self._use_http(conn, conn.config.get("url", ""), headers=headers, auth=auth)

    async def _use_http(self, conn: MCPServerConnection, url: str, **options) -> None:

        async with _streamable_http(url, **options) as (read_stream, write_stream, _):
            await self._serve_session(conn, read_stream, write_stream)

    async def _lifespan_http_from_stdio(self, conn: MCPServerConnection) -> None:
        """
        两阶段连接：先通过 stdio 启动服务器进程 -> 捕获 stdout 中的 URL -> 切换 HTTP 连接。

        适用场景：服务器使用 --transport http 参数，启动后输出 URL 到 stdout
        （如 @brave/brave-search-mcp-server --transport http）
        """
        from .child_process import attach_job, launch_options, reap_server

        command = conn.config.get("command", "")
        args = conn.config.get("args", [])
        env = conn.config.get("env")
        merged_env = _build_stdio_env(env)

        await self._confirm_launch(conn, command, args)

        logger.info(f"[MCP] '{conn.name}' 启动进程中获取 URL...")

        # 阶段一：启动进程并捕获 stdout（寻找 URL）
        process = await asyncio.create_subprocess_exec(
            command,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=merged_env,
            **launch_options(),
        )
        job = attach_job(process.pid)
        assert process.stdout is not None
        endpoint = asyncio.get_running_loop().create_future()
        output = asyncio.create_task(_read_http_output(process.stdout, endpoint))
        try:
            try:
                found_url = await asyncio.wait_for(endpoint, timeout=_HTTP_START_SECONDS)
            except TimeoutError as exc:
                raise TimeoutError(
                    f"启动服务器 '{conn.name}' 后未能在 stdout 中找到 URL（{_HTTP_START_SECONDS}秒超时），"
                    f"请确认服务器使用了正确的 --transport 参数"
                ) from exc
            if not found_url:
                raise RuntimeError(f"启动服务器 '{conn.name}' 后未能从输出中解析到 URL")
            found_url = found_url.rstrip("/,.;").replace("0.0.0.0", "127.0.0.1")
            await self._use_http(conn, found_url, terminate_on_close=False)
        finally:
            # 先回收进程，再停止读管道。已写满的管道也可能阻止 asyncio 的 wait 完成。
            try:
                await reap_server(process, job)
            finally:
                output.cancel()
                await asyncio.gather(output, return_exceptions=True)

    def connect_all_background(self, servers_config: List[dict], on_done=None) -> None:
        """后台连接所有 MCP 服务器（不阻塞 UI 线程）

        多窗口场景下每个窗口都会调用一次，这里做全局去重：
        已有一轮全量连接在进行中时直接跳过，避免后启动的窗口把
        前一个窗口刚连好的连接全部断掉（连接踩踏）。

        防热重载踩踏（2026-08）：把本轮全量连接的服务器名登记进
        _busy_names，使热重载路径的 connect_server_background 对同名
        服务器防重跳过——否则 _connect_all 与 _connect_single 并行连接
        同一服务器时，后者会 _disconnect_single 杀掉前者的子进程并取消
        其生命周期 Task，导致后台线程空等 90s、连接反复被杀重启。
        """
        with self._busy_lock:
            if self._connect_all_running:
                logger.debug("[MCP] 已有全量连接进行中，跳过重复请求")
                if on_done:
                    try:
                        on_done(0, len(servers_config), [])
                    except Exception:
                        pass
                return
            self._connect_all_running = True
            # 登记本轮占用的服务器名（enabled 且有名），期间单服务器连接被防重
            self._connect_all_names = {
                s.get("name") for s in servers_config if s.get("name") and s.get("enabled", True)
            }
            self._connect_all_names -= self._busy_names
            self._busy_names |= self._connect_all_names

        def _worker():
            try:
                # 外层不设超时：每个 server 内部各有超时，服务器多时叠加会误杀
                self._run_async(self._connect_all(servers_config), timeout=None)
            except Exception as e:
                logger.error(f"[MCP] 后台连接失败: {e}")
            finally:
                with self._busy_lock:
                    self._connect_all_running = False
                    # 释放本轮占用的服务器名，允许后续单服务器连接
                    self._busy_names -= self._connect_all_names
                    self._connect_all_names = set()
                if on_done:
                    with self._lock:
                        connected = sum(1 for c in self._connections.values() if c.state == MCPState.CONNECTED)
                        failed = [n for n, c in self._connections.items() if c.state == MCPState.FAILED]
                    enabled_total = sum(1 for s in servers_config if s.get("enabled", True))
                    try:
                        on_done(connected, enabled_total, failed)
                    except Exception as e:
                        logger.warning(f"[MCP] on_done 回调异常: {e}")

        threading.Thread(target=_worker, name="mcp-connect", daemon=True).start()
        logger.info("[MCP] 后台连接已启动")

    async def _connect_all(self, servers_config: List[dict]) -> None:
        """全量同步到目标配置（增量，不做"先全断再全连"）

        原实现开头执行 `_disconnect_all()`，多窗口各调一次时会把已连好的
        连接反复拆掉重建，是"服务经常起不来"的主要来源之一。
        """
        # 收集需要连接的服务器列表
        enabled_servers = []
        enabled_names = set()
        for server_cfg in servers_config:
            name = server_cfg.get("name", "")
            if not name:
                continue
            if not server_cfg.get("enabled", True):
                logger.debug(f"[MCP] 跳过已禁用的服务器: {name}")
                continue
            enabled_names.add(name)
            if self._connect_all_running and name not in self._connect_all_names:
                continue
            if server_cfg.get("command"):
                from ..execution.mcp_lsp_safety import derive_gate_key, is_session_denied

                if is_session_denied(derive_gate_key("mcp", name, server_cfg)):
                    continue
            enabled_servers.append(server_cfg)

        # 已被配置层打开（enabled=true）的服务器不再算临时：用户已把它转为常驻
        with self._lock:
            self._ephemeral -= enabled_names

        # 1) 断开已不在目标列表中的连接（配置被删除或被禁用）
        #    豁免临时开启的服务器：它们的 config.enabled 恒为 false，
        #    按配置名单判定会被当孤儿杀掉（全量连接/多窗口刷新時踩掉）。
        with self._lock:
            stale = [
                n
                for n, c in self._connections.items()
                if n not in enabled_names and c.session and n not in self._ephemeral
            ]
        for name in stale:
            try:
                await self._disconnect_single(name)
            except Exception as e:
                logger.warning(f"[MCP] 断开陈旧连接 '{name}' 失败: {e}")

        # 2) 跳过已连接且配置未变的 server（幂等，避免踩踏）
        pending = []
        for server_cfg in enabled_servers:
            name = server_cfg["name"]
            with self._lock:
                conn = self._connections.get(name)
            if conn and conn.state == MCPState.CONNECTED and conn.config == server_cfg:
                logger.debug(f"[MCP] '{name}' 已连接且配置未变，跳过")
                continue
            pending.append(server_cfg)

        if not pending:
            with self._lock:
                self._connected = any(c.state == MCPState.CONNECTED for c in self._connections.values())
            return

        # 3) 并行启动所有待连接的服务器
        tasks = {
            cfg["name"]: asyncio.create_task(
                self._connect_single(cfg["name"], cfg),
                name=f"mcp-connect-{cfg['name']}",
            )
            for cfg in pending
        }

        # 等待所有连接完成（每个任务内部各自超时，互不阻塞）
        for name, task in tasks.items():
            try:
                await task
            except Exception as e:
                logger.error(f"[MCP] 连接服务器 '{name}' 失败: {e}")

        # 从实际连接状态计算，避免全失败也显示已连接
        with self._lock:
            self._connected = any(c.state == MCPState.CONNECTED for c in self._connections.values())


    def connect_server_background(self, name: str, config: dict, on_done=None) -> None:
        """后台连接单个 MCP 服务器（不阻塞 UI）

        同一 name 只允许一个进行中的连接操作，重复请求被丢弃。
        """
        # 防重：同名服务器正在连接/断开中，跳过
        # on_done 必须在锁外调用：真实 UI 的 on_done 会 emit 信号触发主线程
        # InfoBar/刷新，若在持锁期间同步执行会拉长锁持有时间、干扰其他线程。
        with self._busy_lock:
            if name in self._busy_names:
                dup = True
            else:
                self._busy_names.add(name)
                dup = False
        if dup:
            logger.debug(f"[MCP] '{name}' 正在连接/断开中，跳过重复请求")
            if on_done:
                try:
                    on_done(name, False, "服务器正在操作中，请稍后重试")
                except Exception:
                    pass
            return

        # 同步预登记 CONNECTING，保证指示灯从点击那一刻就变黄并持续到出结果，
        # 而不是等后台线程真正进入 _connect_single 才有状态可读。
        with self._lock:
            conn = self._connections.get(name)
            if conn is None:
                conn = MCPServerConnection(name, config)
                self._connections[name] = conn
            conn.config = config
            conn.set_state(MCPState.CONNECTING)
            # 手动连接一开始，旧的探活结论就过期了（配置可能已改）
            self._probes.pop(name, None)

        def _worker():
            success = False
            error_msg = ""
            try:
                success, error_msg = self._run_async(self._connect_single(name, config), timeout=None)
            except Exception as e:
                error_msg = str(e)
                logger.error(f"[MCP] 热添加服务器 '{name}' 失败: {e}")
            finally:
                with self._busy_lock:
                    self._busy_names.discard(name)
                if on_done:
                    try:
                        on_done(name, success, error_msg)
                    except Exception as e:
                        logger.warning(f"[MCP] on_done 回调异常: {e}")

        threading.Thread(target=_worker, name="mcp-hot-add", daemon=True).start()

    # 连接超时（秒）。npx / uvx 首次冷启动需要联网拉包，30s 经常不够。
    DEFAULT_CONNECT_TIMEOUT = 90

    async def _connect_single(self, name: str, config: dict) -> tuple:
        """
        连接单个服务器：启动生命周期 Task 并等待就绪
        返回: (success: bool, error_msg: str)

        注意：无论成败，conn 都会登记进 self._connections，
        以便 UI 能读到 CONNECTING / FAILED 状态（而不是一律显示"未连接"）。
        """
        target = mcp_recovery.fingerprint(config)
        # 兜底解析插件路径占位符（防御旧缓存 / 热重载竞态 / UI 直增未展开的情况）
        config = _resolve_plugin_paths(config)

        # 注入用户在设置界面填的 Key（credential 声明），优先级高于 ${env.VAR}
        config = _resolve_mcp_credentials(config)

        # ── 已声明 credential 但用户还没填 Key 的预检 ────────────────────
        # 这类 server 的端点几乎都要求凭据。不拦的话，远端要么回 401，
        # 要么像高德那样回 200 + 业务错误 JSON —— 后者会让 mcp SDK 把
        # 响应当成"读流里的异常消息"而非抛错，最终挂到 90 秒超时才失败。
        # 直接说清楚去哪儿填，比等超时好。
        _cred = config.get("credential")
        reject = ""
        if mcp_recovery.managed(config) and (config.get("auth") or {}).get("type") == "oauth":
            from ..dependencies import oauth as _oauth_service

            plugin = _plugin_name_from_source(config)
            if plugin:
                token, expiry, refresh = _oauth_service().peek_expiry(plugin, name)
                if not token or (expiry is not None and expiry <= time.time() and not refresh):
                    reject = "授权已过期" if token else "未授权"
        elif isinstance(_cred, dict) and _cred and not get_credential(
            _plugin_name_from_source(config), config.get("name", "")
        ):
            label = _cred.get("label") or "Key"
            reject = f"未配置凭据：请在能力管理 → MCP 中为本服务器填写「{label}」"
        if reject:
            logger.warning(f"[MCP] 拒绝启动服务器 '{name}': {reject}")
            conn = MCPServerConnection(name, config)
            conn.set_state(MCPState.FAILED, reject)
            with self._lock:
                self._connections[name] = conn
            return False, reject

        # ── 未展开的 ${env.VAR} 预检 ────────────────────────────────────
        # 展开后 url / headers 里若还留着 ${env.X}，说明该环境变量没设。
        # 此时继续连只会拿到 401/400，或像高德那样返回 200 + 业务错误 JSON，
        # 而 mcp SDK 会把这类响应当成"读流里的一条异常消息"而非抛错，
        # 最终表现是挂住直到 connect timeout，用户看到一堆 pydantic 噪音。
        # 提前拦住，直接说缺哪个变量。
        _unresolved = _find_unresolved_env(config)
        if _unresolved:
            reject = f"环境变量未设置: {', '.join(_unresolved)}（配置中的 ${{env.*}} 占位符未解析）"
            logger.warning(f"[MCP] 拒绝启动服务器 '{name}': {reject}")
            conn = MCPServerConnection(name, config)
            conn.set_state(MCPState.FAILED, reject)
            with self._lock:
                self._connections[name] = conn
            return False, reject

        # 如果已存在，先断开（清理旧进程，避免端口/文件锁被占导致新进程起不来）
        with self._lock:
            existing = self._connections.get(name)
        if existing is not None:
            await self._disconnect_single(name)

        # ── stdio 安全校验：在 spawn 子进程之前拦截危险配置 ──
        # 只拦截含 command 的 stdio 型配置；url 型（sse/http）直接放行。
        # 放在断开旧连接之后：若新配置非法，旧连接已释放，登记 FAILED 供 UI 显示。
        if config.get("command"):
            reject = _validate_stdio_config(config)
            if reject:
                logger.warning(f"[MCP] 拒绝启动服务器 '{name}': {reject}")
                conn = MCPServerConnection(name, config)
                conn.set_state(MCPState.FAILED, reject)
                with self._lock:
                    self._connections[name] = conn
                return False, reject

        # 同名旧连接的回收可能跨过退出信号。禁止此后再启动进程。
        if self._shutdown.is_set():
            return False, "MCP 已关闭"
        conn = MCPServerConnection(name, config)
        conn.recovery_target = target
        conn._disconnect_event = asyncio.Event()
        conn._ready_event = asyncio.Event()
        conn._connect_error = None
        conn.set_state(MCPState.CONNECTING)

        # 立即登记，让 UI 指示灯在整个启动过程中保持黄色
        with self._lock:
            self._connections[name] = conn

        timeout = config.get("timeout") or self.DEFAULT_CONNECT_TIMEOUT

        # 调用队列与 loop 引用必须在 lifespan Task 启动前就位，
        # 否则 submit_call 可能在 Task 尚未开跑时就认为未就绪。
        conn._loop = self._loop
        conn._call_queue = asyncio.Queue()

        # 在后台事件循环中启动生命周期 Task
        conn._task = asyncio.ensure_future(self._server_lifespan(conn), loop=self._loop)
        self._lifespans[conn._task] = conn
        conn._task.add_done_callback(self._lifespans.pop)

        # 等待就绪或出错
        try:
            await asyncio.wait_for(conn._ready_event.wait(), timeout=timeout)
        except asyncio.CancelledError:
            # 发起连接的一方已放弃。只回收它创建的连接，不碰同名的新连接。
            conn._close_calls()
            conn._disconnect_event.set()
            conn.set_state(MCPState.DISABLED)
            conn._task.cancel()
            await asyncio.wait({conn._task}, timeout=5)
            raise
        except asyncio.TimeoutError:
            # 超时必须彻底回收子进程，否则残留进程会占住资源使下次启动失败
            conn._task.cancel()
            try:
                await asyncio.wait({conn._task}, timeout=5)
            except Exception:
                pass
            detail = _read_stderr_tail(conn._stderr_path)
            msg = f"连接服务器 '{name}' 超时（{timeout}秒）"
            if detail:
                msg += f"\n子进程输出: {detail}"
            conn.set_state(MCPState.FAILED, msg)
            logger.error(f"[MCP] {msg}")
            return False, msg

        if conn._disconnect_event.is_set():
            return False, "MCP 启动已取消"
        if not conn._connect_error and (conn._task.done() or conn._call_queue is None):
            # 就绪事件发出后，等候方真正恢复执行之前，服务也可能已经退出。
            conn._connect_error = RuntimeError(conn.last_error or "MCP 服务启动后已退出")
        if conn._connect_error:
            err = conn._connect_error
            # 尝试提取更友好的错误信息
            err_str = str(err) or err.__class__.__name__
            if "JSONRPC" in err_str and "Invalid JSON" in err_str:
                # 服务器 stdout 输出了非 JSON 内容 → 可能是 http/sse 服务器却用了 stdio 类型
                err_str += "（服务器输出了非 JSON 内容到 stdout，请检查配置类型是否正确）"
            detail = _read_stderr_tail(conn._stderr_path)
            if detail and detail not in err_str:
                err_str += f"\n子进程输出: {detail}"
            msg = f"连接服务器 '{name}' 失败: {err_str}"
            conn.set_state(MCPState.FAILED, msg)
            logger.error(f"[MCP] {msg}")
            return False, msg

        if self._shutdown.is_set():
            return False, "MCP 已关闭"
        conn.set_state(MCPState.CONNECTED)
        with self._lock:
            self._connected = True
            # 配置层本就开启（用户从 UI 打开了开关）→ 归常驻，不再算临时。
            # 漏这步会让 set_status 把它渲染成「临时开启」，误导模型去 disable。
            if config.get("enabled", True):
                self._ephemeral.discard(name)
        logger.info(f"[MCP] 已连接服务器 '{name}'，发现 {len(conn.tools)} 个工具")
        return True, ""

    # ── 断开连接 ──────────────────────────────────────


    def disconnect_server_background(self, name: str, on_done=None) -> None:
        """后台断开单个 MCP 服务器（不阻塞 UI）

        与 connect_server_background 共享一个锁，同名请求丢弃。
        """
        with self._busy_lock:
            if name in self._busy_names:
                logger.debug(f"[MCP] '{name}' 正在连接/断开中，跳过重复请求")
                if on_done:
                    try:
                        on_done(name)
                    except Exception:
                        pass
                return
            self._busy_names.add(name)

        def _worker():
            try:
                # keep_record：保留注册表条目并置 DISABLED，UI 显示黑色"已关闭"
                self._run_async(self._disconnect_single(name, keep_record=True))
            except Exception as e:
                logger.error(f"[MCP] 热断开服务器 '{name}' 失败: {e}")
            finally:
                with self._busy_lock:
                    self._busy_names.discard(name)
                if on_done:
                    try:
                        on_done(name)
                    except Exception as e:
                        logger.warning(f"[MCP] on_done 回调异常: {e}")

        # 手动关闭的服务器不再算临时（防残留幽灵状态：连接已断但 _ephemeral 里还留着，
        # 会让 list 把它渲染成「临时开启」并让孤儿清理跳过它）
        with self._lock:
            self._ephemeral.discard(name)

        threading.Thread(target=_worker, name="mcp-hot-disconnect", daemon=True).start()

    async def _disconnect_single(self, name: str, *, keep_record: bool = False) -> bool:
        """断开单个服务器

        ⚠️ 关键：绝不能在持有 self._lock（threading.Lock）时 await。
        事件循环线程持锁 await 期间会去调度其它协程，若那些协程 / UI 线程
        再去 `with self._lock` 就会阻塞住整个事件循环线程，导致锁永远不释放
        —— 事件循环彻底死锁，表现为 MCP 全部起不来且设置页卡死。
        这里改为：锁内只做摘取和标记，await 全部放到锁外执行。

        Args:
            keep_record: True 时保留注册表条目（仅置为 DISABLED），
                         供 UI 显示"已关闭"的黑色指示灯。
        """
        with self._lock:
            conn = self._connections.get(name)
            if not conn:
                return False
            if keep_record:
                conn.set_state(MCPState.DISABLED)
            else:
                self._connections.pop(name, None)
            task = conn._task
            disconnect_event = conn._disconnect_event
            conn.session = None
            conn.tools = []
            self._connected = any(c.state == MCPState.CONNECTED for c in self._connections.values())

        # ── 以下均在锁外执行 ──
        # 通知生命周期 Task 退出（走 async with 正常清理路径）
        conn._close_calls()
        if disconnect_event:
            disconnect_event.set()
        if conn._ready_event is not None and not conn._ready_event.is_set():
            conn._ready_event.set()

        # 取消 Task 作为备份（CancelledError 在 async with 内触发 __aexit__）
        if task and not task.done():
            task.cancel()
            # 等待 Task 完全退出，确保子进程释放资源（文件锁、端口等），
            # 避免热重载时旧进程未完全退出 → 新进程初始化失败。
            # 用 asyncio.wait 而非 wait_for：前者不会把 CancelledError 抛给调用方。
            try:
                await asyncio.wait({task}, timeout=5)
            except Exception as e:
                logger.debug(f"[MCP] 等待 '{name}' 生命周期退出异常: {e}")
        return True

    def disconnect_all_sync(self, *, keep_record: bool = True) -> None:
        """同步断开所有连接"""
        try:
            self._run_async(self._disconnect_all(keep_record=keep_record), timeout=None)
        except Exception as e:
            logger.warning(f"[MCP] 断开连接失败: {e}")

    def disconnect_all_background(self, on_done=None) -> None:
        """后台断开所有连接（不阻塞 UI）"""

        def _worker():
            try:
                self._run_async(self._disconnect_all())
            except Exception as e:
                logger.error(f"[MCP] 后台断开所有连接失败: {e}")
            finally:
                if on_done:
                    try:
                        on_done()
                    except Exception as e:
                        logger.warning(f"[MCP] on_done 回调异常: {e}")

        threading.Thread(target=_worker, name="mcp-disconnect-all", daemon=True).start()

    async def _disconnect_all(self, *, keep_record: bool = True) -> None:
        with self._lock:
            names = list(self._connections.keys())
        for name in names:
            try:
                await self._disconnect_single(name, keep_record=keep_record)
            except Exception as e:
                logger.error(f"[MCP] 断开服务器 '{name}' 失败: {e}")

        with self._lock:
            if not keep_record:
                self._connections.clear()
            self._connected = False
            # 全局断开也是临时开启的终结：清空集合，避免残留名字让后续
            # disconnect_missing 跳过不存在的连接 / list 渲染出错状态
            self._ephemeral.clear()

    def disconnect_missing(self, valid_names: set) -> None:
        """断开所有不在 valid_names 中的已注册连接

        用于热重载后清理：插件被删除 / .mcp.json 中服务器被移除 / 被禁用时，
        对应的子进程不会自动退出，需要显式断开，否则残留进程继续运行。
        """
        with self._lock:
            # 豁免临时开启项：它们不在 enabled 名单里，但用户/模型正在用。
            # ★ 必须跳过 DISABLED 记录：_disconnect_single(keep_record=True) 会保留
            # 连接记录并置 DISABLED（session=None、task 已退出），这类死记录长期留在
            # _connections 里；不跳过则每次热重载都把它们当孤儿重复点名、重复触发
            # mcp_disconnected hook，刷无意义的断开日志。
            # 判据不能用 c.session：CONNECTING 记录的 session 尚为 None，但背后
            # 有建连 task 与子进程，用 session 判活会漏掉这类真孤儿。
            orphans = [
                n
                for n, c in self._connections.items()
                if n not in valid_names and n not in self._ephemeral and c.state != MCPState.DISABLED
            ]
        if not orphans:
            return
        logger.info(f"[MCP] 热重载检测到 {len(orphans)} 个已失效连接，准备断开: {orphans}")
        for name in orphans:
            self.disconnect_server_background(name)

    # ── 工具 Schema ──────────────────────────────────

    def get_tool_schemas(self, include_ephemeral: bool = False) -> List[Dict]:
        """获取所有 MCP 工具的 OpenAI function calling schema

        include_ephemeral=False（默认）：只含常驻开启的服务器——常驻注入与
        token 估算必须用它，临时开启是纯内存态，进常驻列表就丢掉「零 token
        占用」的结构性保证。
        include_ephemeral=True：额外含临时开启（_ephemeral）的服务器。仅供
        tool_search 搜索面使用：临时开启后若上下文被压缩，模型必须能重新
        找回工具定义，否则那台服务器等于白开。
        """
        schemas = []
        for server_schemas in self.get_tool_schemas_by_server(
            include_ephemeral=include_ephemeral
        ).values():
            schemas.extend(server_schemas)
        return schemas

    def _schema_for(self, conn: MCPServerConnection, tool) -> Dict:
        return {
            "type": "function",
            "function": {
                "name": f"{self.TOOL_PREFIX}{conn.name}__{tool.name}",
                "description": tool.description or f"MCP tool: {tool.name}",
                "parameters": tool.inputSchema or {"type": "object", "properties": {}},
            },
        }

    def _schemas_of(self, conn: MCPServerConnection) -> List[Dict]:
        return [self._schema_for(conn, tool) for tool in conn.tools]

    def get_named_tool_schemas(self, names, *, include_ephemeral: bool = False) -> List[Dict]:
        """按全名查询已连接工具。每台目标服务只查一次，不保留跨调用的连接或权限快照。"""
        groups = {}
        for name in names:
            if parsed := self._parse_tool_name(name):
                server, local = parsed
                groups.setdefault(server, set()).add(local)
        schemas = []
        with self._lock:
            for server, wanted in groups.items():
                conn = self._connections.get(server)
                if not conn or not conn.session or not (conn.enabled or include_ephemeral and server in self._ephemeral):
                    continue
                if conn.name == server:
                    schemas.extend(self._schema_for(conn, tool) for tool in matching_tools(conn, wanted))
        return schemas

    def get_tool_schemas_by_server(self, include_ephemeral: bool = False) -> Dict[str, List[Dict]]:
        """按服务器分组获取 MCP 工具的 OpenAI function calling schema（设置卡逐行 token 估算用）

        默认只含 config.enabled 为真的服务器：临时开启（_ephemeral）的 config
        仍是关闭态，天然不进常驻工具列表，这是「省 token」的结构性保证。
        include_ephemeral=True 时把临时开启的也纳入（tool_search 搜索面用）。
        """
        by_server: Dict[str, List[Dict]] = {}
        with self._lock:
            items = list(self._connections.items())
            ephemeral = set(self._ephemeral) if include_ephemeral else set()
        for server_name, conn in items:
            if not conn.session:
                continue
            if not conn.enabled and server_name not in ephemeral:
                continue
            by_server.setdefault(server_name, []).extend(self._schemas_of(conn))
        return by_server

    # ── 工具调用 ──────────────────────────────────────

    def nested_target(self, name):
        """只允许已启用的精确全名，固定本次审批所对应的连接和工具。"""
        parsed = self._parse_tool_name(name)
        if not parsed:
            return None
        server, local = parsed
        with self._lock:
            conn = self._connections.get(server)
            if not conn or not conn.session or not (conn.enabled or server in self._ephemeral):
                return None
            if conn.name == server:
                for tool in matching_tools(conn, (local,)):
                    return self._schema_for(conn, tool)["function"], (name, conn.session, tool)
        return None

    def call_tool_sync(self, prefixed_name: str, arguments: dict, timeout: float = 60, *, expected=None) -> ToolResult:
        """同步调用 MCP 工具（供 ToolResources 调用）

        Args:
            prefixed_name: 带前缀的工具名（如 mcp__server__tool）
            arguments: 工具参数
            timeout: 超时时间（秒），默认 60 秒（原 120s，见 2026-07-22 perf）
        """
        try:
            options = {"expected": expected} if expected is not None else {}
            return self._run_async(self._call_tool(prefixed_name, arguments, **options), timeout=timeout)
        except TimeoutError as e:
            logger.error(f"[MCP] 调用工具 '{prefixed_name}' 超时（{timeout}s）: {e}")
            return ToolResult(False, error=f"MCP 工具调用超时（{timeout}秒），请稍后重试")
        except Exception as e:
            logger.error(f"[MCP] 调用工具 '{prefixed_name}' 失败: {e}")
            return ToolResult(False, error=f"MCP 工具调用失败: {e}")

    async def _call_tool(self, prefixed_name: str, arguments: dict, *, expected=None) -> ToolResult:
        parsed = self._parse_tool_name(prefixed_name)
        if not parsed:
            return ToolResult(False, error=f"无效的 MCP 工具名: {prefixed_name}")

        server_name, tool_name = parsed
        with self._lock:
            conn = self._connections.get(server_name)
        if not conn or not conn.session:
            return ToolResult(False, error=f"MCP 服务器 '{server_name}' 未连接。请用 mcp_manage 的 list 核对服务名，再用 enable 请求启动。")

        def failed(message):
            if mcp_recovery.auth_failure(message):
                cfg = next((s for s in self._configured_servers() if s.get("name") == server_name), None)
                if cfg and getattr(conn, "recovery_target", None) == mcp_recovery.fingerprint(cfg):
                    hint = _connection_feedback(server_name, message, on_demand=not cfg.get("enabled", True), config=cfg)
                    return ToolResult(False, error=hint + " 原操作结果未确认，请勿自动重复执行。")
                return ToolResult(False, error="MCP 凭据无效，请用户检查授权。请勿自动重复执行。")
            return ToolResult(False, error=message)

        # session 有 Task 亲和性，必须在 lifespan Task 内调用。
        # call_tool_sync 已在后台循环的独立 Task 里跑本协程，此处再经队列
        # 中转一次，让真正的 session.call_tool 落到 lifespan Task 上执行。
        async def _do_call():
            session = conn.session
            if session is None:
                return ToolResult(False, error=f"MCP 服务器 '{server_name}' 已断开")
            if expected is not None:
                current = self.nested_target(prefixed_name)
                if not current or session is not expected[1] or current[1][1] is not session or current[1][2] is not expected[2]:
                    return ToolResult(False, error="审批期间 MCP 工具已变更")
            if not _mcp_enabled():
                return ToolResult(False, error="MCP 总开关已关闭")
            # 已冻结的工具列表、排队调用都不能越过用户后来关闭的服务。
            source = getattr(conn, "config", {}).get("_source")
            if source:
                current_cfg = next((s for s in self._configured_servers() if s.get("name") == server_name), None)
                if not current_cfg or current_cfg.get("_source") != source or not (
                    current_cfg.get("enabled", True)
                    or (current_cfg.get("onDemand") is True and server_name in self.ephemeral_names())
                ):
                    return ToolResult(False, error="MCP 服务已关闭或配置已变更")
            result = await session.call_tool(tool_name, arguments)
            output, images = self._split_tool_content(result)

            # 有些状态接口将连接失败作为普通文本返回，即使 isError 为 false。
            # 仅处理状态查询的明确失败前缀，不把日志、搜索结果或正文中的报错误判为调用失败。
            if tool_name in ("get_addon_status", "get_connection_status", "get_status", "get_health", "health_check"):
                if re.match(
                    r"^\s*(?:error (?:checking|getting) (?:[\w -]{1,48} )?status:\s*)?"
                    r"(?:could not connect to|failed to connect to|unable to connect to|connection refused)\b",
                    output[:256], re.I,
                ) and not images:
                    if not mcp_recovery.auth_failure(output):
                        return ToolResult(False, error=output, data={"mcp_target_unavailable": True})
                    return failed(output)
            if result.isError:
                return failed(output)
            return ToolResult(True, content=output, image_data=images or None)

        try:
            # 已在后台事件循环内（call_tool_sync 用 run_coroutine_threadsafe 送进来），
            # 直接 await 队列 future 即可，无需再套一层线程桥。
            return await asyncio.wrap_future(conn.submit_call(_do_call))
        except asyncio.CancelledError:
            # 🛡️ 透传取消：调用方超时会 cancel 本协程，此时必须让
            # _call_loop 里那个仍在跑的 session.call_tool 也感受到取消，
            # 否则它会变成孤儿协程挂在读流上，最终把 lifespan TaskGroup 拖崩
            # （表现为「调用一次工具后连接就断」）。
            raise
        except Exception as e:
            logger.error(f"[MCP] 调用工具 '{prefixed_name}' 失败: {e}")
            return failed(str(e)) if mcp_recovery.auth_failure(e) else ToolResult(False, error=f"MCP 工具调用失败: {e}")

    # ── 辅助方法 ──────────────────────────────────────

    @staticmethod
    def _split_tool_content(result) -> tuple:
        """把 CallToolResult.content 拆成 (文本, 图片载荷列表)。

        用 type 字符串分派而非 isinstance，兼容不同 mcp SDK 小版本的类定义
        与 dict 形态内容块；Audio/ResourceLink/EmbeddedResource 本期不收。
        """
        text_parts: List[str] = []
        images: List[dict] = []
        for content in getattr(result, "content", None) or []:
            btype = content.get("type") if isinstance(content, dict) else getattr(content, "type", "")
            if btype == "text":
                val = content.get("text") if isinstance(content, dict) else getattr(content, "text", "")
                if val:
                    text_parts.append(str(val))
            elif btype == "image":
                data = content.get("data") if isinstance(content, dict) else getattr(content, "data", "")
                mime = (
                    content.get("mimeType")
                    if isinstance(content, dict)
                    else getattr(content, "mimeType", "image/png")
                )
                if data:
                    images.append({"mime": mime or "image/png", "data": data})
        output = "\n".join(text_parts) if text_parts else str(result)
        return output, images

    def _parse_tool_name(self, prefixed_name: str) -> Optional[tuple]:
        if not prefixed_name.startswith(self.TOOL_PREFIX):
            return None
        remainder = prefixed_name[len(self.TOOL_PREFIX) :]
        if "__" not in remainder:
            return None
        server_name, tool_name = remainder.split("__", 1)
        return server_name, tool_name

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._connected

    # ── 临时开启（模型按需启用，用完显式关闭）────────────

    def ephemeral_names(self) -> set:
        """当前处于临时开启状态的服务器名集合"""
        with self._lock:
            return set(self._ephemeral)

    def enable_ephemeral(self, name: str, *, recovery=None) -> Tuple[bool, object]:
        """临时开启按需服务器，或重试连接已启用的服务器（阻塞到连上或失败）

        与 UI 开关的区别：**不写 config.enabled**，只在内存连接表里建立连接，
        并登记进 _ephemeral。因此：
        - get_tool_schemas_by_server() 仍跳过它，常驻工具列表零占用；
        - _connect_all / disconnect_missing 的孤儿清理显式豁免它。

        Returns:
            (True, schemas)：schemas 为该服务器全部工具定义（供模型经
                tool_execute 中转调用）；
            (False, error)：失败原因（字符串）。
        """
        try:
            from ..dependencies import extensions_manager

            pm = extensions_manager()
            servers = pm.get_mcp_servers() if pm.is_initialized() else []
        except Exception:
            return False, "读取 MCP 配置失败，请检查能力管理中的 MCP 设置。"
        config = next((s for s in servers if s.get("name") == name), None)
        if config is None:
            return False, f"未找到名为 '{name}' 的 MCP 服务器配置（用 action=\"list\" 查看可用服务器名）"

        if not _mcp_enabled():
            return False, "MCP 总开关已关闭，请在能力管理中启用。"
        if recovery is not None and not recovery.valid(config):
            return False, "MCP 恢复请求已过期或配置已变更。"
        already_enabled = bool(config.get("enabled", True))
        if not already_enabled and config.get("onDemand") is not True:
            return False, f"服务器 '{name}' 已关闭。请在能力管理中选择「按需」或「常连」。"
        with self._lock:
            conn = self._connections.get(name)
            connected = conn is not None and conn.session is not None and conn.state == MCPState.CONNECTED
        if connected and recovery is None:
            if already_enabled:
                return False, (
                    f"'{name}' 已是常驻开启状态。未列出的工具可按服务名用 tool_search 查询。"
                )
            with self._lock:
                self._ephemeral.add(name)
            with self._lock:
                conn = self._connections.get(name)
                return True, self._schemas_of(conn) if conn is not None else []

        with self._busy_lock:
            if name in self._busy_names:
                return False, f"'{name}' 正在连接/断开中，请稍后重试"
            self._busy_names.add(name)
        # 先登记临时态：连接期间若其它入口触发 _connect_all / disconnect_missing，
        # 孤儿清理需能识别它是「正在被临时开启」而不是待清理的残留。
        with self._lock:
            self._ephemeral.add(name)
        try:
            # 仅重试远程握手，不重放已发出的工具操作，也不重复拉起本地进程。
            success, error = False, ""
            for attempt in range(2):
                try:
                    success, error = self._run_async(self._connect_single(name, config), timeout=None)
                except Exception as e:
                    success, error = False, str(e)
                if success or attempt or recovery or not mcp_recovery.retryable(config, error):
                    break
                time.sleep(0.35)
                latest = next((s for s in self._configured_servers() if s.get("name") == name), None)
                if latest != config or not mcp_recovery.managed(latest):
                    error = "配置已变更"
                    break
            if not success:
                with self._lock:
                    self._ephemeral.discard(name)
                    failed = self._connections.get(name)
                    if failed is not None and mcp_recovery.managed(config):
                        failed.recovery_attempted = mcp_recovery.fingerprint(config)
                if recovery:
                    return False, "更新凭据后仍无法连接，请检查服务状态。"
                return False, _connection_feedback(name, str(error or ""), on_demand=not already_enabled, config=config)
            # 配置层本就开启的服务器：救活后归常驻，不留在临时集合里
            if already_enabled:
                with self._lock:
                    self._ephemeral.discard(name)
            with self._lock:
                conn = self._connections.get(name)
                schemas = self._schemas_of(conn) if conn is not None else []
                if not already_enabled:
                    self._discovery_index[name] = (
                        self._discovery_key(config),
                        tuple(
                            (fn["name"], (fn.get("description") or "")[:120])
                            for fn in (schema["function"] for schema in schemas[:256])
                        ),
                    )
            logger.info(f"[MCP] '{name}' 临时开启成功，{len(schemas)} 个工具待中转调用")
            return True, schemas
        finally:
            with self._busy_lock:
                self._busy_names.discard(name)

    def disable_ephemeral(self, name: str) -> Tuple[bool, str]:
        """关闭模型临时开启的服务器（常驻开启的不受影响，防止误关用户配置）"""
        with self._lock:
            if name not in self._ephemeral:
                return False, (
                    f"'{name}' 不是临时开启的服务器，本工具不能关闭它。"
                    f"如需关闭常驻服务器，请用户在「能力管理 → MCP」中设置连接方式。"
                )
        with self._busy_lock:
            if name in self._busy_names:
                return False, f"'{name}' 正在连接/断开中，请稍后重试"
            self._busy_names.add(name)
        try:
            self._run_async(self._disconnect_single(name, keep_record=True), timeout=None)
        except Exception as e:
            logger.error(f"[MCP] 临时关闭 '{name}' 失败: {e}")
            return False, f"断开失败: {e}"
        finally:
            with self._busy_lock:
                self._busy_names.discard(name)
            with self._lock:
                self._ephemeral.discard(name)
        logger.info(f"[MCP] '{name}' 临时开启已关闭")
        return True, ""

    _discovery_key = staticmethod(mcp_recovery.fingerprint)

    def get_discovery_status(self) -> list[dict]:
        """离线提示只用于匹配，不作为已连接的可执行工具返回。"""
        if not _mcp_enabled():
            return []
        configured = {s["name"]: s for s in self._configured_servers() if s.get("name")}
        with self._lock:
            index = self._discovery_index.copy()
        result = []
        for row in self.get_status():
            name = row["name"]
            if row["connected"] or name not in configured or not (row["onDemand"] or row["enabled"]):
                continue
            entry = index.get(name)
            if row["onDemand"] and entry and entry[0] == self._discovery_key(configured[name]):
                row["search_terms"] = entry[1]
            result.append(row)
        return result

    def _configured_servers(self) -> List[dict]:
        """配置侧的 MCP 服务器全集（含从未建连的）。

        get_status 只反映内存连接表，而 enabled=false 的服务器在 _connect_all
        里被直接跳过、永不建连，于是它们在整个状态面（mcp_manage list、设置卡）
        上完全不可见——用户配了 12 个 HTTP MCP，工具却回答"没有任何 MCP 服务器
        配置"。配置来源必须由调用方合并进来，才能表达"配置全集 + 运行时状态"。
        """
        try:
            from ..dependencies import extensions_manager

            pm = extensions_manager()
            return list(pm.get_mcp_servers()) if pm.is_initialized() else []
        except Exception as e:
            logger.debug(f"[MCP] 读取配置侧服务器列表失败: {e}")
            return []

    # ── 探活（授权有效性）───────────────────────────────
    # 打开设置卡时对 http/sse 型服务（含 enabled=false）各发一次 initialize：
    # 关闭的服务同样是「已授权但 token 可能已烂」的重灾区，连接表里根本没有
    # 它们的条目，只能靠探活补上这个盲区。stdio 一律不探——那等于重新拉起
    # npx/uvx 子进程，冷启动代价不可接受。

    PROBE_TTL = 600.0
    PROBE_TIMEOUT = 8.0
    PROBE_CONCURRENCY = 3

    def clear_probe(self, name: str) -> None:
        """丢弃某个服务的探活结论（重新授权/解绑/配置变更后调用）。"""
        with self._lock:
            self._probes.pop(name, None)

    def probe_servers_background(self, force: bool = False) -> None:
        """后台探活一批服务。TTL 内或已有批次在跑时直接返回。"""
        if self._probe_thread is not None and self._probe_thread.is_alive():
            return
        now = time.time()
        with self._lock:
            if not force and now - self._probe_last_at < self.PROBE_TTL:
                return
            self._probe_last_at = now

        def _worker():
            try:
                self._run_async(self._probe_all(), timeout=None)
            except Exception as e:
                logger.warning(f"[MCP] 探活批次失败: {e}")

        self._probe_thread = threading.Thread(target=_worker, name="mcp-probe", daemon=True)
        self._probe_thread.start()

    @staticmethod
    def _is_probeable(cfg: dict) -> bool:
        if cfg.get("type") not in ("http", "sse"):
            return False
        config = _resolve_mcp_credentials(_resolve_plugin_paths(dict(cfg)))
        return bool(str(config.get("url") or "").strip())

    async def _probe_all(self) -> None:
        sem = asyncio.Semaphore(self.PROBE_CONCURRENCY)

        async def _one(cfg):
            async with sem:
                name = cfg.get("name", "")
                with self._busy_lock:
                    if name in self._busy_names:
                        return  # 正在连接/断开，连接态本身就是最新事实
                with self._lock:
                    conn = self._connections.get(name)
                if conn is not None and conn.state == MCPState.CONNECTED:
                    return  # 已连上就是活的，再探一遍纯属重复请求
                state, detail = await self._probe_one(cfg)
                with self._lock:
                    self._probes[name] = {
                        "state": state,
                        "detail": detail,
                        "probed_at": time.time(),
                    }
                logger.debug(f"[MCP] 探活 {name}: {state} {detail}")

        targets = [c for c in self._configured_servers() if self._is_probeable(c)]
        if not targets:
            return
        await asyncio.gather(*[_one(c) for c in targets], return_exceptions=True)

    async def _probe_one(self, cfg: dict) -> tuple:
        """单个服务探活，返回 (ok|auth_expired|unreachable, detail)。"""
        name = cfg.get("name", "")
        config = _resolve_mcp_credentials(_resolve_plugin_paths(dict(cfg)))
        url = str(config.get("url") or "").strip()
        if "${" in url:
            return "auth_expired", "未填写访问凭据"

        auth = config.get("auth")
        if isinstance(auth, dict) and auth.get("type") == "oauth":
            plugin = _plugin_name_from_source(config)
            if not plugin:
                return "unreachable", "OAuth 服务器缺少插件来源"
            from ..dependencies import oauth as _oauth_service
            from ..dependencies import provider as _provider_service

            oauth = _oauth_service()
            has_token, expires_at, has_refresh = oauth.peek_expiry(plugin, name)
            if not has_token:
                return "auth_expired", "未授权"
            if expires_at is not None and expires_at <= time.time() and not has_refresh:
                return "auth_expired", "授权已过期"
            provider = oauth.get_provider(plugin, name, url, auth)
            return await _provider_service.probe_authorized(url, provider, self.PROBE_TIMEOUT)

        headers = config.get("headers") if isinstance(config.get("headers"), dict) else {}
        return await _probe_http(url, headers, self.PROBE_TIMEOUT)

    def get_status(self) -> List[Dict]:
        # 注意：返回的 tools 必须带 mcp__{server}__ 前缀，与 get_tool_schemas() 保持一致，
        # 避免 LLM 从 mcp_manage 看到裸名后误用导致调用失败。
        #
        # 返回分两段：连接表里的条目（含 CONNECTING / FAILED / DISABLED，旧实现
        # 只返回成功的，UI 读不到"启动中"和"失败"）+ 配置里有但从未建连的占位
        # 条目（DISABLED）。只有这样才能表达"这个服务器存在，只是没开"。
        status = []
        seen: set = set()
        with self._busy_lock:
            busy_names = set(self._busy_names)
        with self._lock:
            items = list(self._connections.items())
            ephemeral = set(self._ephemeral)
            attempted = {name: getattr(conn, "recovery_attempted", None) for name, conn in items}
        for name, conn in items:
            seen.add(name)
            busy = name in busy_names or conn.state == MCPState.CONNECTING
            status.append(
                {
                    "name": name,
                    "type": conn.server_type,
                    "enabled": conn.enabled,
                    "ephemeral": name in ephemeral,
                    "connected": conn.session is not None and conn.state == MCPState.CONNECTED,
                    "state": MCPState.CONNECTING if busy and conn.state != MCPState.CONNECTED else conn.state,
                    "error": conn.last_error,
                    "busy": busy,
                    "tool_count": len(conn.tools),
                    "tools": [f"{self.TOOL_PREFIX}{name}__{t.name}" for t in conn.tools],
                }
            )
        # 配置有、连接表无 → 从未建连（多为 enabled=false 被 _connect_all 跳过）
        configured = {s["name"]: s for s in self._configured_servers() if s.get("name")}
        for name, cfg in configured.items():
            if not name or name in seen:
                continue
            status.append(
                {
                    "name": name,
                    "type": cfg.get("type", "stdio"),
                    "enabled": cfg.get("enabled", True),
                    "ephemeral": False,
                    "connected": False,
                    "state": MCPState.DISABLED,
                    "error": "",
                    "busy": False,
                    "tool_count": 0,
                    "tools": [],
                }
            )
        # 探活结果合并：授权失效优先于「已关闭」——关闭的 OAuth 服务也可能
        # token 早已过期，用户必须在打开前就看见；已连接/连接中仍以连接事实为准。
        with self._lock:
            probes = dict(self._probes)
        for item in status:
            current = configured.get(item["name"])
            item["configured"] = current is not None
            if current:
                item["enabled"] = bool(current.get("enabled", True))
            item["onDemand"] = bool(current and not item["enabled"] and current.get("onDemand") is True)
            probe = probes.get(item["name"]) or {}
            item["probe_state"] = probe.get("state", "")
            item["probe_error"] = probe.get("detail", "")
            item["probed_at"] = probe.get("probed_at", 0.0)
            if item["state"] in (MCPState.CONNECTED, MCPState.CONNECTING):
                continue
            if probe.get("state") == "auth_expired":
                item["state"] = MCPState.AUTH_EXPIRED
                item["error"] = probe.get("detail", "")
            elif probe.get("state") == "unreachable" and item["enabled"]:
                item["state"] = MCPState.FAILED
                item["error"] = probe.get("detail", "")
            # 启动或后台探活已失败，但本次尚未由助手请求恢复时才提示一次。
            if (
                current and item["state"] in (MCPState.FAILED, MCPState.AUTH_EXPIRED)
                and mcp_recovery.remote(current) and mcp_recovery.managed(current)
                and attempted.get(item["name"]) != mcp_recovery.fingerprint(current)
                and (mcp_recovery.retryable(current, item["error"]) or (
                    (item["state"] == MCPState.AUTH_EXPIRED or mcp_recovery.auth_failure(item["error"]))
                    and mcp_recovery.Recovery.for_server(current)
                ))
            ):
                item["can_recover"] = True
        return status

    # ── 引用计数（多窗口生命周期）──────────────────────

    def acquire(self):
        MCPClientManager._ref_count += 1
        logger.debug(f"[MCP] acquire, ref_count={MCPClientManager._ref_count}")

    def release(self):
        MCPClientManager._ref_count = max(0, MCPClientManager._ref_count - 1)
        logger.debug(f"[MCP] release, ref_count={MCPClientManager._ref_count}")
        if MCPClientManager._ref_count == 0 and self._connected and not self._shutdown.is_set():
            self.disconnect_all_sync()

    def begin_shutdown(self) -> None:
        """应用退出专用。先禁止新连接，再通知原循环并行收尾，不阻塞窗口关闭。"""
        if self._shutdown.is_set():
            return
        self._shutdown.set()
        loop = self._loop
        if loop and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._stop_requested.set)
            except RuntimeError:
                if not loop.is_closed():
                    raise

    async def _drain_at_exit(self) -> None:
        with self._lock:
            self._connections.clear()
            self._ephemeral.clear()
            self._connected = False

        # 就绪的连接先走协议关闭；握手中的任务还未等到 disconnect_event，需主动取消。
        # 同时通知所有连接，远程 DELETE 共用一次等待时间，本地进程独立回收。
        remote, local = set(), set()
        for task, conn in tuple(self._lifespans.items()):
            if task.done():
                continue
            conn.set_state(MCPState.DISABLED)
            conn._close_calls()
            if conn._disconnect_event is not None:
                conn._disconnect_event.set()
            if (conn._ready_event is None or not conn._ready_event.is_set()) and not task.cancelling():
                task.cancel()
            if conn.server_type == "stdio" or conn.config.get("command"):
                local.add(task)
            else:
                remote.add(task)
        if remote:
            _, pending = await asyncio.wait(remote, timeout=0.075)
            for task in pending:
                task.cancel()
        # SDK 负责关闭 stdin 和 wait。对忽略 EOF 或孙进程持有管道的服务，
        # 在原循环内向其独立组发信号，所有本地服务共享宽限期。
        loop = asyncio.get_running_loop()
        for timeout, force in ((0.15, False), (0.15, True)):
            if not local:
                break
            _, local = await asyncio.wait(local, timeout=timeout)
            if isinstance(loop, _MCPEventLoop):
                for task in local:
                    loop.signal_stdio(task, force=force)
        if local:
            await asyncio.wait(local, timeout=1.0)

        # 让连接回调先结算，再撤销仍在探活或等待工具结果的调用。
        await asyncio.sleep(0)
        remaining = asyncio.all_tasks() - {asyncio.current_task()}
        for task in remaining:
            if not task.cancelling():
                task.cancel()
        if remaining:
            _, pending = await asyncio.wait(remaining, timeout=0.1)
            if pending:
                logger.warning(f"[MCP] 退出时仍有 {len(pending)} 个异步任务未响应取消")

    def shutdown(self) -> None:
        """Qt 事件循环返回后再等待回收。重复调用及从未启动过的管理器均安全。"""
        self.begin_shutdown()
        thread = self._thread
        if thread and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=3.0)
            if thread.is_alive():
                logger.error("[MCP] 退出时后台循环未能如期结束")


# ═══════════════════════════════════════════════════════════
# MCP Server 自动发现
# ═══════════════════════════════════════════════════════════
# 配置路径来源参考：
# - Claude Desktop: https://modelcontextprotocol.io/docs/getting-started/installation
# - Cursor: https://www.rapidevelopers.com/mcp-tutorial/how-to-configure-mcp-in-cursor-settings
# - Windsurf: https://deepwiki.com/hidao80/mcp-tutorial-1/3.3-windsurf-setup
# - Claude Code: https://docs.code.claude.com/mcp/setup/
# - VS Code (Cline/Continue): .vscode/mcp.json（项目级）
# ═══════════════════════════════════════════════════════════


def _discover_claude_desktop_servers() -> List[dict]:
    """
    扫描 Claude Desktop 配置，发现 MCP 服务器

    配置路径：
    - Windows: %APPDATA%/Claude/claude_desktop_config.json
    - macOS:   ~/Library/Application Support/Claude/claude_desktop_config.json
    - Linux:   ~/.config/Claude/claude_desktop_config.json

    配置格式：
    {
      "mcpServers": {
        "server-name": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path"]
        }
      }
    }
    """
    servers = []
    config_paths = []

    if os.name == "nt" or os.environ.get("OS") == "Windows_NT":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            config_paths.append(os.path.join(appdata, "Claude", "claude_desktop_config.json"))
    elif os.uname().sysname == "Darwin":
        config_paths.append(os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json"))
    else:
        config_paths.append(os.path.expanduser("~/.config/Claude/claude_desktop_config.json"))

    for config_path in config_paths:
        if not os.path.exists(config_path):
            continue

        try:
            with open(config_path, "r", encoding="utf-8") as f:
                content = f.read()
            config = json.loads(content) if content.strip() else {}
        except (json.JSONDecodeError, IOError, OSError) as e:
            logger.debug(f"[MCP] 解析 Claude Desktop 配置失败 {config_path}: {e}")
            continue

        mcp_servers = config.get("mcpServers", {})
        for name, server_cfg in mcp_servers.items():
            if not isinstance(server_cfg, dict):
                continue

            command = server_cfg.get("command", "")
            args = server_cfg.get("args", [])
            if not command:
                continue

            servers.append(
                {
                    "name": name,
                    "type": "stdio",
                    "command": command,
                    "args": args,
                    "env": server_cfg.get("env"),
                    "enabled": False,
                    "_source": "claude_desktop",
                    "_source_path": config_path,
                }
            )
            logger.info(f"[MCP] 发现 Claude Desktop 服务器: {name}")

    return servers


def _discover_cursor_servers() -> List[dict]:
    """
    扫描 Cursor IDE 配置，发现 MCP 服务器

    配置路径（全局）：
    - Windows: %APPDATA%/Cursor/User/globalStorage/mcp-settings.json
    - macOS:   ~/Library/Application Support/Cursor/User/globalStorage/mcp-settings.json
    - Linux:   ~/.config/Cursor/User/globalStorage/mcp-settings.json

    配置格式：
    {
      "mcpServers": {
        "server-name": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-filesystem"]
        }
      }
    }

    注意：Cursor 还支持项目级 ~/.cursor/mcp.json（全局），
    但由于是用户 home 目录，与全局配置重复，这里只扫描 globalStorage。
    """
    servers = []
    config_paths = []

    if os.name == "nt" or os.environ.get("OS") == "Windows_NT":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            config_paths.append(os.path.join(appdata, "Cursor", "User", "globalStorage", "mcp-settings.json"))
    elif os.uname().sysname == "Darwin":
        config_paths.append(
            os.path.expanduser("~/Library/Application Support/Cursor/User/globalStorage/mcp-settings.json")
        )
    else:
        config_paths.append(os.path.expanduser("~/.config/Cursor/User/globalStorage/mcp-settings.json"))

    for config_path in config_paths:
        if not os.path.exists(config_path):
            continue

        try:
            with open(config_path, "r", encoding="utf-8") as f:
                content = f.read()
            config = json.loads(content) if content.strip() else {}
        except (json.JSONDecodeError, IOError, OSError) as e:
            logger.debug(f"[MCP] 解析 Cursor 配置失败 {config_path}: {e}")
            continue

        mcp_servers = config.get("mcpServers", {})
        for name, server_cfg in mcp_servers.items():
            if not isinstance(server_cfg, dict):
                continue

            command = server_cfg.get("command", "")
            args = server_cfg.get("args", [])
            if not command:
                continue

            servers.append(
                {
                    "name": name,
                    "type": "stdio",
                    "command": command,
                    "args": args,
                    "env": server_cfg.get("env"),
                    "enabled": False,
                    "_source": "cursor",
                    "_source_path": config_path,
                }
            )
            logger.info(f"[MCP] 发现 Cursor MCP 服务器: {name}")

    return servers


def _merge_and_deduplicate(existing: List[dict], discovered: List[dict]) -> Tuple[List[dict], List[dict]]:
    """
    合并已有配置和自动发现的配置，去重

    去重规则（按 command + args 组合判断）：
    - 已有配置保留
    - 新发现的如果 command+args 与已有完全相同则跳过
    - 新发现的如果 name 相同但 command+args 不同，name 后面加后缀区分

    Returns:
        (merged_list, new_ones) — 合并后的完整列表 + 仅新发现的列表
    """
    # 已有的 command+args 组合
    existing_signatures = set()
    for s in existing:
        cmd = s.get("command", "")
        args = tuple(s.get("args", []) or [])
        if cmd:
            existing_signatures.add((cmd, args))

    new_ones = []
    for srv in discovered:
        cmd = srv.get("command", "")
        args = tuple(srv.get("args", []) or [])
        if cmd and (cmd, args) not in existing_signatures:
            new_ones.append(srv)
            existing_signatures.add((cmd, args))  # 防止多个新发现重复

    # name 冲突处理
    existing_names = {s.get("name", "") for s in existing}

    def unique_name(name: str, suffix: str) -> str:
        if name not in existing_names:
            return name
        base = name
        idx = 1
        while f"{base}{suffix}{idx}" in existing_names:
            idx += 1
        return f"{base}{suffix}{idx}"

    for srv in new_ones:
        srv["name"] = unique_name(srv["name"], "_copy")

    merged = list(existing) + new_ones
    return merged, new_ones


def discover_and_merge() -> Tuple[List[dict], List[dict]]:
    """
    自动发现所有已知来源的 MCP 服务器

    发现结果由 backend._discover_mcp_servers() 写入 user-custom 插件，
    不再直接修改 Settings.mcp_servers。

    Returns:
        (all_servers, newly_discovered) — 所有服务器（含已有的）+ 新发现的列表
    """
    from ..dependencies import extensions_manager

    pm = extensions_manager()
    existing = pm.get_mcp_servers() if pm.is_initialized() else []

    all_discovered = []
    all_discovered.extend(_discover_claude_desktop_servers())
    all_discovered.extend(_discover_cursor_servers())

    merged, new_ones = _merge_and_deduplicate(existing, all_discovered)

    if new_ones:
        logger.info(f"[MCP] 自动发现 {len(new_ones)} 个新服务器")

    return merged, new_ones
