# -*- coding: utf-8 -*-
"""工作台动画期标题行右端必须在 resize 当次就位，不滞后一帧。

回归背景（2026-12-05）：Windows 上工作台展开/收起动画每帧改对话区宽度 →
SessionBar.resizeEvent → _sync_top_pad 重算 title_row 右边距。右端控件右缘
数学上恒等于「按钮组左缘−1」，与对话区宽度无关；但改完边距若只
updateGeometry（标脏）不立即 layout.activate，控件会慢一帧重排：收起动画时
对话区变宽、控件沿用旧 pad 越过按钮组左缘（用户描述「跑到头」），展开时滞后
偏左（肉眼看到控件从右向左滑）。此测试锁定「resizeEvent 返回时控件已到位」。

2026-12-12：右上三点「更多」按钮退场，会话菜单内聚到标题下拉；右端基准
控件改为标题行的下拉箭头（title_edit._menu_btn）。
"""

import pytest
from PyQt5.QtCore import QPoint

from app.widgets.tab_manager_window import TabManagerWindow


@pytest.mark.ui
def test_title_row_right_edge_repositions_within_resize_event(ui_session, qtbot, monkeypatch):
    mw = ui_session
    tm = TabManagerWindow.get_instance()
    bar = tm.titleBar
    S = mw._session_bar
    # 标题行右端：行尾弹性占位吃掉剩余宽度，箭头贴在最右
    btn = mw.title_edit._menu_btn

    # 强制 Windows 分支（mac 用离散 pad，不走此路径）
    monkeypatch.setattr(bar, "_is_mac", False)
    bar.window_controls.show()
    qtbot.waitUntil(lambda: bar.window_controls.isVisible(), timeout=3000)

    def btn_right():
        return btn.mapToGlobal(QPoint(btn.width(), 0)).x()

    # 工作台展开态稳定（对话区窄）
    tm.set_workbench_visible(True, animate=False)
    qtbot.wait(100)
    before = btn_right()

    # 模拟收起动画一帧：对话区突然变宽，并模拟 resizeEvent 里的 _sync_top_pad。
    # 关键：调用返回后不泵事件，控件必须已经在新位置（不能等下一轮布局）。
    cur = tm._splitter.sizes()
    tm._splitter.setSizes([cur[0], cur[1] + 150, max(0, cur[2] - 150)])
    S._sync_top_pad()
    after_no_pump = btn_right()

    assert after_no_pump == before, (
        f"标题行右端未在当前 resize 当次就位（会肉眼看到滑动/跑到头）: {before} -> {after_no_pump}"
    )

    # 再泵事件确认稳态位置与当次一致（防止「当次对、稳态又跳」）
    qtbot.wait(50)
    assert btn_right() == after_no_pump, "控件在下一轮布局后位置又漂移"
