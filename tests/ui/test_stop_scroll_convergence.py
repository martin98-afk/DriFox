# -*- coding: utf-8 -*-
"""回归测试：手动终止时最后消息卡片正确置底、终止态释放尾部收缩保位留白。

用户报障：手动终止后最后消息卡片没有正确置底，下方留有头像的大片空白。
根因链：
1. 流式中用户滚动到最新卡片底部附近（离底几十~几百 px，超出 24px 贴底容差），
   or附近态下点击停止 → `_on_stop_clicked` 只收尾卡片，不像 `_on_stream_finished`
   那样显式 `_scroll_to_bottom`；随后工具/思考折叠与终渲染异步落高，视口停在
   收缩中途位置，看不到终止后推上来的回复尾部。
2. 停止/流式阶段触发的收缩保位（`_hold_viewport_on_shrink`）写入
   `container.minimumHeight()`；旧累加公式在多拍回调中把种子最小高度越加越大，
   而手动停止路径从不释放它，导致列表尾部在被收缩的卡片下方压着深深的空白垫层。
"""
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
import pytest

from tests.perf.conftest import compact_output_plugin  # noqa: F401
from tests.ui.test_unified_session_flow import flow  # noqa: F401
from tests.ui.test_message_stop_frames import _start_reply

pytestmark = pytest.mark.ui

# 手动停止后落底验收容差（覆盖卡片底边距、亚像素与收缩传播）
STOP_BOTTOM_SLACK_PX = 32


def _reading_bottom(chat) -> int:
    """可阅读区截止到输入区顶边。用实际控件位置测量，独立于消息布局的边距计算。"""
    viewport = chat.chat_scroll_area.viewport()
    return chat._bottom_input_container.y() - viewport.mapTo(chat, QPoint()).y()


def _scroll_gap_to_bottom(chat) -> int:
    area = chat.chat_scroll_area
    return chat._landed_bottom_value() - area.verticalScrollBar().value()


def test_stop_near_bottom_tail_converges_to_bottom_despite_collapse(flow, compact_output_plugin, monkeypatch):
    """用户在当前回复尾部附近（离底约 180px，非 24px 容差内）点停止：

    工具区折叠与终渲染分拍收缩后，视口应当收敛到底部、最后卡片尾部贴近视口底，
    不在卡片下方留下不可解释的大片空白区域或过大的滚动差。
    """
    qt = flow["qtbot"]
    chat, card = _start_reply(flow, monkeypatch)
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()
    vp = area.viewport()
    js = card.viewer._run_js_sync

    for index in range(14):
        card.append_text(f"执行进展段落 {index}，扫描目录并核对文件。\n\n" * 10)
        card.append_tool_result(
            tool_call_id=f"cmd-{index}", tool_name="bash",
            arguments={"command": f"ls src_{index}"}, result="ok\n" * 20, success=True,
        )
    card.update_tool_streaming("active", "bash", {"command": "pytest -v"})

    qt.waitUntil(lambda: bar.maximum() > 600 and card.is_layout_height_settled(), timeout=8000)
    chat._mark_user_scroll_input()
    bar.setValue(max(0, bar.maximum() - 260))  # 看着回复尾部但尚未贴到 24px 容差内
    chat._capture_scroll_reading_anchor(prefer_bottom=False)
    qt.wait(80)
    chat._user_intentionally_away_from_bottom = True
    assert not chat._should_follow_bottom(), "前置条件：此刻属于 away 准近底态"

    qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
    assert not chat._is_streaming
    # 等待延迟终渲染、工具折叠与 700ms 高度自检全部完成
    qt.waitUntil(
        lambda: not card.viewer._final_render_pending and card.viewer._band_pending is None,
        timeout=8000,
    )
    qt.wait(900)
    # 放大一次几何奖池，验证 sticky 收敛已覆盖后续落高而非停在半路
    qt.wait(1000)

    # 关键断言：手动停止后最后消息卡片底端应贴合底部（视口相对位置与剩余距底）
    card_h = card.height()
    card_bottom_in_vp = card.mapTo(vp, QPoint(0, card_h)).y()
    gap = _scroll_gap_to_bottom(chat)
    assert area.widget().minimumHeight() == 0, f"终止后不得残留尾部保位垫高：minH={area.widget().minimumHeight()}"
    bottom = _reading_bottom(chat)
    assert 0 < bottom - card_bottom_in_vp <= STOP_BOTTOM_SLACK_PX, (
        f"最后消息卡片未在底部对齐：card_bottom_y={card_bottom_in_vp}, reading_bottom={bottom}, "
        f"card_bottom_offset={bottom - card_bottom_in_vp}, scroll_gap={gap}"
    )
    assert abs(gap) <= STOP_BOTTOM_SLACK_PX, f"滚动条未贴底，剩余 gap={gap}"


def test_stopped_bottom_layout_has_no_dead_space_below_card(flow, compact_output_plugin, monkeypatch):
    """停止且发生工具区/尾部收缩折叠后，末卡底部必须紧贴视口底（而非停在半路或悬空上方）。"""
    qt = flow["qtbot"]
    chat, card = _start_reply(flow, monkeypatch)
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()

    for index in range(10):
        card.append_text(f"进行中说明 {index}。\n\n" * 16)
        card.append_tool_result(
            tool_call_id=f"t-{index}", tool_name="bash",
            arguments={"command": "ls"}, result="ok\n" * 20, success=True,
        )
    card.update_tool_streaming("live-t", "bash", {"command": "pytest"})
    qt.waitUntil(lambda: bar.maximum() > 600 and card.is_layout_height_settled(), timeout=8000)
    chat._mark_user_scroll_input()
    bar.setValue(max(0, bar.maximum() - 240))
    chat._user_intentionally_away_from_bottom = True
    qt.wait(60)

    # 预先写入一段残留的收缩保位 minimumHeight（模拟停止前正处于尾部保位态）
    container = area.widget()
    natural_h = int(container.sizeHint().height())
    container.setMinimumHeight(max(natural_h, bar.value() + area.viewport().height() + 380))
    qt.wait(30)

    qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
    qt.waitUntil(lambda: not card.viewer._final_render_pending and card.viewer._band_pending is None, timeout=8000)
    qt.wait(1100)

    assert container.minimumHeight() == 0, "手动停止收敛后仍残留容器尾部垫高，会在最后东西卡下方留一片空白区"
    card_bottom_in_vp = card.mapTo(area.viewport(), QPoint(0, card.height())).y()
    vp_h = _reading_bottom(chat)
    # 卡片底部距离输入区是普通底部留白（几像素到几十像素），绝不允许悬空几十/几百像素
    assert 0 <= vp_h - card_bottom_in_vp <= STOP_BOTTOM_SLACK_PX, (
        f"最后消息卡片底部悬空：card_bottom_y={card_bottom_in_vp}, vp_h={vp_h}"
    )


def test_stop_near_bottom_releases_existing_container_hold(flow, compact_output_plugin, monkeypatch):
    """停止前若已存在历史收缩留下的回收保位垫高（container.minimumHeight > 0），
    手动终止收底时必须释放这份垫高，保证最后卡片下不残留空白。"""
    qt = flow["qtbot"]
    chat, card = _start_reply(flow, monkeypatch)
    area = chat.chat_scroll_area
    container = area.widget()
    bar = area.verticalScrollBar()

    card.append_text("需要展示给用户的最终回复内容。\n\n" * 60)
    qt.waitUntil(lambda: bar.maximum() > 800 and card.is_layout_height_settled(), timeout=8000)
    qt.wait(300)
    chat._mark_user_scroll_input()
    bar.setValue(max(600, bar.maximum() - 200))
    chat._capture_scroll_reading_anchor(prefer_bottom=False)
    qt.wait(80)
    chat._user_intentionally_away_from_bottom = True
    assert not chat._should_follow_bottom(), f"前置条件：当前应为非跟底态 away={chat._user_intentionally_away_from_bottom}"

    # 让旧滚离态保留一份超过当前自然高的尾部收缩保位垫高，然后调整至停止前近底位置
    prev_follow = chat._should_follow_bottom
    monkeypatch.setattr(chat, "_should_follow_bottom", lambda: False)
    prev_anchor = chat.__dict__.get("_viewport_reading_anchor")
    if prev_anchor is not None:
        chat._forget_reading_offset()
    # 停止前没有任何 wheel_up=True 残留，并保证距底在一屏窗口内（近底）
    bar.setValue(max(0, bar.maximum() - 260))
    qt.wait(20)
    keep_val = bar.value()
    target_min = bar.value() + area.viewport().height() + 420
    natural = int(container.sizeHint().height())
    # 若目标自然高度本身已大于垫高目标，模拟一段尚未落地的收缩前注入了更高的最小高度（直接测试释放语义）
    injected_min = max(natural + 400, target_min)
    container.setMinimumHeight(injected_min)
    # 在 _programmatic_scroll 下 setMinimumHeight（不模拟用户滚动），把滚动条保持在近底的 keep_val
    bar.setValue(min(keep_val, bar.maximum()))
    monkeypatch.setattr(chat, "_should_follow_bottom", prev_follow)
    monkeypatch.setattr(chat, "_history_wheel_up", False, raising=False)
    chat._history_wheel_up = False
    qt.wait(30)
    assert container.minimumHeight() > 0, "前置条件：容器须已存在尾部保位垫高"

    # 手动终止：_settle_bottom_after_manual_stop 应当判定为近底态，释放垫高并贴住真实底部显示回复尾
    qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
    qt.waitUntil(lambda: not card.viewer._final_render_pending and card.viewer._band_pending is None, timeout=8000)
    qt.wait(1200)

    assert container.minimumHeight() == 0, "手动终止后容器尾部保位垫高未释放，会在卡片下方形成空白垫坑"
    card_bot_in_vp = card.mapTo(area.viewport(), QPoint(0, card.height())).y()
    bottom = _reading_bottom(chat)
    assert 0 < bottom - card_bot_in_vp <= STOP_BOTTOM_SLACK_PX, (
        f"释放垫高后最后卡片仍未贴底：card_bottom_y={card_bot_in_vp}, reading_bottom={bottom}, "
        f"scroll_gap={_scroll_gap_to_bottom(chat)}"
    )


def test_stop_near_bottom_settles_but_yields_to_immediate_user_wheel_up(flow, compact_output_plugin, monkeypatch):
    """停止触发的自动置底窗口内，用户立即向上滚轮阅读 → 程序让位不往回拽。"""
    qt = flow["qtbot"]
    chat, card = _start_reply(flow, monkeypatch)
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()

    for index in range(16):
        card.append_text(f"进展段落 {index}。\n\n" * 20)
        card.append_tool_result(
            tool_call_id=f"cmd-{index}", tool_name="bash",
            arguments={"command": "echo ok"}, result="out\n" * 20, success=True,
        )
    card.update_tool_streaming("active", "bash", {"command": "sleep 10"})
    qt.waitUntil(lambda: bar.maximum() > 800 and card.is_layout_height_settled(), timeout=8000)
    chat._mark_user_scroll_input()
    bar.setValue(bar.maximum())
    qt.wait(80)
    assert chat._should_follow_bottom()

    qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
    qt.wait(120)
    # 模拟用户立刻在聊天区向上滚轮（走真实滚动输入链）
    ev = QWheelEvent(
        QPointF(100, 200), QPointF(100, 200),
        QPoint(0, 120), QPoint(0, 120),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
    )
    chat._mark_chat_wheel_input(ev)
    chat._mark_user_scroll_input()
    bar.setValue(max(0, bar.value() - 240))
    qt.wait(60)
    pos_after_yank = bar.value()

    # 后续定时锚定拍不应把视口强行拉回底部
    qt.wait(1000)
    assert chat._history_wheel_up, "向上滚之后 _history_wheel_up 应保持为真"
    assert bar.value() <= pos_after_yank + 40, (
        f"用户上滚阅读位置后程序仍在往回抢视口：pos_after_yank={pos_after_yank}, now={bar.value()}, max={bar.maximum()}"
    )


@pytest.mark.parametrize("action", ["stop", "scroll_up", "read"])
def test_stop_during_last_height_report(flow, compact_output_plugin, monkeypatch, action):
    """松开滚动条到点击停止之间，最后一批文字可能让同一条回复突然增长几屏。"""
    qt = flow["qtbot"]
    chat, card = _start_reply(flow, monkeypatch)
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()
    card.append_text("已读取目录并核对文件。\n\n" * 70)
    qt.waitUntil(lambda: bar.maximum() > 900 and card.is_layout_height_settled(), timeout=8000)
    chat._mark_user_scroll_input()
    bar.setValue(bar.maximum() - 260)
    position = bar.value()
    card.append_text("最后一批检查结果。\n\n" * 80)
    qt.waitUntil(lambda: bar.maximum() - position > 2 * area.viewport().height())
    assert bar.value() == position
    if action == "read":
        qt.waitUntil(lambda: not chat._has_recent_user_scroll_input())
    elif action == "scroll_up":
        from tests.ui.test_scroll_stability import _wheel

        _wheel(chat, 170)
        qt.waitUntil(lambda: bar.value() < position)
        position = bar.value()
    qt.mouseClick(chat.input_area.send_btn, Qt.MouseButton.LeftButton)
    qt.waitUntil(lambda: not card.viewer._final_render_pending and card.viewer._band_pending is None)
    if action != "stop":
        qt.wait(160)
        assert bar.value() == position
    else:
        qt.waitUntil(lambda: abs(_scroll_gap_to_bottom(chat)) <= STOP_BOTTOM_SLACK_PX, timeout=1800)
