# -*- coding: utf-8 -*-
"""历史问题跳转：分批 prepend 加载 + 摘除前先隐藏（白窗护栏）。

## 用户可见现象

① 点「历史问题」第一条跳转，长会话肉眼可见卡死。
根因：`_load_history_to_index` 把 ``target.._visible_batch_start`` 之间**全部**
批次一次性 prepend 建卡 —— 长会话数百批 × 每批若干卡，每张含 markdown 转换
与 ``insertWidget(0)`` 布局搬移，全部塞进一帧，主线程长阻塞。注释写的是
「分批加载」，实际只有一次全量 + 一个 100ms 续拍（续拍因已到位立即返回）。

② 跳转/批量回收时软件窗口之外浮出一排白色弹窗。
根因：占位 widget 与 ``CodeWebViewer`` 都是**已 show 的可见对象**，
``setParent(None)`` 前没有 ``hide()`` → 脱离父窗口树即变成独立顶层窗口，
要等 ``deleteLater`` 真正执行才消失。项目里其它 detach 点
（``_clear_chat_area`` / ``ui_helpers.delete_widgets_from_layout``）都有该护栏，
唯独这两处漏了。
"""

import sys
from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.message_card import MessageCard


def _make_win(batch_count: int = 60, visible_start: int | None = None, step: int = 8):
    """`__new__` 最小桩（同 test_recycle_rendered_guard.py 法）。"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._incremental_visible_batch_count = step
    win._message_batch = [[{"role": "user", "content": f"q{i}"}] for i in range(batch_count)]
    win._visible_batch_start = visible_start if visible_start is not None else batch_count
    win._batch_cards = [None] * batch_count
    win._batch_placeholders = {}
    # 顶部 prepend 的锚点补偿需要读/写滚动条（同 _load_more_history_batches）
    win._programmatic_scroll_depth = 0
    win._scroll_max_cache = None
    win._sync_scroll_maximum = lambda: 0
    win.chat_container = MagicMock()
    win.chat_container.sizeHint.return_value.height.return_value = 0
    win.chat_scroll_area = _FakeScrollArea()
    return win


class _FakeScrollArea:
    """只提供 verticalScrollBar 的滚动区替身（锚点补偿读写面）。"""

    def __init__(self):
        self.bar = MagicMock()
        self.bar.value.return_value = 0
        self.bar.maximum.return_value = 0

    def verticalScrollBar(self):
        return self.bar


def _instrument(win, monkeypatch):
    """接管 QTimer.singleShot，记录续拍回调而不真跑事件循环。"""
    fired: list = []
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, cb: fired.append((ms, cb)))
    calls: list = []
    win._estimate_batch_height = lambda batch: 120

    def install(index, height, pos):
        calls.append(("slot", index, pos))
        return True

    win._install_batch_placeholder = install
    win._render_message_to_card = MagicMock()
    win._scroll_to_pending_target = lambda: calls.append(("scroll",))
    return calls, fired


def _tick(fired: list) -> None:
    """驱动一拍：优先跑 0ms 锚点回补，再跑续拍（均不进入事件循环）。"""
    fired.sort(key=lambda item: item[0])
    _ms, cb = fired.pop(0)
    cb()


def test_load_history_prepends_one_chunk_per_tick(monkeypatch):
    """每拍只 prepend 一个步长（8 批），不一次性吃掉整段历史。"""
    win = _make_win(batch_count=60, visible_start=60)
    calls, fired = _instrument(win, monkeypatch)

    win._load_history_to_index(0)

    assert calls == [("slot", i, 0) for i in range(59, 51, -1)]
    win._render_message_to_card.assert_not_called()
    assert win._visible_batch_start == 52
    assert [ms for ms, _cb in fired] == [0, 8]


def test_load_history_drains_to_target_then_scrolls(monkeypatch):
    """续拍逐段推进：60 → 52 → … → 0，到位后走滚动分支，不再建卡。"""
    win = _make_win(batch_count=60, visible_start=60)
    calls, fired = _instrument(win, monkeypatch)

    win._load_history_to_index(0)
    # 手动驱动续拍（不跑事件循环）
    for _ in range(40):
        if not fired:
            break
        _tick(fired)

    assert win._visible_batch_start == 0
    assert calls[-1] == ("scroll",)
    assert calls[:-1] == [("slot", i, 0) for i in range(59, -1, -1)]
    win._render_message_to_card.assert_not_called()


def test_load_history_prepend_compensates_scroll_anchor(monkeypatch):
    """顶部 prepend 后按新增高度回补滚动值（否则视口内容整段下跳）。

    探针实测：prepend 8 批而下补 value 时，视口内容整体下移 2464px。
    """
    win = _make_win(batch_count=60, visible_start=60)
    _calls, fired = _instrument(win, monkeypatch)
    bar = win.chat_scroll_area.bar
    bar.value.return_value = 3000

    # 模拟插入前后的容器高度差（8 批 × 300 + 槽间距）
    heights = iter([10_000, 12_464, 12_464, 12_464])
    win.chat_container.sizeHint.return_value.height.side_effect = lambda: next(heights, 12_464)

    win._load_history_to_index(0)
    _tick(fired)  # 0ms 锚点回补拍

    assert bar.setValue.called, "prepend 后必须回补滚动值"
    assert bar.setValue.call_args_list[-1][0][0] == 3000 + 2464, (
        f"回补量必须等于新增高度，实际={bar.setValue.call_args_list}"
    )


def test_load_history_tail_chunk_is_clamped(monkeypatch):
    """剩余不足一个步长时只取剩余部分，不越界到目标之前。"""
    win = _make_win(batch_count=60, visible_start=60)
    calls, _fired = _instrument(win, monkeypatch)

    win._load_history_to_index(57)

    assert calls == [("slot", i, 0) for i in range(59, 56, -1)]
    assert win._visible_batch_start == 57


def test_cancelled_jump_does_not_prepend_more_batches(monkeypatch):
    win = _make_win(batch_count=60, visible_start=60)
    calls, fired = _instrument(win, monkeypatch)
    win._jump_token = object()
    win._load_history_to_index(0)
    win._jump_token = object()
    while fired:
        _tick(fired)
    assert win._visible_batch_start == 52
    assert calls == [("slot", i, 0) for i in range(59, 51, -1)]


def test_load_history_already_loaded_scrolls_directly(monkeypatch):
    """目标已在加载窗口内时不建卡，直接滚动。"""
    win = _make_win(batch_count=60, visible_start=20)
    calls, fired = _instrument(win, monkeypatch)

    win._load_history_to_index(30)

    assert calls == [("scroll",)]
    assert fired == []


def test_remove_placeholder_hides_before_reparent(qapp):
    """占位摘除必须先 hide()：否则可见 widget 脱离父树变成独立白窗。"""
    win = _make_win()
    container = QWidget()
    layout = QVBoxLayout(container)
    ph = QWidget(container)
    ph.setFixedHeight(120)
    layout.addWidget(ph)
    win.chat_layout = layout

    win._remove_placeholder_widget(ph)

    assert ph.isHidden(), "setParent(None) 之前必须 hide()，避免顶层白窗"
    assert ph.parent() is None
    assert layout.indexOf(ph) < 0


@pytest.mark.parametrize("shared", [False, True])
def test_detach_viewer_is_hidden_before_pool_takes_ownership(qapp, monkeypatch, shared):
    from plugins.qt_frontend.widgets.servo_view import chat_servo_owner

    monkeypatch.setenv("DRIFOX_SHARED_SERVO", "1" if shared else "0")
    from plugins.qt_frontend.widgets import message_card
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    container = QWidget()
    layout = QVBoxLayout(container)
    viewer = QWidget(container)
    layout.addWidget(viewer)
    container.show()
    card = MagicMock(viewer=viewer, role="assistant", _streaming=False, _viewer_layout=layout)
    monkeypatch.setattr(message_card, "CodeWebViewer", QWidget)

    def accept_return(widget, light, *, chat_owner):
        if shared:
            assert chat_owner is not None and chat_owner is chat_servo_owner(container)
        else:
            assert chat_owner is None
        assert widget is viewer and widget.isHidden()
        assert widget.parentWidget() is container
        return True

    monkeypatch.setattr(WebViewPool.get_instance(), "release", accept_return)
    try:
        assert MessageCard.detach_viewer(card)
        assert card.viewer is None and layout.indexOf(viewer) == -1
    finally:
        container.close()
        container.deleteLater()


def _make_scroll_win():
    """跳转定位专用桩：布局为空、滚动条可观测。"""
    win = _make_win(batch_count=6, visible_start=0)
    win._is_virtual_recycling = False
    win._is_widget_alive = lambda w: True
    win._test_parent = QWidget()
    win.chat_layout = QVBoxLayout(win._test_parent)
    sb = MagicMock()
    area = MagicMock()
    area.verticalScrollBar.return_value = sb
    win.chat_scroll_area = area
    return win, sb


def test_restore_unloaded_batch_before_scroll():
    """目标批次只剩占位时先原位重建再定位（点最后一个历史问题的静默失败）。"""
    win, sb = _make_scroll_win()
    card = MessageCard(role="user", parent=win._test_parent)
    card._message_index = 5
    ph = QWidget(win._test_parent)
    win._batch_placeholders[5] = ph
    win.chat_layout.addWidget(ph)
    rendered = []

    def _render(batches, insert_at_top=False, batch_offset=0, anchor_layout_index=None):
        win.chat_layout.insertWidget(anchor_layout_index, card)
        win._batch_cards[batch_offset] = [card]
        rendered.append((batch_offset, anchor_layout_index))

    win._render_message_to_card = _render
    win._scroll_to_batch_index(5, node_index=3)

    assert rendered == [(5, 0)], "按占位所在布局位原位重建，不得追加到末尾"
    assert sb.setValue.called, "重建后必须定位到目标卡片"


def test_pending_target_restores_unloaded_batch():
    """分批加载完成后落地时，目标批次若已被回收也必须先重建。

    真机日志 `[NodePreview] Card not found after history load, index=0`：
    `_scroll_to_pending_target` 直接调 `_locate_and_scroll_to_batch`，
    而重建只在 `_scroll_to_batch_index` 里做过 —— 加载途中目标批次被虚拟滚动
    回收后，两条查找路径全落空，跳最前面的消息永远失败。
    """
    win, sb = _make_scroll_win()
    card = MessageCard(role="user", parent=win._test_parent)
    card._message_index = 0
    ph = QWidget(win._test_parent)
    win._batch_placeholders[0] = ph
    win.chat_layout.addWidget(ph)
    win._pending_scroll_to_index = 0
    win._pending_scroll_to_batch = 0
    rendered = []

    def _render(batches, insert_at_top=False, batch_offset=0, anchor_layout_index=None):
        win.chat_layout.insertWidget(anchor_layout_index, card)
        win._batch_cards[batch_offset] = [card]
        rendered.append((batch_offset, anchor_layout_index))

    win._render_message_to_card = _render
    win._scroll_to_pending_target()

    assert rendered == [(0, 0)], "落地前必须按占位原位重建目标批次"
    assert sb.setValue.called, "重建后必须定位到目标卡片"


def test_scroll_skips_restore_when_cards_alive():
    """卡片仍在时直接定位，不做多余重建。"""
    win, sb = _make_scroll_win()
    card = MessageCard(role="user", parent=win._test_parent)
    card._message_index = 2
    win.chat_layout.addWidget(card)
    win._batch_cards[2] = [card]
    win._render_message_to_card = MagicMock()

    win._scroll_to_batch_index(2)

    win._render_message_to_card.assert_not_called()
    assert sb.setValue.called


def test_history_search_locator_scrolls_to_matching_message_batch():
    win = _make_win(batch_count=3, visible_start=0)
    win._message_batch[1][0]["message_id"] = "msg-target"
    win._scroll_to_batch_index = MagicMock()

    assert win._jump_to_history_message("msg-target") is True
    win._scroll_to_batch_index.assert_called_once_with(1)
    assert win._jump_to_history_message("missing") is False


def test_history_search_locator_loads_older_batch_before_scrolling():
    win = _make_win(batch_count=5, visible_start=4)
    win._message_batch[1][0]["message_id"] = "msg-older"
    win._load_history_to_index = MagicMock()

    assert win._jump_to_history_message("msg-older") is True
    assert win._pending_scroll_to_index == 0
    assert win._pending_scroll_to_batch == 1
    win._load_history_to_index.assert_called_once_with(1)


def test_jump_repairs_first_batch_without_card_or_placeholder(qapp):
    win, _ = _make_scroll_win()
    target = win._message_batch[0][0]
    target["_turn_id"] = "first"
    after = MessageCard(role="assistant", parent=win._test_parent)
    after._message_index = 1
    win.chat_layout.addWidget(after)
    win._batch_cards[1] = [after]

    def render(batches, *, batch_offset, anchor_layout_index):
        assert batches == [[target]] and batch_offset == 0
        card = MessageCard(role="user", parent=win._test_parent)
        card._turn_id = target["_turn_id"]
        card._message_index = batch_offset
        win.chat_layout.insertWidget(anchor_layout_index, card)
        win._batch_cards[batch_offset] = [card]

    win._render_message_to_card = MagicMock(side_effect=render)
    win._start_question_card_jump = MagicMock()
    for _ in range(2):
        assert win._locate_and_scroll_to_batch(0)
    win._render_message_to_card.assert_called_once()
    assert win.chat_layout.indexOf(after) == 1
    win._start_question_card_jump.assert_called_with(win.chat_layout.itemAt(0).widget())


def test_restore_batch_ui_noop_without_placeholder():
    """无占位 / 已渲染 / 空数据都不重建（占位丢失时保持旧行为，不制造错序卡片）。"""
    win, _sb = _make_scroll_win()
    win._render_message_to_card = MagicMock()

    assert win._restore_batch_ui(0) is False, "无占位不重建"
    win._batch_cards[1] = [MessageCard(role="user")]
    assert win._restore_batch_ui(1) is False, "已渲染批次不重复重建"
    win._message_batch[2] = []
    win._batch_placeholders[2] = MagicMock()
    assert win._restore_batch_ui(2) is False, "空数据批次不重建"
    win._render_message_to_card.assert_not_called()


def test_initial_history_keeps_distant_batches_as_restorable_slots(monkeypatch):
    win = _make_win(batch_count=6, visible_start=0)
    win.session_manager = MagicMock()
    win._visible_batch_end = 6
    win._loading_session = True
    win._pending_lazy_cards = []
    win._lazy_batch_timer_active = False
    win._reset_bottom_follow = MagicMock()
    win._first_paint_batch_count = lambda: 2
    win.chat_layout = MagicMock()
    win._estimate_batch_height = lambda batch: 120
    win._install_batch_placeholder = MagicMock(side_effect=[True, False, True, True])
    win._render_message_to_card = MagicMock()
    win._update_node_preview = MagicMock()
    win._refresh_context_usage_indicator = MagicMock()
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: None)

    win._load_message_batch(initial=True)
    assert not win._loading_session
    assert [call.args[0] for call in win._install_batch_placeholder.call_args_list] == [0, 1, 2, 3]
    calls = win._render_message_to_card.call_args_list
    assert [(c.kwargs["batch_offset"], len(c.args[0])) for c in calls] == [(1, 1), (4, 2)]


def test_estimated_height_ignores_embedded_image_bytes(qapp):
    from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer

    win = _make_win()
    viewport = QWidget()
    viewport.resize(960, 700)
    win.chat_scroll_area.viewport = lambda: viewport

    def estimate(size, text, attachments=None):
        blocks = [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * size}},
        ]
        return win._estimate_batch_height([{"role": "user", "content": blocks, "_image_attachments": attachments}])

    short = estimate(40, "说明")
    assert 0 < short < 600
    assert estimate(4_000_000, "说明") == short
    assert short < estimate(40, "说明" * 3000) <= PlainTextViewer.MAX_HEIGHT + 150
    assert estimate(40, "说明", ["a.png", "b.png"]) == estimate(40, "说明", ["a.png"]) > short


def test_short_exchange_placeholder_fits_without_transient_scrollbar(qapp, monkeypatch):
    from plugins.qt_frontend.utils import design_tokens

    monkeypatch.setattr(design_tokens, "get_ui_font_size", lambda: 16)
    monkeypatch.setattr(design_tokens, "scale_font_size", lambda size: size)
    win = _make_win()
    viewport = QWidget()
    viewport.resize(670, 481)
    win.chat_scroll_area.viewport = lambda: viewport
    question = {"role": "user", "content": "第一问"}
    answer = {"role": "assistant", "content": "第一答"}
    estimate = win._estimate_batch_height
    # 两轮各两张卡，三段 6 px 间距与 10 px 容器边距。短文本的真实卡高约为 84 / 90。
    assert 84 <= estimate([question])
    assert 90 <= estimate([answer])
    assert 2 * (estimate([question]) + estimate([answer])) + 28 <= viewport.height()
    assert estimate([dict(question, _image_attachments=["a.png"])]) > estimate([question])
    for changed in ({"reasoning_content": "思考"}, {"content": "![图](a.png)"}, {"content": "示例\n第二行"}):
        assert estimate([dict(answer, **changed)]) > estimate([answer])


def test_short_reply_reserves_paragraph_spacing_without_a_full_blank_line(qapp, monkeypatch):
    from plugins.qt_frontend.utils import design_tokens

    monkeypatch.setattr(design_tokens, "get_ui_font_size", lambda: 16)
    monkeypatch.setattr(design_tokens, "scale_font_size", lambda size: size)
    win = _make_win()
    viewport = QWidget()
    viewport.resize(810, 600)
    win.chat_scroll_area.viewport = lambda: viewport
    reply = {"role": "assistant", "content": "第一段。\n\n第二段也是一行短回复。"}
    estimate = win._estimate_batch_height
    # 16 px 设置下，实测两段各一行的普通回复高 126 px。
    assert abs(estimate([reply]) - 126) <= 4
    for extra in (
        {"tool_calls": [{}]},
        {"reasoning_content": "更多内容"},
        {"content": "标题\n\n# 正文"},
        {"content": "标题\n\n" + "很长" * 24},
        {"content": "标题\n\n\n正文"},
        {"_image_attachments": ["a.png"]},
    ):
        assert estimate([dict(reply, **extra)]) > 160
    viewport.resize(360, 600)
    assert estimate([reply]) > 160


def test_estimate_skips_folded_tool_result(qapp):
    """工具结果折叠进 #tool-section：不参与正文行数估算，也不拆分全文。

    回归：按全文行数估算会把多轮工具批次（子代理会话的数百次调用/十几万字符
    结果）顶到 16k 占位上限，真实折叠卡只有几百 px → 首屏滚轮行程虚增十倍。
    """

    class LargeText(str):
        def split(self, *args, **kwargs):
            pytest.fail("折叠的工具结果不应参与正文估算（不拆分全文）")

    win = _make_win()
    viewport = QWidget()
    viewport.resize(960, 700)
    win.chat_scroll_area.viewport = lambda: viewport
    plain = win._estimate_batch_height([{"role": "assistant", "content": "摘要"}])
    batch = [{"role": "assistant", "content": "摘要"}, {"role": "tool", "content": LargeText("日志\n" * 100_000)}]
    height = win._estimate_batch_height(batch)
    assert plain < height < plain + 200  # 只多一行折叠标题条


def test_estimate_does_not_count_tool_result_body(qapp):
    """同一批的助手回复与工具结果一张卡，但工具结果在历史卡里折叠不可见。"""
    win = _make_win()
    viewport = QWidget()
    viewport.resize(960, 700)
    win.chat_scroll_area.viewport = lambda: viewport
    plain = win._estimate_batch_height([{"role": "assistant", "content": "说明"}])
    reply = [{"role": "assistant", "content": "说明"}, {"role": "tool", "content": "结果\n" * 2000}]
    folded = win._estimate_batch_height(reply)
    assert plain < folded < plain + 200
    # 工具结果全文变大不抬高占位
    huge = [{"role": "assistant", "content": "说明"}, {"role": "tool", "content": "结果\n" * 50000}]
    assert win._estimate_batch_height(huge) == folded


def test_huge_tool_batch_estimate_stays_collapsed_size(qapp):
    """子代理会话式巨型批次（数十次调用、十几万字符）占位不超过千 px 量级。"""
    from plugins.qt_frontend.main_widget import _MAX_ESTIMATED_CARD_H

    win = _make_win()
    viewport = QWidget()
    viewport.resize(960, 700)
    win.chat_scroll_area.viewport = lambda: viewport
    batch = []
    for i in range(56):
        batch.append({"role": "assistant", "content": "", "tool_calls": [{"id": str(i)}]})
        batch.append({"role": "tool", "content": "结果\n" * 3000})
    height = win._estimate_batch_height(batch)
    assert height < 1000
    assert height < _MAX_ESTIMATED_CARD_H // 4


def test_estimate_preserves_empty_and_wrapped_lines(qapp, monkeypatch):
    from plugins.qt_frontend.utils import design_tokens

    monkeypatch.setattr(design_tokens, "get_ui_font_size", lambda: 10)
    monkeypatch.setattr(design_tokens, "scale_font_size", lambda size: size)
    win = _make_win()
    viewport = QWidget()
    viewport.resize(360, 700)  # 扣除边距后每行 32 字
    win.chat_scroll_area.viewport = lambda: viewport
    for text, lines in [("", 1), ("\n\n", 3), ("字" * 32, 1), ("字" * 33, 2), ("字" * 64 + "\n\n", 4)]:
        assert win._estimate_batch_height([{"role": "assistant", "content": text}]) == int((150 + lines * 16) * 1.15)


def test_grouped_tool_results_not_counted_as_tall_body(qapp):
    """旧行为（工具结果与正文共用正文上限顶到 16k）已废弃：历史卡折叠工具区。"""
    from plugins.qt_frontend.main_widget import _MAX_ESTIMATED_CARD_H

    win = _make_win()
    viewport = QWidget()
    win.chat_scroll_area.viewport = lambda: viewport
    long_reply = [{"role": "assistant", "content": "长回复\n" * 2000}]
    assert win._estimate_batch_height(long_reply) == _MAX_ESTIMATED_CARD_H + 150


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
