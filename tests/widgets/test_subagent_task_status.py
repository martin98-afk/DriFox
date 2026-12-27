"""子智能体状态卡的首次展开、历史回放和旋转图标。"""

from plugins.qt_frontend.widgets.cards.floating.sub_agent_compact_widget import (
    SubAgentCompactFloatingWidget,
    _AgentTaskRow,
    _RotatingIcon,
)
from plugins.qt_frontend.widgets.render_helpers import _ensure_qrc_registered


def test_running_row_expands_with_latest_state_and_connects_once(qtbot):
    _ensure_qrc_registered()
    row = _AgentTaskRow("a", "检查", "核对项目文件")
    qtbot.addWidget(row)
    stopped, entered = [], []
    row.stop_requested.connect(stopped.append)
    row.enter_session_requested.connect(entered.append)
    row.set_model_name("模型甲")
    row.set_context_info("14K / 128K")
    row.increment_tool_count()
    row.update_elapsed()
    row.refresh_row_style()
    assert row._detail_panel is None
    row._toggle_expand()
    panel = row._detail_panel
    assert row._model_label_detail.text() == "模型甲"
    assert row._ctx_label_detail.text() == "14K / 128K"
    assert row._tool_label_detail.text() == "1 次调用"
    assert row._elapsed_label_detail.text() == row.time_label.text().removeprefix("⏱")
    row.collapse()
    row.increment_tool_count()
    row.set_context_info("")
    row._toggle_expand()
    assert row._detail_panel is panel
    assert row._tool_label_detail.text() == "2 次调用"
    assert row._ctx_label_detail.text() == ""
    row._enter_session_btn.click()
    row._stop_btn_detail.click()
    assert entered == stopped == ["a"]
    row.finish(False)
    assert row._stop_btn_detail.isHidden()


def test_completed_row_first_open(qtbot):
    _ensure_qrc_registered()
    card = SubAgentCompactFloatingWidget()
    qtbot.addWidget(card)
    card.show_completed_task("a", "检查", "读取", "模型甲", 1000, 153, "42K")
    row = card._task_rows["a"]
    assert row._detail_panel is None and row.tool_count_label.text() == "🔧1000"
    row._toggle_expand()
    assert row._tool_label_detail.text() == "1000 次调用"
    assert row._elapsed_label_detail.text() == "02:33"
    assert row._ctx_label_detail.text() == "42K"
    assert row._stop_btn_detail.isHidden()
    assert not row._enter_session_btn.isHidden()


def test_shared_rotation_frames_equal_direct_draw(qtbot):
    _ensure_qrc_registered()
    cached, direct = (_RotatingIcon(":/icons/执行中.svg") for _ in range(2))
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
