# -*- coding: utf-8 -*-
"""回归：输入框缓存命中统计按会话隔离 + 刷新时机补齐。

统一会话改造（每会话一份 runner/UIEngine）后，缓存统计仍停在窗口级单槽：
- A 会话的统计写入后切到 B 仍显示 A 的命中率（串台）；
- 切会话/usage 到达/错误/停止不刷新，水填与 tooltip 残留上一会话数字。
本文件锁定：backend 按 session_id 存储、主窗口刷新按当前会话读取并归零、
UIEngine 在错误/取消/停止时先把统计落盘到自己的会话。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.chat_session import ChatSession


def _stats(hit_rate: float, requests: int = 1, read_tokens: int = 1000) -> dict:
    return {
        "hit_rate": hit_rate,
        "per_request_hit_rate": hit_rate,
        "total_input_hit_rate": hit_rate,
        "cache_read_tokens": read_tokens,
        "cache_creation_5m_tokens": 0,
        "cache_creation_1h_tokens": 0,
        "cache_hits": requests,
        "cache_misses": 0,
        "cost_usd": 0.01,
        "cost_without_cache_usd": 0.03,
        "requests": requests,
    }


# ══════════════════════════════════════════════════════════════════
# backend：统计按 session_id 存储，缺省取当前 UI 绑定会话
# ══════════════════════════════════════════════════════════════════
def test_backend_cache_stats_isolated_per_session(qapp):
    backend = ChatBackend(window_id="win-cache-stats")
    backend._ui_session_id = "sess-a"
    backend.set_last_cache_stats(_stats(0.8, 2), "sess-a")
    backend.set_last_cache_stats(_stats(0.2, 1), "sess-b")

    assert backend.get_last_cache_stats("sess-a")["hit_rate"] == pytest.approx(0.8)
    assert backend.get_last_cache_stats("sess-b")["hit_rate"] == pytest.approx(0.2)
    # 缺省读当前 UI 绑定会话，不串到别的会话
    assert backend.get_last_cache_stats()["hit_rate"] == pytest.approx(0.8)
    backend._ui_session_id = "sess-b"
    assert backend.get_last_cache_stats()["hit_rate"] == pytest.approx(0.2)
    # 没有任何记录的会话返回 None，不回落到别的会话/旧单槽
    backend._ui_session_id = "sess-c"
    assert backend.get_last_cache_stats() is None

    backend.cleanup()
    assert backend._last_cache_stats_by_session == {}
    assert backend._last_cache_stats is None


def test_backend_set_without_session_uses_ui_binding(qapp):
    backend = ChatBackend(window_id="win-cache-default")
    backend._ui_session_id = "sess-a"
    backend.set_last_cache_stats(_stats(0.5, 1))
    assert backend.get_last_cache_stats("sess-a")["hit_rate"] == pytest.approx(0.5)
    assert backend._last_cache_stats_by_session["sess-a"]["requests"] == 1


# ══════════════════════════════════════════════════════════════════
# 主窗口：刷新按当前会话读取；无数据归零；跨会话 worker 不串台
# ══════════════════════════════════════════════════════════════════
class _CacheBackend:
    def __init__(self):
        self.by_session: dict = {}
        self.worker = None

    def _engine_for_session(self, sid):
        return SimpleNamespace(get_current_worker=lambda: self.worker)

    def worker_state(self, sid, **kwargs):
        from plugins.conversation_engine.services.clients import _worker_state

        return _worker_state(self, sid, **kwargs)

    def get_last_cache_stats(self, session_id=None):
        return self.by_session.get(session_id)


def _make_window(ring, backend, holder):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.context_usage_ring = ring
    window.backend = backend
    window.session_manager = SimpleNamespace(get_current_session=lambda: holder["session"])
    return window


def test_refresh_cache_stats_isolated_between_sessions():
    ring = MagicMock()
    backend = _CacheBackend()
    backend.by_session["sess-a"] = _stats(0.8, 2)
    backend.by_session["sess-b"] = _stats(0.2, 1)
    holder = {"session": SimpleNamespace(session_id="sess-a")}
    window = _make_window(ring, backend, holder)

    window._refresh_cache_stats()
    assert ring.set_cache_stats.call_args.kwargs["hit_rate"] == pytest.approx(0.8)

    holder["session"] = SimpleNamespace(session_id="sess-b")
    ring.reset_mock()
    window._refresh_cache_stats()
    assert ring.set_cache_stats.call_args.kwargs["hit_rate"] == pytest.approx(0.2)

    # 切到没有记录的会话：必须归零，不能残留上一个会话的水填/tooltip
    holder["session"] = SimpleNamespace(session_id="sess-c")
    ring.reset_mock()
    window._refresh_cache_stats()
    assert ring.set_cache_stats.call_args.args == ()
    assert ring.set_cache_stats.call_args.kwargs == {}


def test_pending_worker_keeps_only_its_session_water_until_real_usage(qtbot, monkeypatch):
    from plugins.conversation_engine.core.workers.cache_tracker import AggregatedCacheStats
    from plugins.qt_frontend.widgets.context_usage_ring import Animations, ContextUsageRing

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    backend = _CacheBackend()
    holder = {"session": SimpleNamespace(session_id="a")}
    window = _make_window(ring, backend, holder)
    backend.by_session["a"] = _stats(0.98)
    window._refresh_cache_stats()
    ring.show()
    backend.worker = _FakeWorker("a", AggregatedCacheStats())
    window._refresh_cache_stats()
    assert ring._cache_hit_rate == ring._water_level == 0.98
    assert ring._cache_pending and ring._wave_timer.isActive()
    assert ring._cache_data["read_tokens"] == 1000

    # 新一轮恰好同样命中也应反馈一次；重复刷新和本轮未命中不重播。
    backend.worker._stats = _stats(0.98)
    window._refresh_cache_stats()
    assert not ring._cache_pending and ring._hit_flash == 0
    ring._step_water()
    window._refresh_cache_stats()
    assert ring._hit_flash > 0
    backend.worker._stats = dict(_stats(0.75, 2), cache_hits=1, cache_misses=1)
    window._refresh_cache_stats()
    assert ring._hit_flash > 0
    backend.worker._stats = dict(_stats(0.90, 3), cache_hits=2, cache_misses=1)
    window._refresh_cache_stats()
    assert ring._hit_flash == 0
    backend.worker._stats = dict(_stats(0, 1, 0), cache_hits=0, cache_misses=1)
    window._refresh_cache_stats()
    assert ring._cache_hit_rate == 0 and not ring._wave_timer.isActive()

    backend.worker._stats = _stats(0.96)
    window._refresh_cache_stats()
    holder["session"] = SimpleNamespace(session_id="b")
    backend.worker = _FakeWorker("b", AggregatedCacheStats())
    window._refresh_cache_stats()
    assert ring._empty() and ring._water_level == 0
    assert not ring._wave_timer.isActive()


def test_refresh_cache_stats_ignores_worker_of_other_session():
    ring = MagicMock()
    backend = _CacheBackend()
    backend.by_session["sess-a"] = _stats(0.8, 2)
    # 活 worker 属于别的会话：不能拿它的实时统计覆盖当前会话
    backend.worker = SimpleNamespace(session_id="sess-b", get_cache_stats=lambda: _stats(0.99, 3))
    holder = {"session": SimpleNamespace(session_id="sess-a")}
    window = _make_window(ring, backend, holder)
    window._refresh_cache_stats()
    assert ring.set_cache_stats.call_args.kwargs["hit_rate"] == pytest.approx(0.8)

    # 活 worker 属于当前会话：实时数据优先于 backend 旧快照
    backend.worker = SimpleNamespace(session_id="sess-a", get_cache_stats=lambda: _stats(0.66, 4))
    ring.reset_mock()
    window._refresh_cache_stats()
    assert ring.set_cache_stats.call_args.kwargs["hit_rate"] == pytest.approx(0.66)


def _make_display_window(session, ring, backend):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.context_usage_ring = ring
    window.backend = backend
    window.session_manager = SimpleNamespace(get_current_session=lambda: session)
    window._displayed_session_id = "sess-a"
    window._welcome_layout_active = False
    window.title_edit = MagicMock()
    for name in (
        "_clear_undo_store_for_session_switch",
        "_hide_first_run_guide",
        "_cancel_history_first_paint",
        "_sync_dialog_title",
        "_restore_input_draft_for_session",
        "_refresh_queue_card",
        "_follow_session_meta_model",
        "_apply_pending_agent_switch",
        "_save_session_reading_position",
        "_update_node_preview",
        "_refresh_context_usage_indicator",
        "_scroll_to_bottom",
        "_push_workbench_updates",
    ):
        setattr(window, name, MagicMock())
    window._get_session_display_title = MagicMock(return_value="会话B")
    window._restore_cached_session_cards = MagicMock(return_value=True)
    return window


def test_display_current_session_refreshes_cache_stats_after_bind():
    ring = MagicMock()
    backend = _CacheBackend()
    bound = []
    backend.bind_ui_session = lambda sid, session=None: bound.append((sid, session))
    backend.by_session["sess-b"] = _stats(0.25, 1)

    session = ChatSession(name="会话B")
    session.session_id = "sess-b"
    window = _make_display_window(session, ring, backend)

    window._display_current_session()

    assert bound and bound[0][0] == "sess-b"
    assert ring.set_cache_stats.call_args.kwargs["hit_rate"] == pytest.approx(0.25)


def test_display_without_session_resets_cache_stats():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    ring = MagicMock()
    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.context_usage_ring = ring
    window.backend = _CacheBackend()
    window.session_manager = SimpleNamespace(get_current_session=lambda: None)
    window._clear_undo_store_for_session_switch = MagicMock()
    window._hide_first_run_guide = MagicMock()
    window._cancel_history_first_paint = MagicMock()
    window._clear_chat_area = MagicMock()
    window._push_workbench_updates = MagicMock()

    window._display_current_session()

    ring.set_cache_stats.assert_called_once_with()


@pytest.mark.parametrize("from_api", [False, True])
def test_context_updated_refreshes_cache_stats_immediately(from_api, monkeypatch):
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer

    session = ChatSession()
    window = MagicMock(
        _is_destroyed=False,
        _current_assistant_card=None,
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        context_usage_ring=MagicMock(),
        _refresh_context_usage_indicator=MagicMock(),
    )
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: callback())

    OpenAIChatToolWindow._on_context_updated(window, 3200, 5000, from_api)

    window._refresh_cache_stats.assert_called_once()


# ══════════════════════════════════════════════════════════════════
# UIEngine：错误/取消/停止时把统计按会话落盘
# ══════════════════════════════════════════════════════════════════
class _FakeWorker:
    def __init__(self, session_id: str, stats: dict):
        self.session_id = session_id
        self._stats = stats

    def get_cache_stats(self):
        return self._stats


class _FakeExecutor:
    def __init__(self, worker):
        self._current_worker = worker
        self.cancel_called = 0
        self.stop_called = 0

    def cancel_worker(self):
        self.cancel_called += 1
        self._current_worker = None

    def stop(self, timeout_ms=None):
        self.stop_called += 1
        self._current_worker = None
        return []


class _EngineBackend:
    def __init__(self):
        self.hook_manager = None
        self.saved = []

    def set_last_cache_stats(self, stats, session_id=None):
        self.saved.append((session_id, stats))


def _make_engine(worker, backend, session_id="sess-a"):
    from plugins.conversation_engine.core.engines.ui.engine import UIEngine

    engine = UIEngine.__new__(UIEngine)
    engine._conversation_executor = _FakeExecutor(worker)
    engine._backend = backend
    engine._callbacks = {}
    engine._api_mode = False
    engine._presend = None
    engine._presend_workers = set()
    engine._callback_token = None
    engine._session_manager = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id=session_id))
    return engine


def test_stop_before_first_usage_does_not_replace_last_cache_snapshot():
    backend = _EngineBackend()
    engine = _make_engine(_FakeWorker("sess-a", _stats(0, 0, 0)), backend)
    engine.stop()
    assert not backend.saved


def test_ui_engine_error_saves_cache_stats_for_own_session():
    worker = _FakeWorker("sess-a", _stats(0.9, 2))
    backend = _EngineBackend()
    engine = _make_engine(worker, backend)
    errors = []
    engine.set_callback("error", errors.append)

    engine._on_error("boom")

    assert errors == ["boom"]
    assert len(backend.saved) == 1
    sid, saved = backend.saved[0]
    assert sid == "sess-a"
    assert saved["hit_rate"] == pytest.approx(0.9)


def test_ui_engine_save_stats_falls_back_to_engine_session():
    worker = SimpleNamespace(get_cache_stats=lambda: _stats(0.7, 1))
    backend = _EngineBackend()
    engine = _make_engine(worker, backend, session_id="sess-fallback")

    engine._save_cache_stats()

    assert backend.saved[0][0] == "sess-fallback"


@pytest.mark.parametrize("action", ["cancel_streaming", "stop"])
def test_ui_engine_cancel_or_stop_saves_cache_stats_before_worker_detached(action):
    worker = _FakeWorker("sess-a", _stats(0.6, 1))
    backend = _EngineBackend()
    engine = _make_engine(worker, backend)

    getattr(engine, action)()

    assert len(backend.saved) == 1
    assert backend.saved[0][0] == "sess-a"
    assert backend.saved[0][1]["hit_rate"] == pytest.approx(0.6)
    assert engine._conversation_executor._current_worker is None


def test_cache_tooltip_distinguishes_zero_unknown_and_partial(qapp):
    from plugins.qt_frontend.widgets.context_usage_tooltip import ContextBreakdownTooltip

    tip = ContextBreakdownTooltip()
    tip._rebuild_stats({"requests": 1, "cache_unknown": 1}, 0)
    assert tip._cache_val.text() == "未上报"
    tip._rebuild_stats({"requests": 1, "cache_unknown": 0, "hit_rate": 0}, 0)
    assert tip._cache_val.text() == "0%"
    tip._rebuild_stats({"requests": 3, "cache_unknown": 1, "hit_rate": 0.62, "cost_savings": 1}, 0)
    assert tip._cache_val.text() == "62% · 1 次未上报"
    tip._rebuild_stats({}, 0)
    assert tip._cache_row.isHidden()
    tip.deleteLater()
