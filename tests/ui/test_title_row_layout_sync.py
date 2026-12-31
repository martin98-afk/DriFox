# -*- coding: utf-8 -*-
"""工作台动画期标题行右端必须在 resize 当次就位，不滞后一帧。

回归背景（2026-12-05）：Windows 上工作台展开/收起动画每帧改对话区宽度 →
SessionBar.resizeEvent → _sync_top_pad 重算 title_row 右边距。右端控件右缘
数学上恒等于「按钮组左缘−1」，与对话区宽度无关；但改完边距若只
updateGeometry（标脏）不立即 layout.activate，控件会慢一帧重排：收起动画时
对话区变宽、控件沿用旧 pad 越过按钮组左缘（用户描述「跑到头」），展开时滞后
偏左（肉眼看到控件从右向左滑）。此测试锁定「resizeEvent 返回时控件已到位」。

短标题的箭头会紧跟文字。用超长标题占满剩余宽度，确保这次检查真正覆盖
按钮组避让和行内标签的同步布局。
"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, QSize

from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow


@pytest.mark.ui
def test_title_row_right_edge_repositions_within_resize_event(ui_session, qtbot, monkeypatch):
    tm = TabManagerWindow.get_instance()
    header = ui_session._session_bar
    edit = ui_session.title_edit
    btn = edit._menu_btn

    def btn_right():
        return btn.mapToGlobal(QPoint(btn.width(), 0)).x()

    was_visible = tm.is_workbench_visible()
    old_title = edit.text()
    original_size = tm.size()
    original_widths = tm._splitter.sizes()
    try:
        # 最大化测试还原后可能只剩 800px，工作台已到最小宽度，无法再收起 150px。
        tm.resize(max(1480, tm.width()), tm.height())
        tm.set_workbench_visible(True, animate=False)
        tm._set_wb_width_now(520)
        qtbot.wait(100)
        sizes = tm._splitter.sizes()
        assert sizes[2] >= tm._workbench_frame.minimumWidth() + 150

        # macOS 的真实标题栏只覆盖左侧栏，直接切换 _is_mac 会把整行都当作右边距。
        # 模拟收起尾段，固定 Windows 按钮组左缘，让标题行起始时已进入避让范围。
        left = header.mapTo(tm, QPoint(header.width() - 24, 0)).x()
        controls = SimpleNamespace(isVisible=lambda: True, sizeHint=lambda: QSize(180, 38))
        bar = SimpleNamespace(window_controls=controls, width=lambda: left + 180, mapToGlobal=tm.mapToGlobal)
        with monkeypatch.context() as patch:
            patch.setattr(tm.titleBar, "_is_mac", False)
            patch.setattr(header, "_owner_title_bar", lambda: bar)
            edit.setText("工作台布局同步" * 50)
            header._sync_top_pad()
            qtbot.wait(50)
            before = btn_right()
            pad = header.title_row.layout().contentsMargins().right()
            assert pad > 0 and edit.width() > btn.width() and btn.isVisible()

            # 本次 resize 返回时就要对齐，不能等事件循环的下一轮布局。
            tm._splitter.setSizes([sizes[0], sizes[1] + 150, max(0, sizes[2] - 150)])
            header._sync_top_pad()
            after_no_pump = btn_right()
            assert header.title_row.layout().contentsMargins().right() > pad, "未触发窗口按钮避让变化"
            assert after_no_pump == before, f"标题行右端未在本次 resize 就位，{before} -> {after_no_pump}"
            qtbot.wait(50)
            assert btn_right() == after_no_pump, "控件在下一轮布局后位置又漂移"
    finally:
        edit.setText(old_title)
        tm.set_workbench_visible(was_visible, animate=False)
        tm.resize(original_size)
        tm._splitter.setSizes(original_widths)
        header._sync_top_pad()
