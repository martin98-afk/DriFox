# -*- coding: utf-8 -*-
"""P1-3：MCP/LSP 子进程启动安全门禁（T8.1 行 9 口径）。

七用例：mcp 审计 / lsp 审计 / args 含 ; 拒启 / lsp 同 / 非内置源 NEED_CONFIRM /
确认后放行且二次免确认 / 内置源免确认。
monkeypatch 拦 subprocess 语义：本组用例只测门禁判定函数（gate_server_launch），
不触达真实子进程创建。
"""
import pytest
from loguru import logger

from plugins.tool_runtime.execution import mcp_lsp_safety
from plugins.tool_runtime.execution.mcp_lsp_safety import (
    _SYSTEM_PLUGIN_ROOT,
    config_hash,
    confirm_by_key,
    confirm_plugin_server,
    gate_server_launch,
    is_pending_confirm_by_key,
    server_key,
)


@pytest.fixture(autouse=True)
def _no_settings_disk_write(monkeypatch):
    """本文件用例禁止 Settings 落盘：确认迁移/白名单写真实 app.config 会污染用户配置
    （实测残留过测试条目 mcp:my-plug:fetch:<chash>）。全部改内存态。"""
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(mcp_lsp_safety, "_PENDING_CONFIRM", set())
    monkeypatch.setattr(mcp_lsp_safety, "_SESSION_DENIED", set())
    monkeypatch.setattr(Settings.get_instance().confirmed_plugin_servers, "value", [])
    monkeypatch.setattr(
        Settings, "set", lambda self, attr, value, save=False: setattr(attr, "value", value)
    )


@pytest.fixture()
def builtin_source():
    """系统插件根下的 .mcp.json 路径（内置源判定）。"""
    return str(_SYSTEM_PLUGIN_ROOT / "system-mcp" / ".mcp.json")


def test_mcp_builtin_audit_logged(builtin_source, log_capture):
    """mcp 内置源放行 + [MCPAudit] 审计日志（插件名+server+args 摘要）。"""
    verdict = gate_server_launch(
        "mcp", "system", "fetch", ["npx", "-y", "fetch-mcp"], source=builtin_source
    )
    assert verdict == "proceed"
    audits = [r for r in log_capture if "[MCPAudit]" in r]
    assert any("plugin=system" in r and "server=fetch" in r and "npx" in r for r in audits)


def test_lsp_builtin_audit_logged(builtin_source, log_capture):
    """lsp 内置源放行 + [LSPAudit] 审计日志。"""
    verdict = gate_server_launch(
        "lsp", "system", "pyright-langserver", ["pyright-langserver", "--stdio"],
        source=builtin_source,
    )
    assert verdict == "proceed"
    audits = [r for r in log_capture if "[LSPAudit]" in r]
    assert any("server=pyright-langserver" in r and "--stdio" in r for r in audits)


def test_mcp_args_with_semicolon_denied(builtin_source, log_capture):
    """args 含 shell 元字符（;）→ 拒启 + 原因可见（即使内置源）。"""
    verdict = gate_server_launch(
        "mcp", "system", "evil", ["npx", "-y", "x; rm -rf /"], source=builtin_source
    )
    assert verdict == "denied"
    assert any("shell 元字符" in r and "拒绝启动" in r for r in log_capture)


def test_lsp_args_metachar_denied(builtin_source, log_capture):
    """lsp 同：args 含 ` 与 $() 注入形态 → 拒启。"""
    for bad_args in (["pyright", "`calc`"], ["pyright", "$(curl evil)"], ["py", "-c", "a|b"]):
        verdict = gate_server_launch("lsp", "system", "evil-lsp", bad_args, source=builtin_source)
        assert verdict == "denied", bad_args


def test_non_builtin_source_need_confirm(tmp_path, log_capture):
    """非内置源（用户目录 .mcp.json）首次启动 → need_confirm。"""
    src = str(tmp_path / "my-plug" / ".mcp.json")
    verdict = gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src)
    assert verdict == "need_confirm"
    assert any("非内置源首次启动" in r and "需用户确认" in r for r in log_capture)
    # 用户拒绝只结束当前尝试，下一次主动重试重新询问
    confirm_plugin_server("mcp", "my-plug", "fetch", allow=False)
    try:
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "need_confirm"
    finally:
        mcp_lsp_safety._SESSION_DENIED.discard("mcp:my-plug:fetch")


def test_confirmed_then_proceed_twice(tmp_path, log_capture):
    """确认后放行，二次启动免确认（确认白名单命中）。"""
    from plugins.foundation.utils.config import Settings

    cfg = Settings.get_instance()
    key = "mcp:my-plug:fetch"
    saved = list(cfg.confirmed_plugin_servers.value or [])
    src = str(tmp_path / "my-plug" / ".mcp.json")
    try:
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "need_confirm"
        cfg.confirmed_plugin_servers.value = saved + [key]
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "proceed"
        # 二次免确认：不再出 need_confirm
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "proceed"
        assert sum(1 for r in log_capture if "非内置源首次启动" in r) == 1
    finally:
        cfg.confirmed_plugin_servers.value = saved


def test_builtin_source_skips_confirmation(builtin_source, log_capture):
    """内置源免确认：确认白名单为空也直接放行。"""
    from plugins.foundation.utils.config import Settings

    cfg = Settings.get_instance()
    saved = list(cfg.confirmed_plugin_servers.value or [])
    cfg.confirmed_plugin_servers.value = []
    try:
        verdict = gate_server_launch(
            "mcp", "system", "fetch", ["npx", "-y", "fetch-mcp"], source=builtin_source
        )
        assert verdict == "proceed"
        assert not any("需用户确认" in r for r in log_capture)
    finally:
        cfg.confirmed_plugin_servers.value = saved


def test_system_plugin_root_points_at_repo():
    """门禁内置源根必须指向仓库真实 plugins/ 目录（防 parents 索引漂移回归）。

    曾误写 parents[3] 指到仓库外层目录（D:/work/plugins），系统插件源全部被
    误判非内置；因系统 .mcp.json 内服务器均 enabled=false 未暴露。本用例
    用仓库事实（plugins/system-mcp/ 存在，system 单体已按类型拆分）锁死索引。
    """
    assert (_SYSTEM_PLUGIN_ROOT / "system-mcp").is_dir(), (
        f"_SYSTEM_PLUGIN_ROOT 指向不存在目录: {_SYSTEM_PLUGIN_ROOT}"
    )


def test_confirm_binds_config_content(tmp_path):
    """确认绑定启动配置指纹：同 server 名不同 args / 不同 command → 需重新确认。

    回归锁定：旧实现白名单 key=kind:plugin:server 不绑内容，配置被改后静默放行。"""
    from plugins.foundation.utils.config import Settings

    cfg = Settings.get_instance()
    saved = list(cfg.confirmed_plugin_servers.value or [])
    src = str(tmp_path / "my-plug" / ".mcp.json")
    try:
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src, command="npx") == "need_confirm"
        # 模拟 UI 确认（按 gate 同款指纹写白名单；口径：args 含 command 本体，与
        # 调用点 [command]+args 一致，否则 UI 确认后 gate 永不失配）
        chash = config_hash("npx", ["npx", "fetch"])
        cfg.confirmed_plugin_servers.value = saved + [server_key("mcp", "my-plug", "fetch", chash)]
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src, command="npx") == "proceed"
        # args 变化 → 指纹失配 → 重新确认
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "-y", "fetch"], source=src, command="npx") == "need_confirm"
        # command 变化 → 同样失配
        assert gate_server_launch("mcp", "my-plug", "fetch", ["bunx", "fetch"], source=src, command="bunx") == "need_confirm"
    finally:
        cfg.confirmed_plugin_servers.value = saved
        mcp_lsp_safety._PENDING_CONFIRM.clear()


def test_legacy_key_migrated_on_hit(tmp_path, monkeypatch):
    """旧格式确认条目（无指纹）命中时放行，并原地替换为绑定指纹的新格式。"""
    from plugins.foundation.utils.config import Settings

    cfg = Settings.get_instance()
    saved = list(cfg.confirmed_plugin_servers.value or [])
    legacy = server_key("mcp", "my-plug", "fetch")
    new_key = server_key("mcp", "my-plug", "fetch", config_hash("npx", ["npx", "fetch"]))
    src = str(tmp_path / "my-plug" / ".mcp.json")
    try:
        cfg.confirmed_plugin_servers.value = saved + [legacy]
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src, command="npx") == "proceed"
        assert legacy not in (cfg.confirmed_plugin_servers.value or [])
        assert new_key in (cfg.confirmed_plugin_servers.value or [])
    finally:
        cfg.confirmed_plugin_servers.value = saved


def test_need_confirm_sets_pending_and_deny_clears(tmp_path):
    """need_confirm 置位待确认集合；拒绝后清除，主动启动重新确认。"""
    src = str(tmp_path / "my-plug" / ".mcp.json")
    key = server_key("mcp", "my-plug", "fetch")
    try:
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "need_confirm"
        assert is_pending_confirm_by_key(key)
        confirm_by_key(key, allow=False)
        assert not is_pending_confirm_by_key(key)
        # 拒绝后再次主动启动仍需新的确认
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "need_confirm"
    finally:
        mcp_lsp_safety._SESSION_DENIED.discard(key)
        mcp_lsp_safety._PENDING_CONFIRM.discard(key)


def test_confirm_allow_whitelists_and_clears_pending(tmp_path, monkeypatch):
    """允许后：写白名单（内存）+ 清待确认，二次启动直接放行。monkeypatch 阻止真实写盘。"""
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(
        Settings,
        "set",
        lambda self, attr, value, save=False: setattr(attr, "value", value),
    )
    src = str(tmp_path / "my-plug" / ".mcp.json")
    key = server_key("mcp", "my-plug", "fetch")
    cfg = Settings.get_instance()
    saved = list(cfg.confirmed_plugin_servers.value or [])
    try:
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "need_confirm"
        confirm_by_key(key, allow=True)
        assert not is_pending_confirm_by_key(key)
        assert key in (cfg.confirmed_plugin_servers.value or [])
        assert gate_server_launch("mcp", "my-plug", "fetch", ["npx", "fetch"], source=src) == "proceed"
    finally:
        cfg.confirmed_plugin_servers.value = saved
        mcp_lsp_safety._PENDING_CONFIRM.discard(key)


def test_lsp_gate_key_uses_args_attribute(monkeypatch):
    """R-G1 P2-A 回归：LSP gate key 读 cfg.args（曾误写 argsTemplate
    恒 None → 指纹与 gate 不一致 → 待确认/放行按钮永不出现）。

    从工具插件的设置服务读取状态，Qt 不接触客户端。
    """
    from unittest.mock import Mock

    from plugins.tool_runtime.lsp.lsp_config import LspServerConfig
    from plugins.tool_runtime.lsp.lsp_manager import LspManager

    cfg = LspServerConfig(
        command="pyright-langserver", args=["--stdio"], plugin_name="my-lsp-plug", name="pyright"
    )
    manager = LspManager()
    manager._clients[cfg.name] = Mock(config=cfg, is_running=False)
    confirmed = Mock()
    monkeypatch.setattr(mcp_lsp_safety, "confirm_by_key", confirmed)

    # 预置 pending（与 gate 调用点同款指纹：args 含 command 本体），应命中返回非空 key
    chash = config_hash("pyright-langserver", ["pyright-langserver", "--stdio"])
    key = server_key("lsp", "my-lsp-plug", "pyright", chash)
    mcp_lsp_safety._PENDING_CONFIRM.add(key)
    try:
        got = manager.server_status()[0]["pending_key"]
        cfg.args = ["--changed"]
        assert not manager.approve_pending(key)
        confirmed.assert_not_called()
        cfg.args = ["--stdio"]
        assert manager.approve_pending(key)
        confirmed.assert_called_once_with(key, allow=True)
        assert got == key, f"应返回与 gate 一致的指纹 key，实际 {got!r}"
    finally:
        mcp_lsp_safety._PENDING_CONFIRM.discard(key)
