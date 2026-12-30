# -*- coding: utf-8 -*-
"""延迟发送收尾段的忙状态守卫（2026-11-13 子智能体注入半死态）

缺陷现场：子智能体完成注入撞上 worker 抢跑时，`send_message` 的 execute()
在 PreSendWorker **写进 session 之后**才拒绝（"Already streaming"）。旧代码
直接回滚 UI：摘卡 + `_current_assistant_card=None` + 按钮回发送态，而真实
worker 仍在跑 —— 正文被 `_on_content_received` 丢弃（无当前卡），工具块却
经 `_on_tool_call_started` 的 `_find_latest_assistant_card()` 兜底继续渲染，
用户看到「没有流式状态、卡片只动工具运行框、按钮不是停止」。

加固：写 session 之前复核 worker 真实状态，忙则摘卡后按繁忙策略重投。
"""

import plugins.foundation.utils.config as cfg_mod
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


class _FakeCard:
    def __init__(self):
        self.deleted = False

    def deleteLater(self):
        self.deleted = True


class _FakeBehavior:
    value = "queue"


class _FakeSettings:
    busy_enter_behavior = _FakeBehavior()

    @classmethod
    def get_instance(cls):
        return cls()


def _make_widget(monkeypatch):
    w = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    w._is_destroyed = False
    w._is_streaming = True
    w._deferred_send_pending = 1  # 本条 send 已登记 defer、尚未收尾
    w._reply_token = object()
    w._current_assistant_card = object()
    w._toggle_send_stop = lambda flag: setattr(w, "_stop_flag", flag)
    w.backend = type("B", (), {"engine_state": type("E", (), {"is_streaming": True})()})()
    w._get_session_model_config = lambda _sid: {}
    w._scheduled = []
    w._schedule_busy_send = lambda text, paths, behavior, preserve, hook_event=None: w._scheduled.append(
        (text, paths, behavior, preserve, hook_event)
    )
    monkeypatch.setattr(cfg_mod, "Settings", _FakeSettings)
    return w


def test_previous_terminal_event_cannot_finish_next_deferred_turn(monkeypatch):
    w = _make_widget(monkeypatch)
    w._current_session_id = "same"
    w.backend.session_snapshot = lambda sid: {"running": False, "request_id": "previous"}
    w.backend.session_runner = lambda sid: None
    finished = []
    w._on_stream_finished = finished.append
    for kind in ("run_finished", "error", "run_stopped"):
        w._finish_resumed_session_stream("same", kind, {"request_id": "previous"})
    assert not finished and w._is_streaming and w._deferred_send_pending == 1
    w._deferred_send_pending = 0
    w._finish_resumed_session_stream("same", "run_finished", {"request_id": "previous"})
    assert finished == [""]


def _call(w, assistant_card, user_card, ephemeral=False):
    OpenAIChatToolWindow._finish_deferred_send(
        w,
        user_text="子智能体任务完成: ✅ [build] ...",
        hook_event="SubAgentFinished",
        image_paths=None,
        input_attachments=None,
        raw_input_text=None,
        session=None,
        assistant_card=assistant_card,
        user_content=None,
        user_card=user_card,
        expect_session_id=None,
        ephemeral=ephemeral,
    )


def test_busy_worker_reroutes_instead_of_rolling_back(monkeypatch):
    """worker 真忙：摘占位卡 + 复位按钮 + 按繁忙策略重投（注入标记保留）"""
    w = _make_widget(monkeypatch)
    card, user_card = _FakeCard(), _FakeCard()
    w._current_assistant_card = card

    _call(w, card, user_card)

    assert card.deleted is True
    assert user_card.deleted is True
    assert w._current_assistant_card is None
    assert w._is_streaming is False
    assert w._stop_flag is False
    assert w._scheduled == [("子智能体任务完成: ✅ [build] ...", [], "queue", True, "SubAgentFinished")]


def test_busy_worker_ephemeral_drops_without_requeue(monkeypatch):
    """ephemeral（交接自动继续）：撞忙只回滚，不进排队队列"""
    w = _make_widget(monkeypatch)
    card, user_card = _FakeCard(), _FakeCard()
    w._current_assistant_card = card

    _call(w, card, user_card, ephemeral=True)

    assert card.deleted is True
    assert user_card.deleted is True
    assert w._is_streaming is False
    assert w._scheduled == []


def test_idle_engine_does_not_treat_ui_flag_as_busy(monkeypatch):
    """engine 不忙时不得因 _is_streaming=True（刚由 _on_send_clicked 置位）误判撞忙

    回归：_worker_actually_busy() 在 engine 缺失时回退 UI 标志，若守卫沿用它，
    每一次正常发送都会被重投成排队/插话。
    """
    w = _make_widget(monkeypatch)
    w.backend = type("B", (), {"engine_state": type("E", (), {"is_streaming": False})()})()
    card, user_card = _FakeCard(), _FakeCard()
    w._current_assistant_card = card

    # engine 不忙 → 不应提前 return（后续要碰 send_message，这里用必抛的
    # backend 证明已走到直发段而不是撞忙分支）
    w.backend = type(
        "B",
        (),
        {
            "engine_state": type("E", (), {"is_streaming": False})(),
            "send_message_to_engine": lambda *a, **k: (_ for _ in ()).throw(AssertionError("已走到直发段")),
        },
    )()
    w.session_manager = None
    try:
        _call(w, card, user_card)
    except AssertionError as exc:
        assert "已走到直发段" in str(exc)
    assert w._scheduled == []
    assert card.deleted is False


def test_superseded_send_keeps_new_cards_and_pending_count(monkeypatch):
    w = _make_widget(monkeypatch)
    owner = w._current_assistant_card
    old, user = _FakeCard(), _FakeCard()
    _call(w, old, user)
    assert old.deleted and user.deleted
    assert w._current_assistant_card is owner
    assert w._deferred_send_pending == 1
    assert w._is_streaming and not w._scheduled


def test_stop_during_image_encode_discards_only_placeholders(monkeypatch):
    w = _make_widget(monkeypatch)
    card, user = _FakeCard(), _FakeCard()
    w._current_assistant_card = card
    w._is_streaming = False
    w._deferred_send_pending = 0
    _call(w, card, user)
    assert card.deleted and user.deleted
    assert w._current_assistant_card is None
    assert not w._scheduled


def test_failed_send_after_reentrant_switch_leaves_new_reply_intact(monkeypatch):
    w = _make_widget(monkeypatch)
    old, user, new = _FakeCard(), _FakeCard(), _FakeCard()
    w._current_assistant_card = old
    w.backend.engine_state.is_streaming = False

    def switch(*args, **kwargs):
        w._current_assistant_card = new
        w._deferred_send_pending = 1
        return False

    w.backend.send_message_to_engine = switch
    _call(w, old, user)
    assert old.deleted and user.deleted
    assert w._current_assistant_card is new
    assert w._is_streaming and not new.deleted
    assert w._deferred_send_pending == 1


def test_rejected_send_restores_only_unstored_input_and_keeps_new_drafts(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.qt_frontend.main_widget import InfoBar

    warning = Mock()
    monkeypatch.setattr(InfoBar, "warning", warning)
    for draft, stored in (("", False), ("新草稿", False), ("", True)):
        w = _make_widget(monkeypatch)
        w.window = lambda: None
        w._attachments = []
        w.input_area = SimpleNamespace(toPlainText=lambda: draft)
        w._restore_input_after_undo = Mock()
        w.backend = Mock(engine_state=None, tool_resources=None, send_message_to_engine=Mock(return_value=False))
        card, user = _FakeCard(), Mock(_turn_id="send-1", _restore_on_rejection=True)
        w._current_assistant_card = card
        messages = [{"role": "user", "_turn_id": "send-1"}] if stored else []
        session = SimpleNamespace(session_id="test", messages=messages)
        warning.reset_mock()
        w._finish_deferred_send("看下 /tmp/file", None, None, ["/tmp/file"], "看下 [[file]]", session, card, None, user)
        assert card.deleted and user.deleteLater.called == (not stored)
        assert not w._is_streaming and w._current_assistant_card is None
        if not stored and not draft:
            w._restore_input_after_undo.assert_called_once_with(user, "看下 [[file]]", ["/tmp/file"])
        else:
            w._restore_input_after_undo.assert_not_called()
        if not stored:
            warning.assert_called_once()


def test_late_async_rejection_cannot_roll_back_next_session(monkeypatch):
    w = _make_widget(monkeypatch)
    old, user, new = _FakeCard(), _FakeCard(), _FakeCard()
    w._current_assistant_card = old
    w.backend.engine_state.is_streaming = False
    receipts = []
    w.backend.send_message_to_engine = lambda *a, **kw: receipts.append(kw["_settled"])
    _call(w, old, user)
    assert w._is_streaming and not old.deleted and not user.deleted
    w._current_assistant_card = new
    w._reply_token = object()
    receipts.pop()(False, ConnectionError("后端断开"))
    assert old.deleted and user.deleted
    assert w._is_streaming and w._current_assistant_card is new and not new.deleted
