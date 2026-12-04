# -*- coding: utf-8 -*-
"""P1-3：MCP/LSP 子进程启动安全门禁（审计 + shell 元字符拒启 + 非内置源确认流）。

三态状态机：
- proceed：放行（系统插件源 / 非内置但已在确认白名单）
- need_confirm：非内置源首次启动，等待用户确认（确认前不启动）
- denied：shell 元字符命中拒启（warning + 原因），或用户本次会话已拒绝

确认记录存 Settings.confirmed_plugin_servers（["mcp:<plugin>:<server>", ...]）；
用户点拒绝（confirm_plugin_server(allow=False)）→ 会话禁用集合，不写 Settings。

来源判定：source 路径解析后位于系统插件根（项目 plugins/）下即内置；
未知来源 / 特殊标识（claude_desktop / cursor 等外部导入）按非内置处理。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

from loguru import logger

# args/command 任一元素命中即拒启（正经 server args 不需要 shell 元字符）
_SHELL_METACHAR_RE = re.compile(r"[;&|`]|\$\(")

# 会话级拒绝（用户点拒绝后本会话内不再提示/启动，不落盘）
_SESSION_DENIED: set = set()

# 会话级待确认（need_confirm 后置位：自动补连路径跳过该服务器，
# 避免插件批量安装时每次热重载广播都重复发起注定被拦的连接；
# 用户手动开关（force=True）不受限。确认/拒绝后清除）
_PENDING_CONFIRM: set = set()

# 源码运行：仓库根/app/core/tools/mcp_lsp_safety.py → parents[3] = 仓库根；
# 打包（onefile）：<_MEIPASS>/app/core/tools/... → parents[3] = <_MEIPASS>，plugins 随包同级。
# 注意层级随文件位置走：本文件从 app/core/ 移入 app/core/tools/ 时 parents[2]→[3]，
# 曾因层级漂移导致系统插件源全部误判非内置，test_system_plugin_root_points_at_repo 锁死此断言。
_SYSTEM_PLUGIN_ROOT = Path(__file__).resolve().parents[3] / "plugins"


def config_hash(command, args) -> str:
    """启动配置内容指纹（command+args 绑定白名单，配置变更后需重新确认）"""
    import hashlib

    payload = f"{command or ''}\x00" + "\x1f".join(str(a) for a in (args or []))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]


def check_args_safety(args) -> Tuple[bool, str]:
    """args 任一元素含 shell 元字符（``; & | ` $(``）→ 拒。

    Returns:
        (是否安全, 首个违规元素)
    """
    for item in (args or []):
        text = str(item)
        if text and _SHELL_METACHAR_RE.search(text):
            return False, text
    return True, ""


def is_builtin_source(source) -> bool:
    """来源是否为系统插件根（项目 plugins/）。未知来源按非内置处理。"""
    if not source:
        return False
    try:
        return Path(source).resolve().is_relative_to(_SYSTEM_PLUGIN_ROOT)
    except (OSError, ValueError):
        return False

def derive_gate_key(kind: str, server: str, config: dict) -> str:
    """按服务器配置推导门禁 key（与 _lifespan_stdio 的调用口径逐项对齐）。

    供没有 UI 侧推导逻辑的调用方使用：MCPClientManager 的自动开启路径在
    need_confirm 时用同一 key 写白名单，否则指纹错位会让「允许」写了也白写。

    config 须先按实际启动口径展开 ${PLUGIN_ROOT} 并做 python3→python 回落，
    否则与 conn.config 的指纹不一致。
    """
    from app.tools.mcp_tools import _resolve_plugin_paths, _resolve_stdio_command

    cfg = _resolve_plugin_paths(dict(config or {}))
    command = cfg.get("command", "") or ""
    args = list(cfg.get("args") or [])
    command, args = _resolve_stdio_command(command, args)
    source = cfg.get("_source", "")
    return server_key(kind, plugin_from_source(source), server, config_hash(command, [command] + args))


def gate_server_launch(
    kind: str,
    plugin: str,
    server: str,
    args: Optional[List[str]],
    source=None,
    command: Optional[str] = None,
) -> str:
    """启动门禁三态判定 + 审计日志。

    Args:
        kind: "mcp" | "lsp"
        plugin: 插件名（未知传空串，会尝试从 source 路径推导）
        server: server 名
        args: 启动参数列表
        source: 配置来源路径（.mcp.json / .lsp.json），用于内置判定与插件名推导

    Returns:
        "proceed" | "need_confirm" | "denied"
    """
    tag = "MCPAudit" if kind == "mcp" else "LSPAudit"
    args = [str(a) for a in (args or [])]

    # 1) shell 元字符拒启
    safe, bad = check_args_safety(args)
    if not safe:
        logger.warning(
            f"[{tag}] plugin={plugin or '?'} server={server} 拒绝启动："
            f"args 含 shell 元字符（{bad!r}）——正经 server args 不需要这些字符"
        )
        return "denied"

    # 2) 审计日志（启动放行路径统一记录：插件名+server+args 摘要）
    summary = " ".join(args)[:120]
    builtin = is_builtin_source(source)

    # 3) 非内置源确认流：key 绑定 command+args 内容指纹（配置变更后需重新确认）；
    #    旧格式 key（无指纹）命中时原地升级为新格式，避免既有用户被重复弹确认
    if not builtin:
        chash = config_hash(command, args)
        key_full = server_key(kind, plugin, server, chash)
        key = key_full
        confirmed: list = []
        try:
            from app.utils.config import Settings

            confirmed = Settings.get_instance().confirmed_plugin_servers.value or []
        except Exception:
            pass
        if key_full in confirmed:
            logger.warning(
                f"[{tag}] plugin={plugin or '?'} server={server} 已确认放行 args=[{summary}]"
            )
            return "proceed"
        legacy_key = server_key(kind, plugin, server)
        if legacy_key in confirmed:
            _migrate_legacy_confirm(legacy_key, key_full)
            logger.warning(
                f"[{tag}] plugin={plugin or '?'} server={server} 旧格式确认已迁移绑定 command+args 指纹"
            )
            return "proceed"
        if legacy_key in _SESSION_DENIED or key in _SESSION_DENIED:
            logger.warning(
                f"[{tag}] plugin={plugin or '?'} server={server} 本次会话已被用户拒绝，跳过启动"
            )
            return "denied"
        logger.warning(
            f"[{tag}] plugin={plugin or '?'} server={server} 非内置源首次启动，需用户确认 "
            f"(source={source}; command={command!r}; args=[{summary}]；确认后绑定配置指纹)"
        )
        _PENDING_CONFIRM.add(key)
        _PENDING_CONFIRM.add(legacy_key)  # 双格式兼容：未同步的旧 UI/测试按身份 key 查询
        return "need_confirm"

    logger.warning(f"[{tag}] plugin={plugin or '?'} server={server} args=[{summary}]")
    return "proceed"


def plugin_from_source(source) -> str:
    """从配置来源路径推导插件名（与门禁 key 拼接口径一致）；无法推导返回空串。"""
    if not source:
        return ""
    p = Path(source)
    return p.parent.name if p.suffix == ".json" else ""


def server_key(kind: str, plugin: str, server: str, chash: str = "") -> str:
    """门禁三集合（白名单/会话拒绝/待确认）统一的 key 拼接。

    chash 非空时 key 绑定启动配置指纹（配置变更后旧 key 不再命中，需重新确认）；
    空 chash 生成旧格式 key（仅供旧条目迁移路径使用）。
    """
    key = f"{kind}:{plugin or '-'}:{server}"
    return f"{key}:{chash}" if chash else key


def _migrate_legacy_confirm(old: str, new: str) -> None:
    """旧格式确认条目（无配置指纹）原地升级为绑定指纹的新格式。"""
    try:
        from app.utils.config import Settings

        cfg = Settings.get_instance()
        confirmed = list(cfg.confirmed_plugin_servers.value or [])
        if old in confirmed:
            confirmed[confirmed.index(old)] = new
            cfg.set(cfg.confirmed_plugin_servers, confirmed, save=True)
    except Exception as e:
        logger.warning(f"[mcp_lsp_safety] 旧确认条目迁移失败（保留旧条目）: {e}")


def is_pending_confirm_by_key(key: str) -> bool:
    """该服务器是否处于「待用户确认」状态（自动补连路径应跳过）。"""
    return key in _PENDING_CONFIRM


def is_session_denied(key: str) -> bool:
    """该服务器是否已被用户本次会话拒绝（UI 据此静默处理 denied 失败回调）。"""
    return key in _SESSION_DENIED


def confirm_by_key(key: str, allow: bool = True) -> None:
    """按 key 提交确认结果：allow=True 写永久白名单；False 会话禁用（不落盘）。均清除待确认标记。"""
    if allow:
        try:
            from app.utils.config import Settings

            cfg = Settings.get_instance()
            confirmed = list(cfg.confirmed_plugin_servers.value or [])
            if key not in confirmed:
                confirmed.append(key)
                cfg.set(cfg.confirmed_plugin_servers, confirmed, save=True)
        except Exception as e:
            logger.warning(f"[mcp_lsp_safety] 写入确认记录失败: {e}")
    else:
        _SESSION_DENIED.add(key)
    _PENDING_CONFIRM.discard(key)


def confirm_plugin_server(kind: str, plugin: str, server: str, allow: bool = True) -> None:
    """用户确认结果入口（按 kind/plugin/server 定位，内部转 confirm_by_key）。"""
    confirm_by_key(server_key(kind, plugin, server), allow)
