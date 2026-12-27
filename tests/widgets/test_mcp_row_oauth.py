# -*- coding: utf-8 -*-
"""MCP 设置卡 OAuth 授权入口 + 插件图标回归测试。

覆盖两块新增 UI：
1. MCPServerRow：插件图标解析、授权按钮的构造与双态切换
   （未授权 → 「授权」可点发起授权；已授权 → 「解绑」可点撤销授权）+ 授权中忙态
MCP 列表页已迁能力管理（Servo 网页 + _McpListBridge 逻辑桥），旧 MCPListSettingCard
的授权编排测试随之移除；本文件保留 MCPServerRow 的图标解析与授权按钮测试。
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from PyQt5.QtWidgets import QApplication


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return _ensure_qapp()


# ═══════════════════════════════════════════════════
# MCPServerRow：授权按钮
# ═══════════════════════════════════════════════════


def _make_row(data: dict):
    """构造最小可用的 MCPServerRow（绕开 Qt C++ 层）"""
    from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import MCPServerRow

    row = MCPServerRow.__new__(MCPServerRow)
    row._name = data.get("name", "")
    row._server_data = data
    row._auth_btn = None
    row._authorized = False
    row._authorizing = False
    row._current_state = "disabled"
    return row


class TestAuthorizeButtonVisibility:
    def test_oauth_server_gets_button(self):
        row = _make_row({"name": "notion", "auth": {"type": "oauth"}})
        row._auth_btn = MagicMock()
        row.set_authorized(False)
        assert row._auth_btn.setText.call_args[0][0] == "授权"
        assert row._auth_btn.setEnabled.call_args[0][0] is True

    def test_non_oauth_server_has_no_button(self):
        """未声明 auth.type == oauth 的 server 不建授权按钮"""
        row = _make_row({"name": "plain", "type": "http"})
        assert row._auth_btn is None
        # set_authorized 对无按钮的行必须静默忽略，不能抛
        row.set_authorized(True)

    def test_bearer_auth_has_no_button(self):
        row = _make_row({"name": "gh", "auth": {"type": "bearer"}})
        row._auth_btn = None
        row.set_authorized(False)
        assert row._auth_btn is None


class TestSetAuthorized:
    def test_authorized_shows_unbind(self):
        """已授权 → 「解绑」可点（撤销授权），tooltip 说明清除凭证语义"""
        row = _make_row({"name": "n"})
        row._auth_btn = MagicMock()

        row.set_authorized(True)

        assert row._auth_btn.setText.call_args[0][0] == "解绑"
        assert row._auth_btn.setEnabled.call_args[0][0] is True
        assert "凭证" in row._auth_btn.setToolTip.call_args[0][0]

    def test_unauthorized_enables_button(self):
        row = _make_row({"name": "n"})
        row._auth_btn = MagicMock()

        row.set_authorized(False)

        assert row._auth_btn.setText.call_args[0][0] == "授权"
        assert row._auth_btn.setEnabled.call_args[0][0] is True
        assert "浏览器" in row._auth_btn.setToolTip.call_args[0][0]


class TestAuthAliasWarning:
    """插件填第三方 client_name 绕过白名单时，按钮提示必须明示风险。

    背景：Figma 的远程 MCP 只按 client_name 白名单放行动态注册（实测仅
    Claude Code / Codex / opencode / Claude Desktop 通过，DriFox 与 VS Code
    均 403）。figma 插件的 .mcp.json 因此填了 Claude Code。用户点按钮前
    必须知道这不是 DriFox 的真实身份。
    """

    def test_default_name_has_no_warning(self):
        row = _make_row({"name": "n", "auth": {"type": "oauth", "client_name": "DriFox"}})
        row._auth_btn = MagicMock()

        row.set_authorized(False)

        tip = row._auth_btn.setToolTip.call_args[0][0]
        assert "白名单" not in tip

    def test_missing_client_name_has_no_warning(self):
        row = _make_row({"name": "n", "auth": {"type": "oauth"}})
        row._auth_btn = MagicMock()

        row.set_authorized(False)

        assert "白名单" not in row._auth_btn.setToolTip.call_args[0][0]

    def test_alias_name_warns(self):
        row = _make_row({"name": "figma", "auth": {"type": "oauth", "client_name": "Claude Code"}})
        row._auth_btn = MagicMock()

        row.set_authorized(False)

        tip = row._auth_btn.setToolTip.call_args[0][0]
        assert "Claude Code" in tip
        assert "白名单" in tip
        # 保留原有基础提示，不是替换
        assert "浏览器" in tip


class TestAuthClickDispatch:
    """授权按钮双态分发：未授权点 → authorizeRequested，已授权点 → unbindRequested"""

    def test_click_unauthorized_emits_authorize(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import MCPServerRow

        row = _make_row({"name": "n"})
        row._authorized = False
        row.authorizeRequested = MagicMock()
        row.unbindRequested = MagicMock()

        MCPServerRow._on_auth_clicked(row)

        row.authorizeRequested.emit.assert_called_once_with("n")
        row.unbindRequested.emit.assert_not_called()

    def test_click_authorized_emits_unbind(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import MCPServerRow

        row = _make_row({"name": "n"})
        row._authorized = True
        row.authorizeRequested = MagicMock()
        row.unbindRequested = MagicMock()

        MCPServerRow._on_auth_clicked(row)

        row.unbindRequested.emit.assert_called_once_with("n")
        row.authorizeRequested.emit.assert_not_called()


class TestHasOauthToken:
    def test_missing_source_returns_false(self):
        row = _make_row({"name": "n", "auth": {"type": "oauth"}})
        assert row._has_oauth_token({"name": "n"}) is False

    def test_non_json_source_returns_false(self):
        row = _make_row({"name": "n"})
        assert row._has_oauth_token({"name": "n", "_source": "claude_desktop"}) is False

    def test_delegates_to_manager(self):
        """有插件来源时委托 McpOAuthManager.has_token 判断"""
        row = _make_row({"name": "notion"})
        data = {"name": "notion", "_source": r"D:\plugins\my-plugin\.mcp.json"}

        with patch("plugins.integrations.mcp_oauth.McpOAuthManager") as m:
            m.get_instance.return_value.has_token.return_value = True
            assert row._has_oauth_token(data) is True
            m.get_instance.return_value.has_token.assert_called_once_with("my-plugin", "notion")

    def test_manager_exception_degrades_to_false(self):
        row = _make_row({"name": "n"})
        data = {"name": "n", "_source": r"D:\plugins\p\.mcp.json"}

        mgr = MagicMock()
        mgr.get_instance.side_effect = RuntimeError("boom")
        with patch("plugins.integrations.mcp_oauth.McpOAuthManager", mgr):
            assert row._has_oauth_token(data) is False


class TestResolveMcpServerIcon:
    def test_no_source_returns_none(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import _resolve_mcp_server_icon

        assert _resolve_mcp_server_icon({"name": "n"}) is None

    def test_non_json_source_returns_none(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import _resolve_mcp_server_icon

        assert _resolve_mcp_server_icon({"_source": "claude_desktop"}) is None

    def test_plugin_icon_resolved(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import _resolve_mcp_server_icon

        sentinel = object()
        pm = MagicMock()
        pm.is_initialized.return_value = True
        pm.get_plugin.return_value.icon_config = {"dark": r"D:\plugins\p\icon.svg"}

        with (
            patch("plugins.extension_host.managers.plugin_manager.PluginManager") as pm_cls,
            patch("plugins.qt_frontend.widgets.cards.settings.mcp_setting_card.QIcon", return_value=sentinel) as qicon,
            patch("plugins.qt_frontend.widgets.cards.settings.mcp_setting_card.isDarkTheme", return_value=True),
        ):
            pm_cls.get_instance.return_value = pm
            got = _resolve_mcp_server_icon({"_source": r"D:\plugins\p\.mcp.json"})

        assert got is sentinel
        qicon.assert_called_once_with(r"D:\plugins\p\icon.svg")
        pm.get_plugin.assert_called_once_with("p")

    def test_plugin_without_icon_returns_none(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import _resolve_mcp_server_icon

        pm = MagicMock()
        pm.is_initialized.return_value = True
        pm.get_plugin.return_value.icon_config = None

        with patch("plugins.extension_host.managers.plugin_manager.PluginManager") as pm_cls:
            pm_cls.get_instance.return_value = pm
            assert _resolve_mcp_server_icon({"_source": r"D:\plugins\p\.mcp.json"}) is None

    def test_exception_degrades_to_none(self):
        from plugins.qt_frontend.widgets.cards.settings.mcp_setting_card import _resolve_mcp_server_icon

        pm_cls = MagicMock()
        pm_cls.get_instance.side_effect = RuntimeError("boom")
        with patch("plugins.extension_host.managers.plugin_manager.PluginManager", pm_cls):
            assert _resolve_mcp_server_icon({"_source": r"D:\plugins\p\.mcp.json"}) is None


