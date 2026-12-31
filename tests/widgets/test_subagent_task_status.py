"""子智能体状态卡的首次展开、历史回放和旋转图标。"""

from importlib import import_module
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt

from drifox_zero.sdk import RotatingIcon
from plugins.qt_frontend.widgets.render_helpers import _ensure_qrc_registered


@pytest.fixture
def card(qtbot):
    _ensure_qrc_registered()
    panel = import_module("plugins.system-subagent.ui").SubAgentRunPanel()
    qtbot.addWidget(panel)
    panel.resize(1080, 350)
    return panel


def test_running_row_expands_with_latest_state_and_connects_once(card, qtbot, monkeypatch):
    card.add_task("a", "检查", "核对项目文件")
    row = card._rows["a"]
    clock = SimpleNamespace(time=lambda: row._start_time + 153)
    monkeypatch.setattr(import_module("plugins.system-subagent.ui.agent_row"), "time", clock)
    stopped, entered = [], []
    card.stopRequested.connect(stopped.append)
    card.enterSessionRequested.connect(lambda task_id, name: entered.append((task_id, name)))

    # 现用面板统一收展，模型、上下文与工具次数直接展示在可点击的任务行。
    card._set_collapsed(True)
    card.set_task_model("a", "模型甲")
    card.set_task_context("a", "14K / 128K")
    card.add_tool_call("a")
    card._tick_elapsed()
    card.refresh_style()
    assert card.is_collapsed() and not row.isVisible()
    card._set_collapsed(False)
    assert row.isVisible()
    assert row.model_label.isVisible() and row.model_label.text() == "模型甲"
    assert row.metrics_label.isVisible() and row.metrics_label.text() == "14K / 128K · 工具 1"
    assert row.time_label.isVisible() and row.time_label.text() == "02:33"
    assert row._header_widget.accessibleDescription() == "模型甲  ·  14K / 128K  ·  1 次工具调用"

    card._set_collapsed(True)
    card.add_tool_call("a")
    card.set_task_context("a", "")
    card._set_collapsed(False)
    assert card._rows["a"] is row and row.isVisible()
    assert row.metrics_label.text() == "工具 2"
    assert row._header_widget.accessibleDescription() == "模型甲  ·  2 次工具调用"
    qtbot.mouseClick(row._header_widget, Qt.LeftButton)
    assert entered == [("a", "检查")] and not stopped
    assert row._stop_btn.isVisible()
    qtbot.mouseClick(row._stop_btn, Qt.LeftButton)
    assert entered == [("a", "检查")] and stopped == ["a"]
    card.finish_task("a", success=False)
    assert row._stop_btn.isHidden() and row.failed


def test_completed_row_first_open(card, qtbot):
    entered = []
    card.enterSessionRequested.connect(lambda task_id, name: entered.append((task_id, name)))
    card.show_completed_task("a", "检查", "读取", "模型甲", 1000, 153, "42K")
    row = card._rows["a"]
    assert card.is_collapsed() and not row.isVisible()
    assert row.metrics_label.text() == "42K · 工具 1000"
    card._set_collapsed(False)
    assert row.metrics_label.isVisible() and row.metrics_label.text() == "42K · 工具 1000"
    assert row._header_widget.accessibleDescription() == "模型甲  ·  42K  ·  1000 次工具调用"
    assert row.time_label.isVisible() and row.time_label.text() == "02:33"
    assert row._stop_btn.isHidden()
    assert row._header_widget.isVisible()
    qtbot.mouseClick(row._header_widget, Qt.LeftButton)
    assert entered == [("a", "检查")]


def test_shared_rotation_frames_equal_direct_draw(qtbot):
    _ensure_qrc_registered()
    cached, direct = (RotatingIcon(":/icons/执行中.svg") for _ in range(2))
    qtbot.addWidget(cached)
    qtbot.addWidget(direct)
    assert cached._cacheable
    direct._cacheable = False
    for tint in (None, "#88000000", None):
        cached.set_tint(tint)
        direct.set_tint(tint)
        for i in range(45):
            cached.set_angle(i * 32 % 360)
            direct.set_angle(i * 32 % 360)
            assert cached._last_pixmap.toImage() == direct._last_pixmap.toImage()
