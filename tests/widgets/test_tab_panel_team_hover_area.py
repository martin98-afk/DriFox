# -*- coding: utf-8 -*-
"""团队入口在悬停时以操作按钮替换人数，保持标题位置和行高。"""

from unittest.mock import patch

import pytest
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.widgets.tab_panel import TabPanel


@pytest.fixture
def isolated_app_state(tmp_path, monkeypatch):
    """app_state 隔离到 tmp_path（不读写真实缓存文件）"""
    from plugins.foundation.utils import app_state

    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "app_state.json")
    monkeypatch.setattr(app_state, "_cache", None)


@pytest.fixture
def panel(qtbot):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        p = TabPanel()
    # 团队框只在列表模式创建，显式 pin（避免本机树模式残留导致 KeyError）
    p.set_mode("list", persist=False)
    qtbot.addWidget(p)
    return p


class TestTeamHoverButtonArea:
    """hover 操作按钮占位：显隐不重排"""

    def _setup_team(self, panel, team_id="run_1"):
        idx = panel.add_tab("会话A")
        panel.set_tab_team(idx, team_id)
        grp = panel._team_groups[team_id]
        return idx, grp

    def test_hover_buttons_keep_name_x_constant(self, panel, qtbot, isolated_app_state):
        """操作按钮显隐前后团队名 x 恒定"""
        _, grp = self._setup_team(panel)
        panel.show()
        qtbot.waitExposed(panel)
        QApplication.processEvents()

        badge = grp._team_badge
        name = grp._team_name_label
        btn_area = grp._team_btn_area
        assert btn_area is not None and not btn_area.isHidden(), "按钮区展开态应始终可见"
        assert badge.isVisible() and badge.text() == "1"
        name_x_before = name.geometry().x()

        # hover 进入：操作按钮 hidden→visible
        grp._team_header.enterEvent(None)
        assert grp._team_close_btn.isVisible() and grp._team_badge.isHidden()
        QApplication.processEvents()
        assert name.geometry().x() == name_x_before, "hover 显示按钮后团队名不得横移"

        # hover 离开：操作按钮恢复隐藏
        grp._team_header.leaveEvent(None)
        assert not grp._team_close_btn.isVisible() and grp._team_badge.isVisible()
        QApplication.processEvents()
        assert name.geometry().x() == name_x_before, "hover 隐藏按钮后团队名不得横移"

    def test_header_height_constant_across_hover(self, panel, qtbot, isolated_app_state):
        """hover 显隐前后 header 高度恒定（容器高度吸收按钮高度）"""
        _, grp = self._setup_team(panel)
        panel.show()
        qtbot.waitExposed(panel)
        QApplication.processEvents()

        header = grp._team_header
        h_before = header.height()
        assert h_before > 0, "布局生效后 header 应有实际高度"

        grp._team_header.enterEvent(None)
        assert grp._team_close_btn.isVisible() and grp._team_badge.isHidden()
        QApplication.processEvents()
        assert header.height() == h_before, "hover 显示按钮后 header 高度不得变化"

        grp._team_header.leaveEvent(None)
        assert not grp._team_close_btn.isVisible() and grp._team_badge.isVisible()
        QApplication.processEvents()
        assert header.height() == h_before, "hover 隐藏按钮后 header 高度不得变化"

    def test_compact_mode_hides_btn_area(self, panel, qtbot, isolated_app_state):
        """折叠态占位容器整体隐藏（窄条无按钮区空白），展开态恢复"""
        _, grp = self._setup_team(panel)
        panel.show()
        qtbot.waitExposed(panel)

        panel._apply_team_compact(grp, True)
        assert grp._team_btn_area.isHidden(), "折叠态按钮占位容器应隐藏"

        panel._apply_team_compact(grp, False)
        assert not grp._team_btn_area.isHidden(), "展开态按钮占位容器应恢复"

    def test_idle_state_no_persistent_blank(self, panel, qtbot, isolated_app_state):
        """#11/#12 回归：非 hover 空闲态不得有常驻空白区

        #11：btn_area setFixedSize(68,20) 恒占位 → 右侧 68px 空白 + grp 最小宽
        被撑到 154；现只定高不定宽，空闲零占位。
        #12：人数在团队名右侧。
        """
        _, grp = self._setup_team(panel)
        panel.show()
        qtbot.waitExposed(panel)
        QApplication.processEvents()

        badge = grp._team_badge
        name = grp._team_name_label
        btn_area = grp._team_btn_area

        # 空闲态按钮区零宽度（不占位，hover 才展开从标题借空间）
        assert btn_area.width() <= 1, f"空闲态按钮区应零占位，实际 {btn_area.width()}px（#11 常驻空白回归）"
        # grp 最小宽回落：窄侧边栏不再被撑出横向空白
        assert grp.minimumSizeHint().width() <= 120, (
            f"grp 最小宽应回落（回归时 154），实际 {grp.minimumSizeHint().width()}"
        )
        assert badge.isVisible() and badge.geometry().left() > name.geometry().right()

    def test_badge_counts_members_and_prioritizes_questions(self, panel, qtbot, isolated_app_state):
        first, grp = self._setup_team(panel)
        second, _ = self._setup_team(panel)
        panel.show()
        qtbot.waitExposed(panel)
        panel.update_tab_streaming(first, True)
        assert grp._team_icon._ring_state == "streaming"
        panel.update_tab_question(second, True)
        assert grp._team_badge.text() == "2" and "1 人待确认" in grp._team_badge.toolTip()
        assert grp._team_icon._ring_state == "question"
        panel.remove_tab(second)
        assert grp._team_badge.text() == "1"
        assert grp._team_icon._ring_state == "streaming"
        panel.update_tab_streaming(first, False, True)
        assert grp._team_icon._ring_state == "error"

    def test_narrow_panel_hover_name_not_crushed(self, panel, qtbot, isolated_app_state):
        """窄栏 + hover：团队标题不被 badge 挤压"""
        _, grp = self._setup_team(panel)
        panel.show()
        qtbot.waitExposed(panel)

        badge = grp._team_badge
        name = grp._team_name_label
        grp._team_streaming_count = 12
        grp._team_question_count = 0
        panel._update_team_badge(grp)
        panel.resize(180, 500)
        QApplication.processEvents()

        grp._team_header.enterEvent(None)
        assert grp._team_close_btn.isVisible() and grp._team_badge.isHidden()
        QApplication.processEvents()
        QApplication.processEvents()

        assert badge.isHidden(), "窄栏 hover 下 badge 仍应隐藏"
        assert name.width() > 0, f"团队标题应保留可用宽度，实际 {name.width()}"
