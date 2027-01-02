# -*- coding: utf-8 -*-
"""回归测试：开关 MCP 服务器不应触发列表全量重建

背景（根因）：
- 用户反馈「开关 MCP 时感觉整个 MCP 列表都在重建」。
- 根因链：MCPServerRow 开关 → _do_debounced_switch / _do_debounced_global_switch
  内 emit serversChanged → GlobalCardController._on_mcp_servers_toggled
  无条件 mcpListCard._refresh() 全量重建（删除全部行 + 重建 MCPServerRow +
  processEvents + _adjustViewSize）。
- 实际上开关操作已在操作点做行级更新（row.set_enabled / set_status），
  列表内容未变，无需全量重建。增删改场景也在操作点自行 _refresh()。

修复：
1. mcp_setting_card.py：开关/连接结果路径不再 emit serversChanged；
   _do_remove 自行 _refresh 后不再重复 emit。
2. global_card_controller.py：断开 serversChanged→_on_mcp_servers_toggled 连接，
   _on_mcp_servers_toggled 不再做全量刷新。
3. main_widget.py：热重载 MCP 广播对全局唯一共享卡片只刷新一次
   （修 consume_hot_reload 布尔标记被多窗口重复消费的问题）。

本测试锁定上述行为，防止回归。
"""

from tests.mcp_settings_harness import bind_connections
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from PyQt5.QtWidgets import QApplication


def _ensure_qapp():
    """确保 QApplication 已创建（返回现有实例，不重复创建）"""
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return _ensure_qapp()


def _make_mcp_card():
    """初始化真实 QObject 以接收后台写入信号，跳过定时器及完整页面构造。"""
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _McpListBridge

    from PyQt5.QtCore import QObject

    card = _McpListBridge.__new__(_McpListBridge)
    QObject.__init__(card)
    card._modesDone.connect(card._on_modes_done)
    # 单独观察是否发出了全量刷新信号。
    card.serversChanged = MagicMock()
    card._server_rows = {}
    card._pending_server_switches = {}
    card._pending_global_switch = True
    card._global_switch_pending = False
    card._suppress_hot_reload_until = 0.0
    card._token_calc_running = False
    card.cfg = MagicMock()
    card.cfg.mcp_enabled.value = True

    # 被测方法依赖的外部方法全部 mock
    card._get_servers = MagicMock(return_value=[])
    card._get_pm = MagicMock(return_value=MagicMock())
    card.clients = bind_connections(card, update=card._get_pm().update_mcp_server)
    card._refresh_status_dots = MagicMock()
    card._update_mcp_token_count = MagicMock()
    # _refresh 是我们要锁定「不被调用」的目标
    card._refresh = MagicMock()
    return card


class TestSingleServerSwitch:
    """单个服务器开关路径不触发全量刷新"""

    def test_debounced_switch_does_not_full_refresh(self, qtbot):
        """开关单个服务器：不调用 _refresh，也不 emit serversChanged"""
        card = _make_mcp_card()
        card._pending_server_switches = {"srv1": (False, None)}
        card._get_pm().apply_modes.return_value = [("srv1", "disconnect")]
        card._get_servers.return_value = [{"name": "srv1", "enabled": True}]

        with qtbot.waitSignal(card._modesDone):
            card._do_debounced_switch()

        card._refresh.assert_not_called()
        card.serversChanged.emit.assert_not_called()
        # 行级更新仍应执行（热连接/断开 + token 估算）
        card.clients.disconnect_server_background.assert_called_once_with("srv1")
        card._update_mcp_token_count.assert_called_once()
        # 自触发抑制标记已设置（带时间戳，3s 内有效），供热重载广播消费
        assert card._suppress_hot_reload_until > time.time()

    def test_debounced_switch_enable_does_not_full_refresh(self, qtbot):
        """开启单个服务器：同样不触发全量刷新"""
        card = _make_mcp_card()
        card._pending_server_switches = {"srv1": (True, None)}
        card._get_pm().apply_modes.return_value = [("srv1", "connect")]
        card._get_servers.return_value = [{"name": "srv1", "enabled": True}]

        with qtbot.waitSignal(card._modesDone):
            card._do_debounced_switch()

        card._refresh.assert_not_called()
        card.serversChanged.emit.assert_not_called()
        card.clients.connect_server_background.assert_called_once()


class TestGlobalSwitch:
    """全局开关路径不触发全量刷新"""

    def test_global_switch_off_does_not_full_refresh(self):
        card = _make_mcp_card()
        card._global_switch_pending = True
        card._pending_global_switch = False

        card._do_debounced_global_switch()

        card._refresh.assert_not_called()
        card.serversChanged.emit.assert_not_called()
        card.cfg.set.assert_called_once_with(card.cfg.mcp_enabled, False, save=True)
        card.clients.disconnect_all_background.assert_called_once()

    def test_global_switch_on_does_not_full_refresh(self):
        card = _make_mcp_card()
        card._global_switch_pending = True
        card._pending_global_switch = True
        card._get_servers.return_value = [
            {"name": "srv1", "enabled": True},
            {"name": "srv2", "enabled": False},
        ]

        card._do_debounced_global_switch()

        card._refresh.assert_not_called()
        card.serversChanged.emit.assert_not_called()
        card.cfg.set.assert_called_once_with(card.cfg.mcp_enabled, True, save=True)
        # 只热连接 enabled=True 的服务器
        assert card.clients.connect_server_background.call_count == 1


class TestHotConnectResult:
    """连接结果回调不触发全量刷新"""

    def test_connect_result_does_not_full_refresh(self):
        card = _make_mcp_card()

        card._on_hot_connect_result("srv1", True)

        card._refresh.assert_not_called()
        card.serversChanged.emit.assert_not_called()
        card._refresh_status_dots.assert_called_once()


class TestGlobalCardController:
    """GlobalCardController 侧：_on_mcp_servers_toggled 不再全量刷新"""

    def test_on_mcp_servers_toggled_does_not_refresh(self):
        from plugins.qt_frontend.widgets.cards.global_card_controller import GlobalCardController

        cc = GlobalCardController.__new__(GlobalCardController)
        mcp_card = MagicMock()
        cc._settings_popup = MagicMock()
        cc._settings_popup.mcpListCard = mcp_card

        # 方法体已改为空操作：不抛异常且不触碰 _refresh
        cc._on_mcp_servers_toggled()
        mcp_card._refresh.assert_not_called()

    def test_no_servers_changed_connection_in_source(self):
        """源码中不再存在 serversChanged → _on_mcp_servers_toggled 的连接"""
        repo_root = Path(__file__).resolve().parent.parent.parent
        src = (repo_root / "plugins" / "qt_frontend" / "widgets" / "cards" / "global_card_controller.py").read_text(
            encoding="utf-8"
        )
        assert "serversChanged.connect" not in src

    def test_mcp_card_switch_paths_have_no_emit(self):
        """旧 MCP 列表卡已迁能力页（Servo 网页）：源码中不再存在 serversChanged 信号/emit"""
        repo_root = Path(__file__).resolve().parent.parent.parent
        src = (repo_root / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "llm_settings_card.py").read_text(
            encoding="utf-8"
        )
        assert "serversChanged" not in src
