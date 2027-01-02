# -*- coding: utf-8 -*-
"""TabPanel 组件测试"""

from unittest.mock import MagicMock, patch

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QWidget

from plugins.qt_frontend.widgets.tab_panel import TabItem, TabPanel, UIPluginRow


@pytest.fixture
def panel(qtbot):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        p = TabPanel()
    # 固定为列表模式：本文件断言的是列表布局（_list_layout / 团队框顺序）。
    # TabPanel 会恢复上次持久化的显示模式（Settings.tab_panel_mode），本地存了
    # tree 时会把整组用例误判成回归。
    p.set_mode("list", persist=False)
    qtbot.addWidget(p)
    return p


@pytest.fixture
def isolated_app_state(tmp_path, monkeypatch):
    """app_state 隔离到 tmp_path（不读写真实缓存文件）；范式对齐 test_tab_panel_team_collapse.py"""
    from plugins.foundation.utils import app_state

    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "app_state.json")
    monkeypatch.setattr(app_state, "_cache", {})
    yield app_state


class TestTabPanel:
    def test_personal_account_row_exists(self, panel):
        """验证底部存在 PersonalAccountRow 且其右侧为设置按钮"""
        from plugins.qt_frontend.widgets.cards.settings.personal_account_row import PersonalAccountRow

        assert isinstance(panel._personal_account_row, PersonalAccountRow)
        # 验证 PersonalAccountRow 内有设置按钮
        assert hasattr(panel._personal_account_row, "_settings_btn")
        assert panel._personal_account_row._settings_btn is not None

    @pytest.mark.parametrize("update_before_collapse", [False, True])
    def test_collapsed_sidebar_shows_download_above_avatar(self, panel, qtbot, update_before_collapse):
        row = panel._personal_account_row
        button = row._update_btn
        avatar = row._avatar
        update = {"version": "99.0.0"}
        row._on_update_available_changed(update if update_before_collapse else None)

        # 宿主通常在宽度过渡期间抑制自动展开；此处直接驱动折叠状态。
        panel._auto_collapse_suppressed = True
        panel.show()
        panel.set_collapsed(True)
        panel.resize(46, 500)
        assert panel._collapsed
        if not update_before_collapse:
            assert button.isHidden()
            row._on_update_available_changed(update)

        qtbot.waitUntil(button.isVisible)
        qtbot.waitUntil(lambda: button.geometry().bottom() < avatar.geometry().top())
        assert abs(button.geometry().center().x() - avatar.geometry().center().x()) <= 1
        assert row.rect().contains(button.geometry())
        assert row._settings_btn.isHidden()
        assert row._name_label.isHidden()

        panel.set_collapsed(False)
        panel.resize(260, 500)
        qtbot.waitUntil(lambda: avatar.geometry().right() < button.geometry().left())
        assert button.isVisible()
        assert row._settings_btn.isVisible()

        panel.set_collapsed(True)
        panel.resize(46, 500)
        qtbot.waitUntil(lambda: button.geometry().bottom() < avatar.geometry().top())
        row._on_update_available_changed(None)
        assert button.isHidden()
        assert avatar.isVisible()

    def test_initial_state(self, panel):
        assert panel.count == 0
        assert panel.active_index == -1

    def test_add_tab(self, panel):
        idx = panel.add_tab("测试会话")
        assert panel.count == 1
        assert idx == 0
        assert panel.active_index == 0  # 自动选中第一个

    def test_add_multiple_tabs(self, panel):
        idx1 = panel.add_tab("会话A")
        idx2 = panel.add_tab("会话B")
        assert panel.count == 2
        assert idx1 == 0
        assert idx2 == 1

    def test_batch_add_rebuilds_once(self, panel):
        """批量添加 N 个 tab 时 _rebuild_team_layout 只调用 1 次（C1 批量布局）"""
        panel.begin_batch_add()
        with patch.object(panel, "_rebuild_team_layout", wraps=panel._rebuild_team_layout) as m:
            for i in range(5):
                panel.add_tab(f"批量tab-{i}")
            # 批量期间不触发重建
            assert m.call_count == 0
            panel.end_batch_add()
            # 结束后统一重建一次
            assert m.call_count == 1
        # 布局结果正确：5 个 tab 全部入列表布局
        assert panel.count == 5
        layout_widgets = [panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count())]
        known = [w for w in layout_widgets if w is not None]
        assert len(known) == 5

    def test_batched_activity_rows_share_one_lazy_hover_timer_each(self, panel, qtbot):
        from PyQt5.QtCore import QEvent

        from plugins.qt_frontend.widgets.simple_hover_tooltip import (
            _HoverTooltipFilter,
            batch_install_hover_tooltips,
        )

        panel.begin_batch_add()
        for i in range(4):
            panel.add_tab(f"会话 {i}", session_id=str(i))
            panel.update_tab_project(i, "项", "#778899")
            panel.update_tab_streaming(i, True)
        panel.end_batch_add()
        item = panel._items[2]
        assert isinstance(item, TabItem) and item._streaming and item._project_initials == "项"
        assert item._hover_timer is None
        item.set_compact(True)
        for i in range(20):
            item.set_title(f"标题 {i}")
            item.set_question(i % 2 == 0)
        batch_install_hover_tooltips(panel)
        assert not item._icon_widget.findChildren(_HoverTooltipFilter)
        assert item._icon_widget.toolTip() == "标题 19\n正在生成…"
        item.enterEvent(QEvent(QEvent.Enter))
        timer = item._hover_timer
        assert timer.interval() == 350 and timer.isActive()
        item.leaveEvent(QEvent(QEvent.Leave))
        assert not timer.isActive()
        item._hover_card = MagicMock()
        item.leaveEvent(QEvent(QEvent.Leave))
        assert item._hover_timer is timer and timer.interval() == 140 and timer.isActive()
        item.enterEvent(QEvent(QEvent.Enter))
        assert timer.interval() == 350 and timer.isActive()
        item._suppress_hover_card()
        assert not timer.isActive()
        item._hover_card.hide_card.assert_called_once()

    def test_batch_add_nested_balance(self, panel):
        """嵌套 begin/end 成对时仅最外层结束统一重建一次（C1）"""
        panel.begin_batch_add()
        panel.begin_batch_add()
        with patch.object(panel, "_rebuild_team_layout", wraps=panel._rebuild_team_layout) as m:
            panel.add_tab("tab-A")
            panel.end_batch_add()  # 内层结束：深度仍为 1，不重建
            assert m.call_count == 0
            panel.add_tab("tab-B")
            panel.end_batch_add()  # 外层结束：深度归零，重建一次
            assert m.call_count == 1
        assert panel.count == 2

    def test_batch_add_then_team_group_works(self, panel):
        """批量添加后团队归属仍可正常分组（C1 不破坏团队布局）"""
        panel.begin_batch_add()
        for i in range(3):
            panel.add_tab(f"tab-{i}")
        panel.end_batch_add()
        panel.set_tab_team(0, "team-A")
        panel.set_tab_team(1, "team-A")
        grp = panel._team_groups.get("team-A")
        assert grp is not None
        # 团队容器已进入列表布局
        layout_widgets = [panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count())]
        assert grp in [w for w in layout_widgets if w is not None]

    def test_remove_tab(self, panel):
        panel.add_tab("会话A")
        panel.add_tab("会话B")
        panel.remove_tab(0)
        assert panel.count == 1

    def test_remove_last_tab(self, panel):
        panel.add_tab("会话A")
        panel.remove_tab(0)
        assert panel.count == 0
        assert panel.active_index == -1

    def test_set_active_index(self, panel):
        panel.add_tab("会话A")
        panel.add_tab("会话B")
        panel.set_active_index(1)
        assert panel.active_index == 1
        assert panel._items[1]._selected is True
        assert panel._items[0]._selected is False

    def test_remove_active_tab_switches_to_adjacent(self, panel):
        panel.add_tab("会话A")
        panel.add_tab("会话B")
        panel.set_active_index(0)
        panel.remove_tab(0)  # 移除当前选中的
        assert panel.active_index == 0  # 切换到剩下的第一个

    def test_update_tab_title(self, panel):
        panel.add_tab("旧标题")
        panel.update_tab_title(0, "新标题")
        assert panel._items[0]._title == "新标题"

    def test_tab_selected_signal(self, panel, qtbot):
        """验证选中 Tab 时发射信号"""
        with qtbot.waitSignal(panel.tabSelected, timeout=1000) as blocker:
            panel.add_tab("会话A")

        assert blocker.args == [0]

    def test_tab_close_requested_signal(self, panel, qtbot):
        """验证关闭 Tab 时发射信号（通过 closeRequested 间接触发）"""
        panel.add_tab("会话A")
        panel.add_tab("会话B")

        with qtbot.waitSignal(panel.tabCloseRequested, timeout=1000) as blocker:
            # 触发 item 的 closeRequested
            panel._items[1].closeRequested.emit()

        assert blocker.args == [1]


def _stretch_count(layout) -> int:
    """统计布局中 stretch（QSpacerItem，widget() is None）数量"""
    return sum(1 for i in range(layout.count()) if layout.itemAt(i) is not None and layout.itemAt(i).widget() is None)


def _outer_widgets(layout):
    """布局顶层所有 widget（不含 stretch）"""
    return [
        layout.itemAt(i).widget()
        for i in range(layout.count())
        if layout.itemAt(i) is not None and layout.itemAt(i).widget() is not None
    ]


class TestTeamGroupLayout:
    """团队分组布局完整性（回归：stretch 丢失 + 同一 widget 重复入布局 + 团队框置顶）"""

    def test_team_group_layout_single_stretch_no_duplicate(self, panel):
        """团队含 ≥2 成员 tab + 独立 tab：恰 1 个 stretch、无重复 widget、团队框置顶"""
        panel.add_tab("独立A")
        panel.add_tab("团队-1")
        panel.add_tab("团队-2")
        panel.set_tab_team(1, "teamA")
        panel.set_tab_team(2, "teamA")
        # 再新增独立 tab（历史 bug：扁平索引 insertWidget 越界插到 stretch 后）
        panel.add_tab("独立B")

        # 恰有 1 个 stretch（未丢失、未重复）
        assert _stretch_count(panel._list_layout) == 1

        # 顶层无重复 widget（历史 bug：同一 widget 被 addWidget + addItem 两次）
        outer = _outer_widgets(panel._list_layout)
        assert len(outer) == len({id(w) for w in outer}), f"顶层存在重复 widget: {outer}"

        # 团队框置顶、独立 tab 在下、stretch 最末
        # 顶层顺序：[QFrame(teamGroup), TabItem(独立A), TabItem(独立B), stretch]
        assert isinstance(outer[0], QFrame)
        assert outer[0].objectName() == "teamGroup"
        assert isinstance(outer[1], TabItem)
        assert isinstance(outer[2], TabItem)
        # stretch 在最末
        last = panel._list_layout.itemAt(panel._list_layout.count() - 1)
        assert last is not None and last.widget() is None

        assert outer[0]._team_total == 2
        assert not outer[0].findChildren(TabItem)
        assert all(not isinstance(panel._items[i], TabItem) for i in (1, 2))

    def test_tab_join_team_releases_row_and_restores_state_on_exit(self, panel, qtbot):
        from PyQt5 import sip

        panel.add_tab("独立")
        idx = panel.add_tab("新成员", project_initials="DF", project_color="#008800")
        old = panel._items[idx]
        panel.set_active_index(idx)
        panel.update_tab_streaming(idx, True)
        panel.set_tab_team(idx, "teamB")
        qtbot.waitUntil(lambda: sip.isdeleted(old))
        grp = panel._team_groups["teamB"]
        assert grp._team_streaming_count == 1 and grp._selected
        assert _outer_widgets(panel._list_layout) == [grp, panel._items[0]]
        assert _stretch_count(panel._list_layout) == 1
        panel.update_tab_title(idx, "新标题")
        panel.update_tab_capsule(idx, "leader")
        panel.set_tab_team(idx, "")
        row = panel._items[idx]
        assert isinstance(row, TabItem) and row._streaming and row._selected
        assert row._title == "新标题" and row._project_initials == "DF"
        assert not row._team_mode and not row._role_text
        assert "teamB" not in panel._team_groups

    def test_rebuild_heals_missing_stretch(self, panel):
        """历史损坏（stretch 丢失）时 rebuild 自愈：addStretch 重新创建"""
        panel.add_tab("A")
        panel.add_tab("B")
        # 模拟历史损坏：把 stretch 从布局移除
        for i in range(panel._list_layout.count()):
            item = panel._list_layout.itemAt(i)
            if item is not None and item.widget() is None:
                panel._list_layout.takeAt(i)
                break
        assert _stretch_count(panel._list_layout) == 0

        # 触发 rebuild（团队归属变化 → 快照必变）
        panel.set_tab_team(0, "teamC")
        assert _stretch_count(panel._list_layout) == 1, "rebuild 应自愈补回 stretch"

    def test_remove_team_tab_rebuilds_layout(self, panel):
        """移除团队 tab 后：布局重建无重复、stretch 完好"""
        panel.add_tab("独立")
        panel.add_tab("团队-1")
        panel.add_tab("团队-2")
        panel.set_tab_team(1, "teamD")
        panel.set_tab_team(2, "teamD")

        panel.remove_tab(1)  # 移除团队 tab

        assert _stretch_count(panel._list_layout) == 1
        outer = _outer_widgets(panel._list_layout)
        assert len(outer) == len({id(w) for w in outer}), f"移除后存在重复 widget: {outer}"
        assert panel._team_groups["teamD"]._team_total == 1
        assert panel._items[1]._title == "团队-2"
        assert panel._item_team[1] == "teamD"


def _drawer_agents(panel, team_id: str) -> list:
    """从侧栏记录构造实际抽屉使用的窗口摘要，检查顺序。"""
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.team_member_tray import team_members

    windows = [
        SimpleNamespace(_team_agent_name=item._role_text, _window_id=f"win_{i}")
        for i, item in enumerate(panel._items)
        if panel._item_team[i] == team_id
    ]
    return [m.role for m in team_members(windows)]


class TestTeamLeaderFirst:
    """团队抽屉中 leader 默认排第一个（其余成员保持添加顺序）"""

    def test_leader_is_first_when_added_last(self, panel):
        """leader 后加入也要置顶，其余成员顺序不变"""
        for agent in ("build", "plan", "leader"):
            idx = panel.add_tab(agent)
            panel.update_tab_capsule(idx, agent)
            panel.set_tab_team(idx, "teamL")

        assert _drawer_agents(panel, "teamL") == ["leader", "build", "plan"]

    def test_leader_is_first_when_added_first(self, panel):
        """leader 先加入也置顶（结果一致）"""
        for agent in ("leader", "build", "review"):
            idx = panel.add_tab(agent)
            panel.update_tab_capsule(idx, agent)
            panel.set_tab_team(idx, "teamL")

        assert _drawer_agents(panel, "teamL") == ["leader", "build", "review"]

    def test_no_leader_keeps_add_order(self, panel):
        """团队无 leader → 顺序保持添加顺序"""
        for agent in ("build", "plan", "review"):
            idx = panel.add_tab(agent)
            panel.update_tab_capsule(idx, agent)
            panel.set_tab_team(idx, "teamL")

        assert _drawer_agents(panel, "teamL") == ["build", "plan", "review"]

    def test_multiple_leaders_all_top_keep_relative_order(self, panel):
        """多个 leader：全部置顶，leader 之间保持添加顺序，非 leader 顺序不变"""
        for agent in ("build", "leader", "plan", "leader", "review"):
            idx = panel.add_tab(agent)
            panel.update_tab_capsule(idx, agent)
            panel.set_tab_team(idx, "teamL")

        assert _drawer_agents(panel, "teamL") == ["leader", "leader", "build", "plan", "review"]

    def test_leader_capsule_set_after_team_join_still_top(self, panel):
        """胶囊是在加入团队后才补设的常见时序：加入时无胶囊 → 设置胶囊即置顶"""
        # 先添加成员 + 设胶囊 + 归档团队
        for agent in ("build", "plan"):
            idx = panel.add_tab(agent)
            panel.update_tab_capsule(idx, agent)
            panel.set_tab_team(idx, "teamL")
        # 后加入 leader 再补胶囊（触发 rebuild 置顶）
        idx = panel.add_tab("leader")
        panel.update_tab_capsule(idx, "leader")
        panel.set_tab_team(idx, "teamL")

        assert _drawer_agents(panel, "teamL") == ["leader", "build", "plan"]


class TestUIPluginRow:
    """侧栏插件行与插件扩展菜单的交互。"""

    def test_clicking_plugin_title_activates_row(self, panel, qtbot):
        row = UIPluginRow("测试插件", None, panel, plugin_name="test", card_id="card_x")
        panel.layout().addWidget(row)
        panel.resize(280, 80)
        panel.show()
        row.show()
        received = []
        row.clicked.connect(lambda: received.append(True))

        qtbot.mouseClick(row._title_label, Qt.LeftButton)

        assert received == [True]

    def test_plugin_row_does_not_open_or_forward_context_menu(self, panel):
        from PyQt5.QtCore import QPoint
        from PyQt5.QtGui import QContextMenuEvent
        from PyQt5.QtWidgets import QApplication

        row = UIPluginRow("测试插件", None, panel, plugin_name="test", card_id="card_x")
        point = QPoint(5, 5)
        with patch.object(panel, "contextMenuEvent") as panel_menu:
            assert row.contextMenuPolicy() == Qt.PreventContextMenu
            QApplication.sendEvent(row, QContextMenuEvent(QContextMenuEvent.Mouse, point, row.mapToGlobal(point)))
            panel_menu.assert_not_called()


    def test_plugin_grid_context_menu_can_move_card(self, panel, qtbot):
        """独立的插件扩展弹窗仍可用菜单调整浮动卡位置。"""
        cards = {
            "sys_card": MagicMock(title="系统卡", plugin_name="sys_plugin", metadata={}),
            "custom_card": MagicMock(title="自定义卡", plugin_name="custom_plugin", metadata={}),
        }
        sys_plugin = MagicMock(is_system=True)
        custom_plugin = MagicMock(is_system=False)
        fake_pm = MagicMock()
        fake_pm.get_plugin.side_effect = lambda name: sys_plugin if name == "sys_plugin" else custom_plugin
        fake_registry = MagicMock()
        fake_registry.get_floating_cards.return_value = cards
        fake_registry.get_sidebar_items.return_value = []  # Phase D：独立侧边栏项为空

        cm = MagicMock()
        cm.is_card_visible.return_value = True
        fake_win = MagicMock()

        class FakeHost(QWidget):
            _card_manager = cm
            _window_id = "w1"

            def get_current_window(self):
                return fake_win

        host = FakeHost()
        panel._test_host = host  # 强引用，避免测试结束被 GC 连带销毁 panel
        panel.setParent(host)

        with (
            patch(
                "plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", return_value=fake_registry
            ),
            patch("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", return_value=fake_pm),
        ):
            panel.refresh_ui_plugins()
            with patch("plugins.qt_frontend.widgets.tab_panel._PluginGridMenu") as menu:
                menu.return_value.width.return_value = menu.return_value.height.return_value = 100
                panel._show_custom_plugin_menu()
                _, entries, _, _, on_context = menu.call_args.args
                on_context(entries[0][2], ("position", "right"))

        assert len(panel._system_plugin_buttons) == 1
        assert len(panel._custom_plugin_entries) == 1

        assert fake_registry.move_and_reveal_card.call_args_list == [
            (("custom_card", "right"), {"main_widget": fake_win}),
        ]

    @pytest.mark.parametrize(
        ("target", "visible", "expected_show"),
        [("right", False, True), ("full", True, False), ("invalid", False, False)],
    )
    def test_position_requested_only_opens_a_hidden_card_at_a_valid_target(self, panel, target, visible, expected_show):
        """通过真实注册表选择位置。已可见不关闭，非法位置不改动。"""
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry()
        registry.register_floating_card("test", "card_1", QWidget, container="left")
        fake_win = MagicMock()

        class FakeHost(QWidget):
            _card_manager = MagicMock()
            _window_id = "w1"

            def get_current_window(self):
                return fake_win

        host = FakeHost()
        host._card_manager.is_card_visible.side_effect = lambda key, _wid: key == "card_1" and visible
        panel._test_host = host
        panel.setParent(host)
        try:
            with (
                patch.object(UIPluginRegistry, "get_instance", return_value=registry),
                patch.object(registry, "_resolve_global_host", return_value=host),
                patch.object(registry, "_show_floating_card") as show,
            ):
                panel._on_ui_plugin_position_requested("card_1", target)
                assert registry.card_placement("card_1") == ("left" if target == "invalid" else target)
                if expected_show:
                    show.assert_called_once_with("card_1", main_widget=host)
                else:
                    show.assert_not_called()
        finally:
            registry.reset()


class TestRefreshUIPluginsPoisonIsolation:
    """T3: refresh_ui_plugins 单行构造异常不中断整体刷新（毒条目跳过、正常条目保留）"""

    def test_poison_row_skipped_others_kept(self, panel):
        """UIPluginRow 构造对特定卡片抛异常 → 该行跳过，其余按钮仍生成，整体不抛异常"""
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        reg.reset()
        # ⚠️ reset() 会把 _instance 置 None，必须重新获取（否则注册进旧实例，
        # refresh_ui_plugins 里 get_instance() 拿到的是全新空实例）
        reg = UIPluginRegistry.get_instance()
        reg.register_floating_card("good-plugin", "good-card", QWidget, "top", title="Good Card")
        reg.register_floating_card("poison-plugin", "poison-card", QWidget, "top", title="Poison Card")

        # fake PluginManager：两个插件都视为系统插件（进 system_infos 分组）
        fake_info = type("Info", (), {"is_system": True})()
        fake_pm = MagicMock()
        fake_pm.get_plugin.return_value = fake_info

        real_init = UIPluginRow.__init__

        def poison_init(
            self, title, icon=None, parent=None, plugin_name="", card_id="", kind="card"
        ):
            if card_id == "poison-card":
                raise RuntimeError("poison row construction")
            real_init(self, title, icon, parent, plugin_name, card_id, kind)

        with (
            patch("plugins.qt_frontend.widgets.tab_panel.UIPluginRow.__init__", poison_init),
            patch("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", return_value=fake_pm),
        ):
            # 修复前：毒条目抛异常中断整个 refresh_ui_plugins → 这里会 propagate
            panel.refresh_ui_plugins()

        card_ids = [row._card_id for row in panel._system_plugin_buttons]
        assert card_ids == ["good-card"], f"毒条目应被跳过、正常条目保留: {card_ids}"


class TestPluginEntryGroupResolve:
    """侧边栏插件条目归属判定：overridden_by 消费（影子副本回常驻区）"""

    def test_shadow_copy_stays_in_system_area(self, panel):
        """用户根副本覆盖内置插件（overridden_by="system"）→ 条目仍归常驻区"""
        cards = {
            "shadow_card": MagicMock(title="影子卡", plugin_name="shadow_plugin", metadata={}),
            "user_card": MagicMock(title="用户卡", plugin_name="user_plugin", metadata={}),
        }
        shadow_plugin = MagicMock(is_system=False, overridden_by="system")
        user_plugin = MagicMock(is_system=False, overridden_by="")
        fake_pm = MagicMock()
        fake_pm.get_plugin.side_effect = lambda name: shadow_plugin if name == "shadow_plugin" else user_plugin
        fake_registry = MagicMock()
        fake_registry.get_floating_cards.return_value = cards
        fake_registry.get_sidebar_items.return_value = []
        fake_registry.get_window_infos.return_value = []

        with (
            patch(
                "plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", return_value=fake_registry
            ),
            patch("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", return_value=fake_pm),
        ):
            panel.refresh_ui_plugins()

        assert [row._card_id for row in panel._system_plugin_buttons] == ["shadow_card"]
        assert [entry[1] for entry in panel._custom_plugin_entries] == ["user_card"]

    def test_pinned_plugin_moves_to_system_top(self, panel, isolated_app_state):
        """被固定的用户插件：进常驻区且置顶（即使标题字母序靠后）"""
        cards = {
            "sys_card": MagicMock(title="A系统卡", plugin_name="sys_plugin", metadata={}),
            "pinned_card": MagicMock(title="Z固定卡", plugin_name="pinned_plugin", metadata={}),
        }
        sys_plugin = MagicMock(is_system=True, overridden_by="")
        pinned_plugin = MagicMock(is_system=False, overridden_by="")
        fake_pm = MagicMock()
        fake_pm.get_plugin.side_effect = lambda name: sys_plugin if name == "sys_plugin" else pinned_plugin
        fake_registry = MagicMock()
        fake_registry.get_floating_cards.return_value = cards
        fake_registry.get_sidebar_items.return_value = []
        fake_registry.get_window_infos.return_value = []
        isolated_app_state.set("pinned_plugins", ["pinned_plugin"])

        with (
            patch(
                "plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", return_value=fake_registry
            ),
            patch("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", return_value=fake_pm),
        ):
            panel.refresh_ui_plugins()

        # 固定项置顶：排在系统条目之前（标题字母序靠后也不影响）
        assert [row._card_id for row in panel._system_plugin_buttons] == ["pinned_card", "sys_card"]
        assert [e[1] for e in panel._custom_plugin_entries] == ["pinned_card"]
        assert panel._custom_plugin_badge.text() == "1"
        assert not panel._custom_plugin_card.isHidden()


class TestTabItemTitleHoverScroll:
    """侧栏会话标题：超宽从右侧省略 + 悬停横向滚动播放全文"""

    def test_title_label_right_elided(self, qtbot):
        item = TabItem("超长会话标题" * 20)
        qtbot.addWidget(item)
        lbl = item._title_label
        assert lbl._elide_mode == Qt.ElideRight, "会话标题应从尾部省略（前段辨识度最高）"
        lbl.resize(60, 20)
        lbl._update_elided()
        assert lbl.text() != lbl._full_text
        assert lbl.text().endswith("…"), f"右侧省略应以省略号收尾：{lbl.text()!r}"

    def test_title_label_hover_scroll_enabled(self, qtbot):
        item = TabItem("超长会话标题" * 20)
        qtbot.addWidget(item)
        lbl = item._title_label
        assert lbl._hover_scroll is True, "会话标题应开启 hover 滚动播放"
        lbl.resize(60, 20)
        assert lbl._scroll_overflow_px() > 0, "超长标题应算得出可滚距离"


class TestPluginPinFlow:
    """固定端到端：行信号（已连接）→ app_state 落盘 → 刷新分区 → 取消固定回落"""

    def test_pin_signal_flow(self, panel, isolated_app_state):
        cards = {"custom_card": MagicMock(title="用户卡", plugin_name="custom_plugin", metadata={})}
        custom_plugin = MagicMock(is_system=False, overridden_by="")
        fake_pm = MagicMock()
        fake_pm.get_plugin.return_value = custom_plugin
        fake_registry = MagicMock()
        fake_registry.get_floating_cards.return_value = cards
        fake_registry.get_sidebar_items.return_value = []
        fake_registry.get_window_infos.return_value = []

        with (
            patch(
                "plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance", return_value=fake_registry
            ),
            patch("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", return_value=fake_pm),
        ):
            panel.refresh_ui_plugins()
            assert [entry[1] for entry in panel._custom_plugin_entries] == ["custom_card"]

            # 固定：弹窗右键 → 写 app_state → 刷新后条目进常驻区
            with patch("plugins.qt_frontend.widgets.tab_panel._PluginGridMenu") as menu:
                menu.return_value.width.return_value = menu.return_value.height.return_value = 100
                panel._show_custom_plugin_menu()
                _, entries, _, _, on_context = menu.call_args.args
                on_context(entries[0][2], ("pin", "custom_plugin"))
            assert isolated_app_state.get("pinned_plugins") == ["custom_plugin"]
            assert [r._card_id for r in panel._system_plugin_buttons] == ["custom_card"]
            assert [entry[1] for entry in panel._custom_plugin_entries] == ["custom_card"]
            assert not panel._custom_plugin_card.isHidden()
            assert panel._custom_plugin_badge.text() == "1"
            assert len(panel._plugin_infos) == 1

            # 全部固定之后仍然能从相同入口取消固定。
            with patch("plugins.qt_frontend.widgets.tab_panel._PluginGridMenu") as menu:
                menu.return_value.width.return_value = menu.return_value.height.return_value = 100
                panel._show_custom_plugin_menu()
                _, entries, _, _, on_context = menu.call_args.args
                on_context(entries[0][2], ("pin", "custom_plugin"))
            assert isolated_app_state.get("pinned_plugins") == []
            assert [entry[1] for entry in panel._custom_plugin_entries] == ["custom_card"]

    def test_custom_plugin_row_has_single_tooltip_filter(self, panel):
        """插件扩展行只挂行级一份 tooltip filter，图标不得再单独挂（双 tooltip 回归）

        UIPluginRow 构造时给图标 setToolTip，全局 monkey-patch 会自动装一个
        filter；插件扩展行又在父行 install_hover_tooltip。鼠标落在图标上时两个
        filter 同时触发，同屏弹两个气泡。项目惯例（见「新建对话」行）是只挂
        行级一份，子控件不挂。
        """
        from plugins.qt_frontend.widgets.simple_hover_tooltip import _filters

        row = panel._custom_plugin_row
        icon = row._icon_label
        title = row._title_label
        assert id(row) in _filters, "插件扩展行应有行级 tooltip filter"
        assert id(icon) not in _filters, "图标不应单独挂 tooltip filter（双 tooltip）"
        assert not icon.toolTip(), "图标 tooltip 应清空，提示统一由行级 filter 承担"
        # 真正的第二来源：_ElidedLabel 构造时 setToolTip(全文)，全局 monkey-patch
        # 给它装了 filter；鼠标压在文字上时和行级 filter 弹两个气泡。
        assert not title.toolTip(), "文字标签 tooltip 应清空（_ElidedLabel 默认挂的），否则行级 + 标签双 tooltip"


class TestCustomEntryTakeover:
    """内置「插件扩展」行的插件接管：文案/点击由注册信息提供，卸载后回落内置弹窗"""

    @staticmethod
    def _refresh(panel, sidebar_items):
        fake_registry = MagicMock()
        fake_registry.get_floating_cards.return_value = {}
        fake_registry.get_sidebar_items.return_value = list(sidebar_items)
        fake_registry.get_window_infos.return_value = []
        fake_pm = MagicMock()
        fake_pm.get_plugin.return_value = MagicMock(
            is_system=True, overridden_by="", icon_config=None
        )
        with (
            patch(
                "plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance",
                return_value=fake_registry,
            ),
            patch(
                "plugins.extension_host.managers.plugin_manager.PluginManager.get_instance",
                return_value=fake_pm,
            ),
        ):
            panel.refresh_ui_plugins()

    @staticmethod
    def _takeover_item(label="插件扩展", on_click=None):
        from plugins.qt_frontend.ui_plugin_registry import SidebarItemInfo

        return SidebarItemInfo(
            plugin_name="plugin-hub",
            item_id="plugin-hub",
            label=label,
            group="system",
            on_click=on_click or (lambda ctx: None),
            metadata={"replaces_builtin_entry": "custom_plugins"},
        )

    def test_takeover_rebinds_row_and_click(self, panel, monkeypatch):
        dispatched = []
        monkeypatch.setattr(
            panel, "_on_sidebar_item_clicked", lambda info: dispatched.append(info.item_id)
        )
        info = self._takeover_item(label="插件扩展")
        self._refresh(panel, [info])
        assert panel._custom_entry_takeover is info
        # 位置不变：仍是同一行控件（宿主维护样式/紧凑态/徽标），只换了数据来源
        panel._custom_plugin_row.clicked.emit()
        assert dispatched == ["plugin-hub"]

    def test_takeover_applies_registered_label(self, panel):
        info = self._takeover_item(label="我的插件")
        self._refresh(panel, [info])
        assert panel._custom_plugin_row._title == "我的插件"

    def test_without_takeover_falls_back_to_builtin_row(self, panel):
        self._refresh(panel, [])
        assert panel._custom_entry_takeover is None
        assert panel._custom_plugin_row._title == "插件扩展"


def test_update_button_remains_cancelable_during_download(panel, qtbot, monkeypatch):
    row = panel._personal_account_row
    button = row._update_btn
    checker = MagicMock()
    monkeypatch.setattr(row, "_update_checker", checker)
    panel.resize(280, 500)
    panel.show()
    row._on_update_available_changed({"version": "99.0"})
    row._on_update_download_state({"status": "idle"})
    checker.get_download_state.return_value = {"status": "idle"}
    qtbot.waitUntil(button.isVisible)
    qtbot.mouseClick(button, Qt.LeftButton)
    checker.download_available_update.assert_called_once()

    checker.get_download_state.return_value = {"status": "downloading"}
    row._on_update_download_state({"status": "downloading", "progress": 25})
    assert button.progress() == 25 and "取消下载" in button.toolTip()
    row._on_update_available_changed(None)
    assert button.isVisible()
    qtbot.mouseClick(button, Qt.LeftButton)
    checker.cancel_download.assert_called_once()
    row._on_update_download_state({"status": "cancelling", "progress": 25})
    assert not button.isEnabled()

    row._on_update_available_changed({"version": "99.0"})
    row._on_update_download_state({"status": "idle"})
    assert button.isEnabled() and button.progress() < 0
    assert "下载更新" in button.toolTip()
