"""流式消息在延迟工具结果、内容替换和窗口回收时的边界。"""

import weakref
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_card import MessageCard


@pytest.fixture
def card(qtbot):
    reply = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(reply)
    return reply


def test_v2_last_result_closes_dock_without_restarting_stream(card, qapp):
    calls = []
    viewer = SimpleNamespace(
        _render_v2=True,
        _streaming=True,
        _schedule_render=lambda **kwargs: None,
        _sync_streaming_dock=lambda active, collapse_after=False: calls.append((active, collapse_after)),
    )
    viewer.finish_streaming = lambda **kwargs: setattr(viewer, "_streaming", False)
    card._lazy_rendered = card._streaming = True
    card.viewer = viewer
    for key in ("first", "last"):
        card.update_tool_streaming(key, "read")
    card.finish_streaming()
    card.append_tool_result("read", result="A", tool_call_id="last")
    qapp.processEvents()
    assert not calls
    card.append_tool_result("read", result="B", tool_call_id="first")
    qapp.processEvents()
    assert calls == [(False, True)]
    assert not viewer._streaming
    assert [b["tool_call_id"] for b in card._content_data] == ["first", "last"]


def test_native_last_result_releases_waiting_state_before_render(card, qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    viewer = card.viewer = MarkdownBlockViewer(card)
    viewer._tool_compact_mode = True
    card._lazy_rendered = True
    card.start_streaming_anim()
    card.update_tool_streaming("id", "read")
    card.finish_streaming()
    assert viewer._waiting_for_tools and viewer._dock_active
    card.append_tool_result("read", result="完成", tool_call_id="id")
    qapp.processEvents()
    assert not viewer._waiting_for_tools and not viewer._dock_active and not viewer._streaming
    assert viewer._parse_cache == (None, None)


def test_late_result_does_not_close_next_stream(card, qapp):
    dock = Mock()
    card.viewer = SimpleNamespace(_render_v2=True, _streaming=False, _schedule_render=Mock(), _sync_streaming_dock=dock)
    card._lazy_rendered = True
    card.stop_streaming_anim()
    card.append_tool_result("read", result="旧", tool_call_id="old")
    card.start_streaming_anim()
    dock.reset_mock()
    qapp.processEvents()
    dock.assert_not_called()
    assert card.viewer._streaming


def test_replaced_content_forgets_retired_thinking_block(card):
    card.append_reasoning("旧")
    old = card._active_thinking_block
    card.set_content([{"type": "reasoning", "content": "重建"}])
    card.append_reasoning("续写")
    assert card._content_data == [{"type": "reasoning", "content": "重建续写"}]
    assert old["content"] == "旧"


def test_first_chunk_after_retry_without_initial_stream(card):
    card.start_retry_anim("Timeout", 1, 2, 1)
    card.stop_retry_anim()
    card.update_content("首字")
    assert card.get_plain_text() == "首字"
    assert card._stream_text_snapshot() == "首字"


def test_new_stream_after_finish_has_no_old_generation_seconds(card, monkeypatch):
    from plugins.qt_frontend.widgets import message_card

    now = [1000.0]
    monkeypatch.setattr(message_card.time, "time", lambda: now[0])
    card.update_content("上")
    now[0] += 1
    card.update_content("轮")
    card.finish_streaming()
    now[0] += 0.1
    card.update_content("新")
    ctx = card._footer_stat_context(streaming=True)
    assert ctx["live_gen_s"] == 0 and ctx["live_text"] == "新"


def test_settled_refresh_coalesces_and_stops_after_cleanup(qtbot, monkeypatch):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    provider = Mock(return_value={"text": "统计"})
    registry.register_footer_stat("example", "async", provider)
    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    for i in range(10):
        card.set_meta_info(elapsed=i)

    def timers():
        return [t for t in card.findChildren(QTimer) if t.isActive()]

    for delay in (1000, 2000):
        (timer,) = timers()
        assert timer.isSingleShot() and timer.interval() == delay
        provider.reset_mock()
        timer.stop()
        timer.timeout.emit()
        provider.assert_called_once()
        assert provider.call_args.args[0]["elapsed"] == 9
    assert not timers()
    card.set_meta_info(elapsed=10)
    (old,) = timers()
    card.start_streaming_anim()
    assert not old.isActive()
    card.stop_streaming_anim()
    card.set_meta_info(elapsed=11)
    assert timers()
    card.cleanup()
    assert not timers()
    provider.reset_mock()
    card.reload_footer_stats(registry.get_footer_stats())
    provider.assert_not_called()


def test_cleanup_stops_waiting_and_releases_source(card, monkeypatch, qapp):
    class Source(dict):
        pass

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    source = Source(content="x" * 100_000)
    ref = weakref.ref(source)
    card._source_message = source
    del source
    card.show()
    card.start_elapsed_tracking()
    qapp.processEvents()
    indicator = card._waiting_indicator
    assert card._waiting_active and indicator._timer.isActive()
    card._release_no_container_animation()
    refresh = card._footer_stat_context()["refresh_stats"]
    card.cleanup()
    card.cleanup()
    monkeypatch.setattr(card, "_update_elapsed_display", Mock())
    refresh()
    card._update_elapsed_display.assert_not_called()
    assert not card._waiting_active and not indicator._timer.isActive()
    assert not card._no_anim_release_timer.isActive()
    assert ref() is None


def test_cleanup_returns_borrowed_surface_once(card):
    lender = QWidget(card)
    lender.return_surface = Mock()
    viewer = card.viewer = QWidget(card)
    card._streaming = True
    card._stream_loans = [weakref.ref(lender)]
    card.cleanup()
    card.cleanup()
    lender.return_surface.assert_called_once_with(viewer)


@pytest.mark.parametrize("destroyed", [True, False])
def test_pending_lazy_render_cannot_revive_cleaned_card(qapp, monkeypatch, destroyed):
    reply = MessageCard("assistant", animate_entry=False)
    callbacks = []
    with monkeypatch.context() as patch:
        patch.setattr(QTimer, "singleShot", lambda delay, callback: callbacks.append(callback))
        reply.ensure_rendered(100)
    assert callbacks
    visible = Mock(return_value=False)
    reply._is_effectively_visible = visible
    if destroyed:
        sip.delete(reply)
    else:
        reply.cleanup()
        reply.deleteLater()
    for callback in callbacks:
        callback()
    visible.assert_not_called()


def test_deferred_reasoning_and_shifted_progress_do_not_rescan_history(card):
    class Prefix(dict):
        reads = 0

        def get(self, *args):
            self.reads += 1
            return super().get(*args)

        def pop(self, *args):
            self.reads += 1
            return super().pop(*args)

    first = Prefix(type="text", text="首次")
    card._content_data = [first]
    card._lazy_rendered = True
    card.viewer = SimpleNamespace(_render_v2=True, _schedule_render=Mock())
    for i in range(8):
        card.append_reasoning(str(i), defer_render=True, force_new_block=True)
    assert first.reads == 0
    card.update_tool_streaming("one", "read")
    card.update_tool_streaming("two", "read")
    assert first.reads == 0
    card.remove_tool_streaming("one")
    for i in range(16):
        card._upsert_tool_streaming_block("two", "read", "读取中", char_count=i)
        if i == 0:
            first.reads = 0
    assert first.reads == 0
    assert card._content_data[-1]["char_count"] == 15


def test_cleanup_disconnects_card_callbacks(card):
    receiver = Mock()
    card.openFileRequested.connect(receiver)
    card.branchRequested.connect(receiver)
    card.groupToggleRequested.connect(receiver)
    card.cleanup()
    card.openFileRequested.emit("file", "tool")
    card.branchRequested.emit(0, 0)
    card.groupToggleRequested.emit()
    receiver.assert_not_called()


def test_cleanup_ignores_queued_welcome_refresh(qtbot):
    welcome = MessageCard("welcome", animate_entry=False)
    qtbot.addWidget(welcome)
    welcome._welcome_mode = "plugin"
    welcome._welcome_ctx_provider = Mock()
    welcome._refresh_welcome_plugin_incremental = Mock(return_value=False)
    welcome.set_welcome_mode = Mock()
    refresh = welcome._welcome_refresh_cb
    assert refresh is not None
    welcome.cleanup()
    refresh({"mode_key": "plugin"})
    welcome._refresh_welcome_plugin_incremental.assert_not_called()
    welcome.set_welcome_mode.assert_not_called()
    assert welcome._welcome_ctx_provider is None


def test_late_result_with_custom_block_viewer_without_dock(card):
    card.viewer = SimpleNamespace(_streaming=False, set_tool_progress_blocks=Mock(), _schedule_render=Mock())
    card._lazy_rendered = True
    card.stop_streaming_anim()
    card.append_tool_result("read", result="A", tool_call_id="first")
    card.viewer._schedule_render.assert_called_once_with(immediate=True)


def test_footer_invalid_plugin_result_does_not_block_other_stats(qtbot, monkeypatch):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    bad = Mock(return_value="无效结果")
    registry.register_footer_stat("example", "bad", bad)
    registry.register_footer_stat("example", "good", lambda ctx: {"text": "已完成"})
    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    bad.assert_called_once()
    assert card._footer_stat_labels["bad"] is None
    good = card._footer_stat_labels["good"]
    assert good is not None and good.text() == "已完成"
    card.set_meta_info(elapsed=1)
    timer = card._settled_stats_timer
    registry.unload_plugin("example")
    card.reload_footer_stats(registry.get_footer_stats())
    assert not timer.isActive()


def test_cleanup_stops_hover_and_does_not_restart_elapsed(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    registry.register_footer_stat(
        "example", "preview", lambda ctx: {"text": "悬停"}, metadata={"tooltip_factory": Mock()}
    )
    card = MessageCard("assistant", animate_entry=False)
    qtbot.addWidget(card)
    label = card._footer_stat_labels["preview"]
    assert label is not None
    label.enterEvent(QEvent(QEvent.Type.Enter))
    timer = label.findChild(QTimer)
    assert timer is not None and timer.isActive()
    card.cleanup()
    card.resume_elapsed_tracking()
    assert not timer.isActive()
    assert card._elapsed_start_time is None
    assert not any(t.isActive() for t in card.findChildren(QTimer))


def test_replacing_content_releases_old_anchor_and_preserves_pending_text(card):
    class Source(dict):
        pass

    block = Source(type="text", text="旧", _pend=["正文"])
    ref = weakref.ref(block)
    card._content_data.append(block)
    card.update_tool_streaming("read", "read")
    assert card._tool_anchor_refs["read"] is block
    del block
    card.set_content(card._content_data)
    assert card._content_data[0]["text"] == "旧正文"
    assert ref() is None
    card.append_tool_result("read", result="已读", tool_call_id="read")
    assert [b["type"] for b in card._content_data] == ["text", "tool_result"]


def test_finish_before_first_preview_keeps_one_progress_block(card):
    card._lazy_rendered = True
    card.viewer = SimpleNamespace(_render_v2=True, _schedule_render=Mock())
    card.finish_tool_streaming("first", "read", {"path": "file"})
    progress = card._content_data[0]
    card.update_tool_streaming("first", "read")
    assert len(card._content_data) == 1 and card._content_data[0] is progress
    assert card._has_active_tools()
    card.append_tool_result("read", result="ok", tool_call_id="first")
    assert not card._has_active_tools()
    assert len(card._content_data) == 1 and card._content_data[0]["type"] == "tool_result"


@pytest.mark.parametrize("event", ["reasoning", "tool", "preview"])
def test_stream_event_after_native_viewer_deletion_waits_for_remount(card, event, monkeypatch):
    from PyQt5.QtWidgets import QLabel
    from plugins.qt_frontend.contracts.message_layout import OutputMode
    from plugins.qt_frontend.widgets.plugin_message_view import PluginMessageViewer

    frames = []

    class View(QLabel):
        def render_message(self, snapshot):
            frames.append(snapshot)

    card._output_mode = OutputMode("test", "测试", "", view_factory=View)
    card.viewer = PluginMessageViewer(card, View)
    card._lazy_rendered = True
    if event == "tool":
        card.update_tool_streaming("ask", "question")
    elif event == "preview":
        card.append_reasoning("保留")
        card.append_reasoning("思考")
    sip.delete(card.viewer)
    if event == "tool":
        card.append_tool_result("question", result="保留结果", tool_call_id="ask")
        assert card._content_data[-1]["result"] == "保留结果"
    else:
        if event == "reasoning":
            card.append_reasoning("保留思考")
        else:
            card._flush_streaming_live()
        assert card._content_data[-1]["content"] == "保留思考"
    assert len(card._content_data) == 1
    assert card._pending_content is card._content_data
    assert card.viewer is None and not card._lazy_rendered
    card.show()
    assert isinstance(card.viewer, PluginMessageViewer)
    assert card._pending_content is None and card._lazy_rendered
    blocks = frames[-1]["blocks"]
    if event == "tool":
        assert any(b["type"] == "tool_result" and b["result"] == "保留结果" for b in blocks)
    else:
        assert any(b["type"] == "reasoning" and b["content"] == "保留思考" for b in blocks)


def test_stream_events_after_cleanup_do_not_repopulate_card(card):
    card.cleanup()
    card.append_reasoning("已离开")
    card.append_tool_result("read", result="已离开", tool_call_id="read")
    assert card._content_data is card._pending_content is None
    assert not card._finished_streaming_ids


def test_deferred_dock_close_rechecks_viewer_capability(card, monkeypatch):
    callbacks = []
    viewer = SimpleNamespace(_render_v2=True, _streaming=False, _schedule_render=Mock(), _sync_streaming_dock=Mock())
    card.viewer = viewer
    card._lazy_rendered = True
    card.stop_streaming_anim()
    with monkeypatch.context() as patch:
        patch.setattr(QTimer, "singleShot", lambda delay, callback: callbacks.append(callback))
        card.append_tool_result("read", result="旧", tool_call_id="old")
    (close,) = callbacks
    del viewer._sync_streaming_dock
    before = card._finish_height_anim_until
    close()
    assert card._finish_height_anim_until == before
