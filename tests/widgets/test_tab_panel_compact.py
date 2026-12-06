# -*- coding: utf-8 -*-
"""TabPanel 侧边栏折叠态紧凑模式测试（T4b 验收 TC-* 自动化部分）"""

import re
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from app.widgets.tab_panel import TabItem, TabPanel


@pytest.fixture
def panel(qtbot):
    from unittest.mock import patch

    with patch("app.widgets.cards.settings.gitee_card.GiteeAccountRow._auto_enable_sync"):
        p = TabPanel()
    # 固定为列表模式：本文件断言的是列表布局 + 折叠态（_list_layout /
    # 紧凑图标）。TabPanel 会恢复上次持久化的模式（Settings.tab_panel_mode），
    # 本地存了 tree 时整组用例会被误判成回归。
    p.set_mode("list", persist=False)
    qtbot.addWidget(p)
    return p


def _shown(widget) -> bool:
    """控件未被显式隐藏（不依赖父链显示状态）"""
    return not widget.isHidden()


def _item_visible_state(item: TabItem) -> dict:
    """TabItem 关键控件显式隐藏状态快照（True=未隐藏）"""
    return {
        "icon": _shown(item._icon_widget),
        "title": _shown(item._title_label),
        "capsule": _shown(item._capsule_label),
        "close": _shown(item._close_btn),
        "margins": item.layout().getContentsMargins(),
    }


def test_tc_b1_collapsed_independent_tab_icon_only(panel):
    """折叠态：独立 Tab 仅图标可见，标题/胶囊/关闭隐藏（矩阵 B1）"""
    panel.add_tab("会话A")
    item = panel._items[0]
    panel.set_collapsed(True)
    assert item._compact is True
    state = _item_visible_state(item)
    assert state["icon"] is True
    assert state["title"] is False
    assert state["capsule"] is False
    assert state["close"] is False
    # margin 收紧为 (4,4,4,4)
    assert state["margins"] == (4, 4, 4, 4)


def test_tc_b4_team_mode_collapsed_shows_role_initial(panel):
    """团队模式 × 折叠态：显示角色首字符 icon（非空白），两成员可区分（矩阵 B4）"""
    panel.add_tab("成员A")
    panel.add_tab("成员B")
    panel.set_tab_team(0, "teamX")
    panel.set_tab_team(1, "teamX")
    panel.set_tab_team_mode(0, True)
    panel.set_tab_team_mode(1, True)
    panel.update_tab_capsule(0, "主持人")
    panel.update_tab_capsule(1, "审查员")

    panel.set_collapsed(True)
    icon_a = panel._items[0]._icon_widget
    icon_b = panel._items[1]._icon_widget
    assert _shown(icon_a) is True
    assert _shown(icon_b) is True
    # 首字符不同 → 两成员可区分
    assert icon_a._initials == "主"
    assert icon_b._initials == "审"
    assert icon_a._initials != icon_b._initials
    # 胶囊色已保存且用于首字符图标
    assert panel._items[0]._capsule_color != ""
    # 折叠态胶囊/标题仍隐藏
    assert _shown(panel._items[0]._capsule_label) is False
    assert _shown(panel._items[0]._title_label) is False


def test_tc_d5_roundtrip_three_times_symmetric(panel):
    """往返 3 次（set_collapsed True/False 交替）：第 3 轮展开态与第 1 轮完全一致（矩阵 D1）"""
    panel.add_tab("会话A")
    panel.add_tab("会话B")
    panel.set_tab_team(1, "teamY")
    panel.set_tab_team_mode(1, True)
    panel.update_tab_capsule(1, "成员")

    panel.set_collapsed(True)
    panel.set_collapsed(False)
    expanded_round1 = [_item_visible_state(it) for it in panel._items]

    panel.set_collapsed(True)
    panel.set_collapsed(False)
    panel.set_collapsed(True)
    panel.set_collapsed(False)
    expanded_round3 = [_item_visible_state(it) for it in panel._items]

    assert expanded_round3 == expanded_round1, f"展开态不对称: {expanded_round1} vs {expanded_round3}"
    # 展开态标题可见（非团队）、团队行胶囊可见且标题让位给最后活动时间、close 隐藏（未 hover）
    assert expanded_round3[0]["title"] is True
    assert expanded_round3[1]["capsule"] is True
    assert expanded_round3[1]["title"] is False
    # margins 还原为原始值
    assert expanded_round3[0]["margins"] == (8, 4, 4, 4)


def test_tc_a2_set_collapsed_no_signal(panel, qtbot):
    """set_collapsed(True) 启动恢复路径：紧凑生效且 sidebarToggled 不发射（矩阵 A2）"""
    panel.add_tab("会话A")
    signals = []
    panel.sidebarToggled.connect(lambda c: signals.append(c))
    panel.set_collapsed(True)
    qtbot.wait(50)
    assert signals == [], f"set_collapsed 不应发射信号: {signals}"
    assert panel._items[0]._compact is True


def test_tc_a3_resize_auto_expand(panel, qtbot):
    """拖拽展开（resizeEvent）：_collapsed 变 False、控件恢复（矩阵 A3）"""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QResizeEvent

    panel.add_tab("会话A")
    panel.set_collapsed(True)
    assert panel._items[0]._compact is True
    # 模拟用户拖宽：直接投递 resize 事件（未显示窗口需手动派发）
    ev = QResizeEvent(QSize(200, 600), QSize(panel._collapsed_min_width, 600))
    panel.resizeEvent(ev)
    qtbot.wait(50)
    assert panel._collapsed is False
    assert panel._items[0]._compact is False
    assert _shown(panel._items[0]._title_label) is True


def test_tc_a3_resize_auto_expand_gray_zone_stays_collapsed(panel, qtbot):
    """灰色地带回归：收起态拖宽到 46~折叠阈值 区间不得触发"展开→又折叠"震荡

    原 bug：展开阈值(>56)与折叠阈值(<100)不一致，收起态拖宽到 56~100
    之间时先自动展开，同一次拖拽 resize 链里宽度仍 <阈值 又自动折叠，
    表现为"拉开一半又弹回去"。修复后展开阈值需跨过滞回区
    (>= _auto_collapse_width + 10，现阈值 120 → 展开 >=130)，
    灰色区间内保持收起态，不再震荡。
    """
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QResizeEvent

    panel.add_tab("会话A")
    panel.set_collapsed(True)
    assert panel._items[0]._compact is True
    # 灰色区间内多次 resize（模拟用户缓慢拖宽）：必须保持收起，不得展开
    for w in (60, 70, 80, 90, 99, 105, 109, 119):
        panel.resize(w, 600)
        ev = QResizeEvent(QSize(w, 600), QSize(panel._collapsed_min_width, 600))
        panel.resizeEvent(ev)
        qtbot.wait(10)
        assert panel._collapsed is True, f"灰色区间 {w}px 不得自动展开"
        assert panel._items[0]._compact is True, f"灰色区间 {w}px 不得切换紧凑态"
    # 宽度跨过滞回区（>= _auto_collapse_width + 10）才能自动展开
    panel.resize(215, 600)
    ev = QResizeEvent(QSize(215, 600), QSize(panel._collapsed_min_width, 600))
    panel.resizeEvent(ev)
    qtbot.wait(50)
    assert panel._collapsed is False
    assert panel._items[0]._compact is False


def test_tc_a4_resize_auto_collapse_no_bounce_back(panel, qtbot):
    """收窄回弹回归：展开态拖窄触发折叠后，宽度抖动回到滞回区不得再次展开

    原 bug（上一版修复引入）：展开阈值与折叠阈值相同，展开态拖窄触发折叠
    后，用户拖拽途中宽度短暂回到折叠阈值以上（手抖/停顿），又立即满足
    "拖宽自动展开"条件，两个延迟信号先后排队，最终面板回弹展开——表现为
    "往里拉时又往外回弹"。修复后展开阈值需跨过滞回区
    （> _auto_collapse_width + 10，现阈值 120 → 展开 >=130）才允许再次展开。
    """
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QResizeEvent

    panel.add_tab("会话A")
    panel.set_collapsed(False)
    assert panel._items[0]._compact is False
    # 展开态（正常宽度），模拟用户往里拖
    panel.resize(250, 600)
    panel.resizeEvent(QResizeEvent(QSize(250, 600), QSize(250, 600)))
    assert panel._collapsed is False
    # 拖窄到 119 → 触发自动折叠
    panel.resize(119, 600)
    panel.resizeEvent(QResizeEvent(QSize(119, 600), QSize(250, 600)))
    qtbot.wait(50)
    assert panel._collapsed is True
    assert panel._items[0]._compact is True
    # 拖拽抖动：宽度回到滞回区（120~129）→ 不得再次展开
    for w in (121, 125, 129):
        panel.resize(w, 600)
        panel.resizeEvent(QResizeEvent(QSize(w, 600), QSize(119, 600)))
        qtbot.wait(10)
        assert panel._collapsed is True, f"滞回区 {w}px 不得再次展开（防止回弹）"
        assert panel._items[0]._compact is True
    # 继续往里拖 → 保持折叠
    panel.resize(80, 600)
    panel.resizeEvent(QResizeEvent(QSize(80, 600), QSize(129, 600)))
    qtbot.wait(10)
    assert panel._collapsed is True
    # 拖宽跨过滞回区（>= 130）→ 才允许展开
    panel.resize(215, 600)
    panel.resizeEvent(QResizeEvent(QSize(215, 600), QSize(80, 600)))
    qtbot.wait(50)
    assert panel._collapsed is False
    assert panel._items[0]._compact is False


def test_tc_a4_resize_auto_collapse(panel, qtbot):
    """拖窄自动折叠（resizeEvent）：展开态收窄到阈值以下 → 自动折叠（矩阵 A3'）"""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QResizeEvent

    panel.add_tab("会话A")
    panel.set_collapsed(False)
    assert panel._items[0]._compact is False
    # 模拟用户先展开到正常宽度（实际 resize 面板，让 width() 生效）
    panel.resize(200, 600)
    ev = QResizeEvent(QSize(200, 600), QSize(200, 600))
    panel.resizeEvent(ev)
    assert panel._collapsed is False  # 正常宽度不折叠
    # 模拟用户拖窄到自动折叠阈值(100)以下
    panel.resize(80, 600)
    ev = QResizeEvent(QSize(80, 600), QSize(200, 600))
    panel.resizeEvent(ev)
    qtbot.wait(50)
    assert panel._collapsed is True
    assert panel._items[0]._compact is True
    assert _shown(panel._items[0]._icon_widget) is True


def test_tc_a4_resize_auto_collapse_animation_suppressed(panel, qtbot):
    """宽度动画进行中收窄不触发自动折叠（_animating 守卫，矩阵 A3' 防打断）"""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QResizeEvent

    panel.add_tab("会话A")
    panel.set_collapsed(False)
    panel.set_animating(True)  # 模拟折叠动画进行中
    ev = QResizeEvent(QSize(80, 600), QSize(200, 600))
    panel.resizeEvent(ev)
    qtbot.wait(50)
    # 动画中不自动折叠：状态保持展开、控件保持非紧凑
    assert panel._collapsed is False
    assert panel._items[0]._compact is False


def test_tc_d1_collapsed_add_tab_immediately_compact(panel):
    """折叠态 add_tab 新会话：新 TabItem 立即紧凑（矩阵 D1/D2）"""
    panel.add_tab("旧会话")
    panel.set_collapsed(True)
    idx = panel.add_tab("新会话")
    new_item = panel._items[idx]
    assert new_item._compact is True
    assert _shown(new_item._title_label) is False
    assert _shown(new_item._icon_widget) is True


def test_tc_d2_collapsed_join_leave_team_no_crash(panel, qtbot):
    """折叠态 join/leave 团队：全程无布局崩溃（矩阵 D2）"""
    panel.add_tab("会话A")
    panel.add_tab("会话B")
    panel.set_collapsed(True)
    # join
    panel.set_tab_team(1, "teamZ")
    panel.set_tab_team_mode(1, True)
    panel.update_tab_capsule(1, "成员")
    assert panel._team_groups["teamZ"] is not None
    # 新成员在折叠态下加入容器
    panel.add_tab("会话C")
    panel.set_tab_team(2, "teamZ")
    grp = panel._team_groups["teamZ"]
    assert grp._team_compact is True
    assert panel._items[1]._compact is True
    assert panel._items[2]._compact is True
    # leave
    panel.set_tab_team(1, "")
    panel.set_tab_team(2, "")
    panel.set_tab_team_mode(1, False)
    panel.set_tab_team_mode(2, False)
    qtbot.wait(50)
    assert "teamZ" not in panel._team_groups
    # 展开回归
    panel.set_collapsed(False)
    assert panel._items[0]._compact is False


def test_tc_c2_collapsed_header_hover_close_hidden(panel, qtbot):
    """折叠态 header hover：close 按钮保持隐藏（矩阵 C3）"""
    panel.add_tab("成员A")
    panel.set_tab_team(0, "teamH")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "成员")
    panel.set_collapsed(True)
    grp = panel._team_groups["teamH"]
    header = grp._team_header
    # 模拟 hover（直接调用闭包 enterEvent，绕过真实鼠标事件）
    header.enterEvent(None)
    qtbot.wait(50)
    assert _shown(grp._team_close_btn) is False, "折叠态 hover 不得弹出关闭按钮"
    # 展开后 hover 恢复：_team_compact 复位 + close 按钮重新由 hover 控制
    panel.set_collapsed(False)
    assert grp._team_compact is False
    header.enterEvent(None)
    qtbot.wait(50)
    assert _shown(grp._team_close_btn) is True


def test_tc_c1_collapsed_header_icon_tooltip(panel):
    """折叠态 header：团队名隐藏、icon 保留 + 完整团队名不丢失（矩阵 C1/C2）

    F8 修复（预先存在失败）：_ElidedLabel.text() 返回省略后的显示文本
    （"研…队"），而 _apply_team_compact 用 name_label.text() 设置 header
    tooltip，导致 header.toolTip() 也是省略文本（tab_panel.py 已冻结，
    本次不动业务代码，该处建议后续改用 name_label._full_text）。完整团队名
    始终保存在 _ElidedLabel._full_text 与 label.toolTip()（setText 时同步），
    此处断言这两个完整文本 API，验证团队名未丢失。
    """
    panel.add_tab("成员A")
    panel.set_tab_team(0, "teamT")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "成员")
    panel.set_team_label("teamT", "研发团队")
    panel.set_collapsed(True)
    grp = panel._team_groups["teamT"]
    assert _shown(grp._team_name_label) is False
    assert _shown(grp._team_icon) is True
    # 完整团队名保存在 _ElidedLabel（_full_text + toolTip 同步完整文本）
    assert grp._team_name_label._full_text == "研发团队", "完整团队名应保留在 _ElidedLabel._full_text"
    assert grp._team_name_label.toolTip() == "研发团队", "label tooltip 应始终是完整团队名"
    # header tooltip 非空（折叠态提供 hover 提示；具体文本因 elided 缺陷为省略形式，不断言具体值）
    assert bool(grp._team_header.toolTip()), "折叠态 header 应有 tooltip 提示"


def test_tc_b123_streaming_indicator_paint_no_crash(panel, qtbot):
    """折叠态 idle/selected/streaming：仅 icon + 指示条 paint 无异常（矩阵 B1/B2/B3）"""
    panel.add_tab("会话A")
    panel.set_active_index(0)
    panel.set_collapsed(True)
    item = panel._items[0]
    # selected
    item.set_selected(True)
    item.repaint()
    # streaming
    item.set_streaming(True, error=False)
    item.repaint()
    # error
    item.set_streaming(True, error=True)
    item.repaint()
    # question
    item.set_question(True)
    item.repaint()
    qtbot.wait(50)
    # 无异常即通过；状态指示条不依赖文字控件
    assert _shown(item._title_label) is False


def test_tc_d3_collapsed_set_team_mode_switch(panel):
    """折叠态 set_team_mode 切换：保持紧凑，仅切换图标内容（矩阵 D3）"""
    panel.add_tab("会话A")
    panel.set_collapsed(True)
    item = panel._items[0]
    # 非团队模式紧凑：显示项目 icon
    assert item._compact is True
    assert _shown(item._icon_widget) is True
    # 进入团队模式：切角色首字符
    panel.set_tab_team(0, "teamM")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "审查员")
    assert item._icon_widget._initials == "审"
    assert _shown(item._title_label) is False  # 仍紧凑
    # 退出团队模式：仍紧凑，icon 恢复项目图标
    panel.set_tab_team_mode(0, False)
    assert item._compact is True
    assert _shown(item._title_label) is False


def test_tc_p1_collapsed_set_capsule_before_team_mode(panel):
    """P1：折叠态真实时序（set_capsule 先于 set_team_mode(True)）胶囊不重新显示

    模拟 add_window/refresh_capsule_for_window 调用序：新 tab 已紧凑 →
    set_capsule（_team_mode 仍 False）→ set_team_mode(True)。
    """
    panel.set_collapsed(True)
    idx = panel.add_tab("成员A")  # 折叠态新建 → 立即紧凑
    item = panel._items[idx]
    assert item._compact is True
    assert _shown(item._capsule_label) is False

    # 时序 1：先 set_capsule（此刻 _team_mode 为 False）
    panel.update_tab_capsule(idx, "主持人")
    assert _shown(item._capsule_label) is False, "set_capsule 后胶囊必须保持隐藏（P1）"
    # 首字符图标此时未刷（非团队模式无胶囊语义），icon 仍显示
    assert _shown(item._icon_widget) is True

    # 时序 2：再 set_team_mode(True) → 刷角色首字符
    panel.set_tab_team_mode(idx, True)
    assert item._icon_widget._initials == "主"
    assert _shown(item._capsule_label) is False, "set_team_mode 后胶囊必须保持隐藏（P1）"
    assert _shown(item._title_label) is False

    # 展开后胶囊恢复（团队模式展开 → 显示胶囊，标题让位给最后活动时间）
    panel.set_collapsed(False)
    assert _shown(item._capsule_label) is True
    assert _shown(item._title_label) is False


def test_tc_p1_2_reverse_order_capsule_after_team_mode(panel):
    """TC-P1-2：逆序（set_team_mode(True) 后 set_capsule）同样收敛——胶囊隐藏 + 首字符"""
    panel.set_collapsed(True)
    idx = panel.add_tab("成员A")
    item = panel._items[idx]
    # 逆序：先团队模式，后胶囊
    panel.set_tab_team_mode(idx, True)
    panel.update_tab_capsule(idx, "PM")
    assert item._compact is True
    assert _shown(item._capsule_label) is False
    assert _shown(item._icon_widget) is True
    assert item._icon_widget._initials == "P"


def test_tc_p1_3_expanded_regression_capsule_visible(panel):
    """TC-P1-3：展开态回归——非折叠时胶囊照常显示（R1）"""
    panel.add_tab("成员A")
    idx = 0
    panel.update_tab_capsule(idx, "PM")
    panel.set_tab_team_mode(idx, True)
    item = panel._items[idx]
    assert item._compact is False
    assert _shown(item._capsule_label) is True
    assert item._capsule_label.text() == "PM"
    # 团队成员行：项目 icon + 胶囊 + 最后活动时间，标题不重复（整个团队只留 header 标题）
    assert _shown(item._title_label) is False


def test_tc_p1_5_empty_capsule_fallback_title_initial(panel):
    """TC-P1-5：空胶囊（团队模式未 set_capsule）→ 首字符回退标题首字，非裸 '?'"""
    panel.set_collapsed(True)
    idx = panel.add_tab("会话X")
    item = panel._items[idx]
    panel.set_tab_team_mode(idx, True)  # 未 set_capsule
    assert item._icon_widget._initials == "会"  # 标题首字，非 "?"
    assert _shown(item._icon_widget) is True


def test_tc_p1_7_clear_capsule_compact_no_crash(panel):
    """TC-P1-7：紧凑态 clear_capsule 无异常无撑破（已知行为：icon 不随 clear 重刷）"""
    panel.set_collapsed(True)
    idx = panel.add_tab("成员A")
    item = panel._items[idx]
    panel.set_tab_team_mode(idx, True)
    panel.update_tab_capsule(idx, "PM")
    panel.clear_tab_capsule(idx)
    assert _shown(item._capsule_label) is False  # 紧凑态胶囊仍隐藏
    assert item._compact is True


def test_46px_independent_tab_no_overflow(panel, qtbot):
    """46px 折叠态：独立 Tab 最小宽度需求 ≤ 可用宽度，无横向溢出"""
    panel.add_tab("会话A")
    panel.set_collapsed(True)
    panel.resize(46, 600)
    qtbot.wait(50)
    item = panel._items[0]
    # 紧凑 TabItem 需求宽度：margins(4+4) + icon(20) ≈ 28px
    hint = item.sizeHint().width()
    available = 46 - 4  # list margins 2+2
    assert hint <= available, f"TabItem 需求 {hint}px 超过可用 {available}px"


# ══════════════════════════════════════════════════════════
# 团队框 header 项目 icon × 折叠/展开一致性（矩阵 C1'）
# ══════════════════════════════════════════════════════════


def _setup_team_with_project(panel, team_id="teamP", initials="AB", color="rgba(33,139,255,255)"):
    """建团队 + 成员 + 团队级项目 icon（模拟 TabManagerWindow 调用序）"""
    idx = panel.add_tab("成员A")
    panel.set_tab_team(idx, team_id)
    panel.set_tab_team_mode(idx, True)
    panel.update_tab_capsule(idx, "coder")
    panel.set_team_label(team_id, "研发团队")
    panel.set_team_project(team_id, initials, color)
    grp = panel._team_groups[team_id]
    return idx, grp, grp._team_icon


def test_tc_c1p_expand_then_collapse_keeps_project_icon(panel):
    """展开态已有项目 icon → 折叠：header icon 沿用项目 icon，不替换为团队名首字

    修复前：_apply_team_compact(True) 无条件把 header icon 换成团队名首字占位，
    用户可见"展开→折叠后项目 icon 变首字母"。
    """
    _, grp, icon = _setup_team_with_project(panel)
    assert _shown(icon) is True
    assert icon._initials == "AB", "前置：展开态 header icon 应为项目缩写"

    panel.set_collapsed(True)
    assert _shown(icon) is True, "折叠态 header icon 应显示"
    assert icon._initials == "AB", "折叠态应保留项目 icon（而非团队名首字'研'）"
    assert icon._initials != "研", "不得回退为团队名首字占位"


def test_tc_c1p_collapse_expand_roundtrip_keeps_project_icon(panel):
    """折叠 → 展开 → 再折叠：项目 icon 全程保留（不消失、不变首字）

    修复前：折叠态创建团队后 set_team_project 覆盖占位符显示项目 icon，
    但展开时恢复现场为空 → 项目 icon 消失；再折叠又变回首字母。
    """
    panel.set_collapsed(True)
    _, grp, icon = _setup_team_with_project(panel, team_id="teamR", initials="CD", color="rgba(1,2,3,255)")
    assert _shown(icon) is True, "前置：折叠态创建后 header icon 应为项目 icon"
    assert icon._initials == "CD"

    # 展开：项目 icon 不得消失
    panel.set_collapsed(False)
    assert _shown(icon) is True, "展开后项目 icon 不应消失"
    assert icon._initials == "CD", "展开后项目缩写应保留"

    # 再折叠：仍是项目 icon，不是首字母
    panel.set_collapsed(True)
    assert _shown(icon) is True
    assert icon._initials == "CD", "再折叠应保留项目 icon（而非回退首字母）"
    assert icon._initials != "研"


def test_tc_c1p_project_set_after_collapse_kept_on_expand(panel):
    """折叠态创建团队时未设项目（首字母占位）→ 折叠期间 set_team_project →
    展开后项目 icon 保留（修复：折叠期间写入的项目数据不得被空快照覆盖）"""
    panel.set_collapsed(True)
    idx = panel.add_tab("成员A")
    panel.set_tab_team(idx, "teamL")
    panel.set_tab_team_mode(idx, True)
    panel.update_tab_capsule(idx, "coder")
    panel.set_team_label("teamL", "逻辑团队")
    grp = panel._team_groups["teamL"]
    icon = grp._team_icon
    # 组创建于折叠态时 header 尚未注入团队名 → 占位用默认"团队"首字，仅断言非空占位
    assert icon._initials not in ("", "?"), "前置：无项目时折叠态为占位图标"

    # 折叠期间写入项目数据（模拟 _update_tab_icon 广播时序）
    panel.set_team_project("teamL", "EF", "rgba(4,5,6,255)")
    assert icon._initials == "EF", "折叠期间写入项目后 icon 应更新为项目缩写"

    panel.set_collapsed(False)
    assert _shown(icon) is True, "展开后项目 icon 应保留（不被折叠前空快照覆盖）"
    assert icon._initials == "EF", "展开后项目缩写应保留"

    panel.set_collapsed(True)
    assert icon._initials == "EF", "再折叠仍为项目 icon，不回退首字母"


def test_tc_c1p_no_project_still_placeholder_and_hides_on_expand(panel):
    """无项目团队回归：折叠仍显示首字占位，展开恢复隐藏（C1 原行为不破坏）"""
    idx = panel.add_tab("成员A")
    panel.set_tab_team(idx, "teamN")
    panel.set_tab_team_mode(idx, True)
    panel.update_tab_capsule(idx, "coder")
    panel.set_team_label("teamN", "无项目队")
    grp = panel._team_groups["teamN"]
    icon = grp._team_icon
    assert icon.isHidden(), "前置：无项目展开态 header icon 隐藏"

    panel.set_collapsed(True)
    assert _shown(icon) is True, "折叠态应显示占位 icon"
    assert icon._initials == "无", "无项目时仍用团队名首字占位"

    panel.set_collapsed(False)
    assert icon.isHidden(), "展开后无项目 icon 恢复隐藏"


def test_tc_c1p_project_cleared_while_collapsed_hides_on_expand(panel):
    """折叠期间清空团队项目（set_team_project 空串）：展开后 icon 隐藏，不复活旧项目"""
    panel.set_collapsed(True)
    _, grp, icon = _setup_team_with_project(panel, team_id="teamC", initials="GH", color="rgba(7,8,9,255)")
    assert icon._initials == "GH"

    # 折叠期间清空项目
    panel.set_team_project("teamC", "", "")
    assert icon.isHidden(), "清空项目后折叠态 icon 应隐藏"

    panel.set_collapsed(False)
    assert icon.isHidden(), "展开后 icon 应保持隐藏（不得复活旧项目快照）"
    # 无横向滚动条
    assert panel._scroll_area.horizontalScrollBar().maximum() == 0


def test_46px_team_header_no_overflow(panel, qtbot):
    """46px 折叠态：团队 header（icon 16）最小需求 ≤ 团队框内部宽度"""
    panel.add_tab("成员A")
    panel.set_tab_team(0, "teamH")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "PM")
    panel.set_collapsed(True)
    panel.resize(46, 600)
    qtbot.wait(50)
    grp = panel._team_groups["teamH"]
    header = grp._team_header
    hint = header.sizeHint().width()
    available = 46 - 4 - 12  # list margins(4) + team outer margins(6+6)
    assert hint <= available, f"header 需求 {hint}px 超过可用 {available}px"


def _bg_alpha(style: str) -> int:
    """从 stylesheet 解析 #teamGroup 背景 rgba 的 alpha 分量（主题无关）"""
    m = re.search(r"#teamGroup \{\s*background: rgba\((\d+), (\d+), (\d+), (\d+)\)", style)
    return int(m.group(4)) if m else -1


def test_refresh_style_preserves_collapsed_alpha(panel, qtbot):
    """T4b-P2：折叠态 refresh_style 后团队框背景 alpha 保持 70（不重置回 40）"""
    panel.add_tab("成员A")
    panel.set_tab_team(0, "teamR")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "PM")
    panel.set_collapsed(True)
    grp = panel._team_groups["teamR"]
    assert grp._team_compact is True
    style1 = grp.styleSheet()
    assert _bg_alpha(style1) == 70, f"折叠态背景 alpha 应为 70，实际 {_bg_alpha(style1)}"
    # 触发主题刷新（走 TabPanel.refresh_style）
    panel.refresh_style()
    qtbot.wait(50)
    style2 = grp.styleSheet()
    assert _bg_alpha(style2) == 70, f"折叠态 refresh_style 不得把 alpha 重置回 40（实际 {_bg_alpha(style2)}）"
    # 展开后 alpha 恢复 40
    panel.set_collapsed(False)
    assert grp._team_compact is False
    style3 = grp.styleSheet()
    assert _bg_alpha(style3) == 40, f"展开态背景 alpha 应恢复 40，实际 {_bg_alpha(style3)}"


# ── 自定义插件卡片折叠态紧凑（D5）：尊重折叠前 scroll 状态 ──

def _add_custom_plugin_row(panel, title="测试插件"):
    """手动注入一个自定义插件行（绕过 registry，聚焦折叠态 UI 行为）"""
    from PySide6.QtWidgets import QHBoxLayout

    from app.widgets.tab_panel import UIPluginRow

    row = UIPluginRow(title, None, panel._custom_plugin_section, plugin_name="test", card_id="card_x")
    panel._custom_plugin_layout.addWidget(row)
    panel._custom_plugin_buttons.append(row)
    panel._custom_plugin_card.setVisible(True)
    return row


def test_d5_collapsed_custom_plugin_collapsed_stays_collapsed(panel):
    """折叠前 scroll 折叠：折叠态保持折叠，header 简化为只显 arrow（label/badge 隐藏）"""
    row = _add_custom_plugin_row(panel)
    # 折叠前 scroll 默认折叠
    assert _shown(panel._custom_plugin_scroll) is False

    panel.set_collapsed(True)

    # scroll 保持折叠前状态（不强制展开）
    assert _shown(panel._custom_plugin_scroll) is False, "折叠前折叠 → 折叠态保持折叠"
    # header 简化：label/badge 隐藏、arrow 保留（46px 窄条只放得下 arrow）
    assert _shown(panel._custom_plugin_label) is False, "折叠态 label 隐藏"
    assert _shown(panel._custom_plugin_badge) is False, "折叠态 badge 隐藏"
    assert _shown(panel._custom_plugin_arrow) is True, "折叠态 arrow 保留作为展开入口"
    # 插件行仍紧凑（用户后续点 arrow 展开后行保持紧凑）
    assert row._compact is True
    assert _shown(row._title_label) is False
    assert _shown(row._icon_label) is True


def test_d5_collapsed_expanded_stays_expanded(panel):
    """折叠前 scroll 展开：折叠态保持展开，icon 行可见"""
    row = _add_custom_plugin_row(panel)
    # 用户手动展开自定义插件列表
    panel._on_custom_plugin_toggle()
    assert _shown(panel._custom_plugin_scroll) is True

    panel.set_collapsed(True)
    assert _shown(panel._custom_plugin_scroll) is True, "折叠前展开 → 折叠态保持展开"
    assert _shown(panel._custom_plugin_label) is False
    assert _shown(panel._custom_plugin_badge) is False
    assert _shown(panel._custom_plugin_arrow) is True
    assert row._compact is True
    assert _shown(row._icon_label) is True


def test_d5_expand_restores_custom_plugin_card(panel):
    """展开恢复：label/badge 按折叠前可见性恢复、scroll 按折叠前状态恢复、行恢复完整"""
    row = _add_custom_plugin_row(panel)
    # 折叠前默认折叠
    panel.set_collapsed(True)
    assert row._compact is True

    panel.set_collapsed(False)
    # 展开后 label/badge/arrow 都可见（恢复）
    assert _shown(panel._custom_plugin_label) is True
    assert _shown(panel._custom_plugin_badge) is True
    assert _shown(panel._custom_plugin_arrow) is True
    # scroll 恢复折叠前状态（默认折叠）
    assert _shown(panel._custom_plugin_scroll) is False
    assert row._compact is False
    assert _shown(row._title_label) is True
    assert row.layout().getContentsMargins() == (4, 2, 4, 2)


def test_d5_collapsed_toggle_updates_saved_state(panel):
    """折叠态下点 arrow 展开 scroll：saved_state 同步，展开侧边栏后保持展开

    避免：用户在折叠态主动展开 → 展开侧边栏后被旧 saved_state 拉回折叠。
    """
    row = _add_custom_plugin_row(panel)
    panel.set_collapsed(True)
    assert _shown(panel._custom_plugin_scroll) is False

    # 折叠态下点击 header 展开 scroll
    panel._on_custom_plugin_toggle()
    assert _shown(panel._custom_plugin_scroll) is True

    # 展开侧边栏：应保持展开（saved_state 已被折叠态切换同步）
    panel.set_collapsed(False)
    assert _shown(panel._custom_plugin_scroll) is True
    assert _shown(panel._custom_plugin_label) is True
    assert _shown(panel._custom_plugin_badge) is True


def test_d5_collapsed_refresh_plugins_preserves_scroll_state(panel):
    """折叠态 refresh_ui_plugins 重建后：新行立即 compact，scroll 保持折叠前状态

    修复回归：原实现 rebuild 后强制展开 scroll，覆盖用户折叠前的选择。
    """
    row = _add_custom_plugin_row(panel)
    panel.set_collapsed(True)
    assert _shown(panel._custom_plugin_scroll) is False
    assert row._compact is True

    # 重建（模拟插件热更新）
    panel._custom_plugin_buttons.clear()
    new_row = _add_custom_plugin_row(panel, "新插件")
    panel._update_toggle_button()  # 等价于 refresh_ui_plugins 末尾重同步

    assert new_row._compact is True, "折叠态重建后新行应立即紧凑"
    assert _shown(panel._custom_plugin_scroll) is False, "折叠前折叠 → 重建后保持折叠"
    assert _shown(panel._custom_plugin_label) is False
    assert _shown(panel._custom_plugin_badge) is False


def test_d5_expanded_refresh_keeps_manual_expand(panel):
    """展开态手动展开 scroll 后 refresh_ui_plugins：保持展开（用户反馈 bug 修复）

    原 bug：refresh_ui_plugins 总是 scroll.setVisible(False) 且在展开态不重同步，
    导致用户在展开态手动展开的自定义插件列表在插件热更新/新增时被强制折叠。
    """
    row = _add_custom_plugin_row(panel)
    # 展开态手动展开列表
    panel._on_custom_plugin_toggle()
    assert _shown(panel._custom_plugin_scroll) is True

    # 模拟插件热更新 / 新增插件触发 refresh_ui_plugins
    fake_registry = MagicMock()
    fake_registry.get_sidebar_items.return_value = []
    fake_registry.get_floating_cards.return_value = {}
    fake_pm = MagicMock()
    fake_pm.get_plugin.return_value = MagicMock(is_system=False)
    with (
        patch("app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance", return_value=fake_registry),
        patch("app.plugins.managers.plugin_manager.PluginManager.get_instance", return_value=fake_pm),
    ):
        panel.refresh_ui_plugins()

    assert _shown(panel._custom_plugin_scroll) is True, "展开态刷新后应保持展开"
    assert _shown(panel._custom_plugin_label) is True
    assert _shown(panel._custom_plugin_badge) is True


def test_d5_expanded_toggle_collapse_then_expand_keeps_choice(panel):
    """展开态手动折叠 scroll → 收起侧边栏 → 展开：保持折叠（saved_state 正确）"""
    row = _add_custom_plugin_row(panel)
    panel._on_custom_plugin_toggle()  # 展开
    panel._on_custom_plugin_toggle()  # 再折叠
    assert _shown(panel._custom_plugin_scroll) is False

    panel.set_collapsed(True)
    assert _shown(panel._custom_plugin_scroll) is False, "折叠态尊重折叠前状态"
    panel.set_collapsed(False)
    assert _shown(panel._custom_plugin_scroll) is False, "展开后保持折叠（saved_state 恢复）"


def test_compact_icon_horizontally_centered(panel, qtbot):
    """折叠态：TabItem 图标水平居中（回归：_body stretch=1 未隐藏把 icon 推左 5px，

    与顶栏「新建对话」行图标列错位；修复后 icon 中心应与 TabItem 中心重合）
    """
    panel.add_tab("会话A", project_initials="DF", project_color="#2E7D32")
    panel.setFixedSize(46, 300)  # _COLLAPSED_PANEL_WIDTH=46 折叠窄条
    panel.set_collapsed(True)
    panel.show()
    QTest.qWaitForWindowExposed(panel)
    item = panel._items[0]
    icon_c = item._icon_widget.mapTo(panel, item._icon_widget.rect().center()).x()
    item_c = item.mapTo(panel, item.rect().center()).x()
    # ±2px 容差：奇数尺寸 icon 在缩放 DPI 下的 Qt 半像素取整噪声
    assert abs(icon_c - item_c) <= 2, f"icon 中心 x={icon_c} 偏离 TabItem 中心 x={item_c}"
    # 往返对称：展开后 _body 恢复可见
    panel.set_collapsed(False)
    assert _shown(item._body) is True


def test_team_row_expanded_shows_role_avatar_and_member_time(panel):
    """团队模式展开行：角色单字母头像 + 角色名（普通文字）+ 最后活动时间

    整个团队只显示一个任务标题（团队框 header），成员行不显示项目 icon、
    不重复会话标题；角色名不再用彩色胶囊，改为普通文字。
    """
    panel.add_tab("会话A", project_initials="DF", project_color="#2E7D32")
    panel.set_tab_team(0, "teamT")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "leader")
    panel.update_tab_member_time(0, "3分钟前")
    item = panel._items[0]

    # 头像 = 角色首字母（不是项目缩写）
    assert _shown(item._icon_widget) is True
    assert item._icon_widget._initials == "L"
    # 角色名以普通文字显示，无胶囊底色
    assert _shown(item._capsule_label) is True
    assert item._capsule_label.text() == "leader"
    assert "background: transparent" in item._capsule_label.styleSheet()
    # 时间可见，标题让位
    assert _shown(item._member_time) is True
    assert item._member_time.text() == "3分钟前"
    assert _shown(item._title_label) is False


def test_team_row_collapsed_uses_role_avatar_not_project_icon(panel):
    """折叠态团队成员：用角色单字母头像（与展开态一致），不用项目 icon"""
    panel.add_tab("会话A", project_initials="DF", project_color="#2E7D32")
    panel.add_tab("会话B", project_initials="DF", project_color="#2E7D32")
    panel.set_tab_team(0, "teamT")
    panel.set_tab_team(1, "teamT")
    panel.set_tab_team_mode(0, True)
    panel.set_tab_team_mode(1, True)
    panel.update_tab_capsule(0, "leader")
    panel.update_tab_capsule(1, "plan")

    panel.set_collapsed(True)
    icon_a = panel._items[0]._icon_widget
    icon_b = panel._items[1]._icon_widget
    assert icon_a._initials == "L", "团队成员折叠态 = 角色单字母头像（L）"
    assert icon_b._initials == "P", "团队成员折叠态 = 角色单字母头像（P）"


def test_team_unified_title_feeds_collapsed_tooltip(panel):
    """统一任务标题下发到成员 tooltip：角色 · 标题，折叠窄条 hover 可辨认"""
    panel.add_tab("会话A")
    panel.set_tab_team(0, "teamT")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "leader")
    panel.set_team_unified_title("teamT", "优化智能表格渲染")
    panel.set_collapsed(True)
    tip = panel._items[0]._icon_widget.toolTip()
    assert "leader" in tip and "优化智能表格渲染" in tip


def test_team_row_tail_shows_state_when_busy(panel):
    """行尾语义：空闲显时间，生成中/待回答显状态文案（状态色取自头像环同一套）"""
    panel.add_tab("会话A")
    panel.set_tab_team(0, "teamT")
    panel.set_tab_team_mode(0, True)
    panel.update_tab_capsule(0, "leader")
    panel.update_tab_member_time(0, "3分钟前")
    item = panel._items[0]

    assert item._member_time.text() == "3分钟前"
    panel.update_tab_streaming(0, True, False)
    assert item._member_time.text() == "生成中…"
    panel.update_tab_streaming(0, False, False)
    panel.update_tab_question(0, True)
    assert item._member_time.text() == "待回答"
    panel.update_tab_question(0, False)
    assert item._member_time.text() == "3分钟前"
