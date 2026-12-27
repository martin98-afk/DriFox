# -*- coding: utf-8 -*-
"""团队共享一个侧栏入口。输入框上的抽屉按团队记住收起状态。"""

from unittest.mock import patch

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.tab_panel import TabPanel


@pytest.fixture
def isolated_app_state(tmp_path, monkeypatch):
    """app_state 隔离到 tmp_path（不读写真实缓存文件）"""
    from plugins.foundation.utils import app_state

    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "app_state.json")
    monkeypatch.setattr(app_state, "_cache", None)


@pytest.fixture
def panel(qtbot, isolated_app_state):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        p = TabPanel()
    p.set_mode("list", persist=False)
    qtbot.addWidget(p)
    return p


def _add_member(panel, role, team_id="run_1"):
    index = panel.add_tab("会话")
    panel.update_tab_capsule(index, role)
    panel.set_tab_team(index, team_id)
    return index


def test_single_entry_reactivates_member_after_index_changes(panel, qtbot):
    ordinary = panel.add_tab("个人会话")
    first = _add_member(panel, "build")
    leader = _add_member(panel, "leader")
    second = _add_member(panel, "build")
    panel.show()
    qtbot.waitExposed(panel)
    group = panel._team_groups["run_1"]
    header = group._team_header
    assert group.isVisible() and group._team_badge.text() == "3"
    assert all(not isinstance(panel._items[i], QWidget) for i in (first, leader, second))
    QTest.mouseClick(header, Qt.LeftButton)
    assert panel.active_index == leader
    panel.set_active_index(second)
    target = panel._items[second]
    panel.set_active_index(ordinary)
    panel.remove_tab(first)
    QTest.mouseClick(header, Qt.LeftButton)
    assert panel._items[panel.active_index] is target
    assert group._selected and not panel.team_collapsed("run_1")
    panel.remove_tab(panel.active_index)
    assert panel._items[panel.active_index]._role_text == "leader"
    assert group._team_badge.text() == "1"
    panel.remove_tab(panel.active_index)
    assert "run_1" not in panel._team_groups
    assert panel.active_index == ordinary


def test_drawer_state_per_run_persisted(panel, qtbot):
    from plugins.foundation.utils import app_state as state

    _add_member(panel, "leader")
    _add_member(panel, "leader", "run_2")
    panel.toggle_team_drawer("run_1")
    assert panel.team_collapsed("run_1") and not panel.team_collapsed("run_2")
    qtbot.waitUntil(lambda: state.get("team_groups_collapsed", {}).get("run_1") is True)
    panel.toggle_team_drawer("run_1")
    qtbot.waitUntil(lambda: state.get("team_groups_collapsed", {}).get("run_1") is False)


def test_drawer_toggles_without_sidebar_team_group(panel, qtbot):
    """单窗口化活动条模式：侧栏行由活动条投影，不建团队框，抽屉折叠仍须生效。"""
    from plugins.foundation.utils import app_state as state

    panel.add_tab(title="对话")  # 与 ActivityStrip.apply 一致：不传 team_id
    assert "run_active" not in panel._team_groups
    emitted = []
    panel.teamMembersChanged.connect(lambda: emitted.append(1))
    panel.toggle_team_drawer("run_active")
    assert panel.team_collapsed("run_active")
    assert len(emitted) == 1
    qtbot.waitUntil(lambda: state.get("team_groups_collapsed", {}).get("run_active") is True)
    panel.toggle_team_drawer("run_active")
    assert not panel.team_collapsed("run_active")
    assert len(emitted) == 2
    qtbot.waitUntil(lambda: state.get("team_groups_collapsed", {}).get("run_active") is False)


def test_active_member_leaving_restores_ordinary_tab(panel, qtbot):
    member = _add_member(panel, "build")
    other = _add_member(panel, "review")
    panel.show()
    qtbot.waitExposed(panel)
    panel.set_tab_team(member, "")
    group = panel._team_groups["run_1"]
    assert group.isVisible() and not group._selected
    assert panel._items[member].isVisible() and panel._items[member]._selected
    QTest.mouseClick(group._team_header, Qt.LeftButton)
    assert panel.active_index == other
    assert group._team_badge.text() == "1"
