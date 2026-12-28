"""消息卡片在首次差异、重试及切换可见状态时的行为。"""

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, Qt
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.widgets.message_card import MessageCard, _stream_boundary_tail


@pytest.fixture
def card(qtbot):
    widget = MessageCard("assistant")
    qtbot.addWidget(widget)
    yield widget
    # qtbot 已请求 deleteLater，保留 Python 包装对象到该卡的原生控件完成销毁。
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_error_uses_independent_card_and_retry_uses_status_bar(card):
    card.set_error_state(False)
    assert card._error_card is None
    card.set_error_state(True, "[连接失败] 无法连接到 API 服务器。详情: Connection error: refused")
    error_card = card._error_card
    assert not error_card.isHidden()
    assert error_card._title.text() == "连接失败"
    assert error_card._summary.text() == "无法连接到 API 服务器。"
    assert error_card._detail.text() == "Connection error: refused"
    card.start_retry_anim("超时", 1, 3, 2)
    assert card._retry_status_widget is not None
    assert card._retry_attempt_label.text() == "第 1/3 次重试"
    card.stop_streaming_anim()
    assert error_card.isHidden()


def test_retry_countdown_becomes_elapsed_time_and_restarts_each_attempt(card, qtbot):
    card.show()
    card.start_retry_anim("ConnectionError", 1, 2, 1)
    assert card._retry_wait_label.text() == "等待 1s"
    qtbot.waitUntil(lambda: card._retry_wait_label.text() == "重试中 · 已用 1s", timeout=3500)
    card.update_retry_status("Timeout", 2, 2, 2)
    assert card._retry_attempt_label.text() == "第 2/2 次重试"
    assert card._retry_wait_label.text() == "等待 2s"
    qtbot.waitUntil(lambda: card._retry_wait_label.text() == "等待 1s", timeout=1800)
    card.stop_retry_anim()
    assert card._retry_status_widget.isHidden()
    assert not card._anim_timer.isActive()


def test_stream_animation_tracks_visibility(card):
    card.start_streaming_anim()
    assert not card._anim_timer.isActive()
    card.show()
    assert not card._anim_timer.isActive()
    card.start_retry_anim("超时", 1, 3, 2)
    assert card._anim_timer.isActive()
    card.hide()
    assert not card._anim_timer.isActive()
    card.show()
    assert card._anim_timer.isActive()
    card.hide()
    card.stop_streaming_anim()
    card.show()
    assert not card._anim_timer.isActive()


def test_boundary_tail_spans_committed_text_and_fragments():
    for parts in ([], [""] * 3, ["短"] * 180, ["字" * 300], ["\n", "", "\n"]):
        text = "前文" * 90
        assert _stream_boundary_tail({"text": text, "_pend": parts}) == (text + "".join(parts))[-128:]


def test_options_and_resize_placeholder_follow_body_after_retry(qtbot, card):
    card.set_error_state(True, "连接失败")
    assert "resize_placeholder" not in vars(card)
    assert "options_widget" not in vars(card)

    option = {"label": "继续"}
    card.add_interactive_options([option])
    card.show()
    main = card.layout()
    assert main.indexOf(card._assistant_bubble) < main.indexOf(card.resize_placeholder)
    assert main.indexOf(card.resize_placeholder) < main.indexOf(card.options_widget)
    assert main.indexOf(card.options_widget) < main.indexOf(card._error_card)
    assert main.indexOf(card._error_card) < main.indexOf(card._footer_bar)
    label = next(label for label in card.options_widget.findChildren(QLabel) if label.text() == "• 继续")
    with qtbot.waitSignal(card.optionSelected) as clicked:
        qtbot.mouseClick(label, Qt.LeftButton)
    assert clicked.args == [option]


def test_footer_values_arrive_out_of_order_and_reuse_labels(qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    values = {}
    registry.register_footer_stat("demo", "first", lambda ctx: values.get("first"), priority=2)
    registry.register_footer_stat("demo", "second", lambda ctx: values.get("second"), priority=1)
    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    card._refresh_footer_stats()
    assert not card._footer_bar.findChildren(QLabel)

    def visible_texts():
        layout = card._footer_meta
        labels = [layout.itemAt(i).widget() for i in range(layout.count())]
        return [label.text() for label in labels if not label.isHidden()]

    values["second"] = {"text": "B"}
    card._refresh_footer_stats()
    assert visible_texts() == ["B"]
    card.start_elapsed_tracking()
    # 等待首字期间耗时显示在气泡内等待行，footer 计时隐藏
    assert visible_texts() == ["B"]
    card._dismiss_waiting_indicator()
    assert visible_texts() == ["0s", "·", "B"]
    card.set_model_name("demo")
    values["first"] = {"text": "A"}
    card.set_meta_info(elapsed=3)
    assert visible_texts() == ["demo", "·", "3s", "·", "A", "·", "B"]
    labels = card._footer_bar.findChildren(QLabel)
    values["first"] = {"text": ""}
    card._refresh_footer_stats()
    assert visible_texts() == ["demo", "·", "3s", "·", "B"]
    values["first"] = {"text": "C"}
    card._refresh_footer_stats()
    assert visible_texts() == ["demo", "·", "3s", "·", "C", "·", "B"]
    assert card._footer_bar.findChildren(QLabel) == labels


def test_history_card_only_builds_clocks_when_resuming(card):
    names = {"_anim_timer", "_elapsed_timer", "_retry_clock", "_height_anim", "_streaming_live_timer"}
    names.update({"_stream_height_timer", "_stream_height_tick"})
    card.set_meta_info(elapsed=3.0)
    card.show()
    card.hide()
    card.finish_streaming(history=True)
    assert names.isdisjoint(vars(card))
    card.resume_elapsed_tracking()
    elapsed = card._elapsed_timer
    assert elapsed.isActive() and elapsed.interval() == 1000
    card.set_meta_info(elapsed=4.0)
    assert not elapsed.isActive()
    card.show()
    card.start_retry_anim("超时", 1, 3, 2)
    retry = card._anim_timer
    assert retry.isActive() and retry.interval() == 200
    card.resume_elapsed_tracking()
    assert elapsed is card._elapsed_timer and elapsed.isActive()
    card.cleanup()
    assert not elapsed.isActive() and not retry.isActive()


def test_height_and_live_clocks_keep_intervals_and_stop_on_cleanup(card):
    from plugins.qt_frontend.widgets.card_render_core import STREAM_HEIGHT_DEBOUNCE_MS, STREAM_HEIGHT_TICK_MS

    assert card._stream_height_timer.isSingleShot()
    assert card._stream_height_timer.interval() == STREAM_HEIGHT_DEBOUNCE_MS
    assert card._stream_height_tick.interval() == STREAM_HEIGHT_TICK_MS
    assert card._streaming_live_timer.isSingleShot()
    timers = (card._stream_height_timer, card._stream_height_tick, card._streaming_live_timer)
    for timer in timers:
        assert timer.parent() is card
        timer.start()
    card.cleanup()
    assert all(not timer.isActive() for timer in timers)
