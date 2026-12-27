# -*- coding: utf-8 -*-
"""agent_trace「消息更新不及时 / 经常缺消息」回归测试。

复现四类真实链路里 collector 感知不到或延迟感知的消息变更：

1. **PreSend 已写入 user + 前置 hook，但首轮 LLM 未落盘工具迭代**：
   ``stream_started`` / ``stream_chunk`` 到达时 collector 只发 tail，不重新投影
   ``session.messages`` —— 用户的提问和前置 hook 在第一次 assistant 定稿前一直缺席。
2. **手动停止（stop）**：``cancel_worker`` 断开 executor→engine 的信号，
   ``_on_finalize_complete`` 直接把中断快照 ``set_messages`` 进 session 并保存，
   不发 ``messages_updated``、不发 ``stream_finished``、不发 ``error_occurred``。
   缺轻量兜底刷新时中断内容永不出现、pending 尾巴永驻。
3. **撤销 / 截断（undo / truncate）**：``_persist_session_after_mutation`` 写
   ``session.set_messages`` 后不 emit 任何 backend 信号，轨迹仍显示已撤掉的消息。
4. **轻量 TOOL 消息入参被剥离到 extras**：历史工具结果只剩 ``_x_idx``（``arguments`` 被
   offload），collector 只给 reasoning 挂了懒读，TOOL 的 ``arguments`` 缺失时既不读 extras，
   前面的 assistant ``tool_calls`` 若也 offload 取不到 arguments，导致工具入参和摘要空缺。
5. **切会话信号**：只发 ``ui.events`` 的 ``session_bound``（后端没发 ``session_changed``、
   也没 emit ``_hook_messages_updated``）时，已打开的轨迹列表应即时切到新会话。
"""

from __future__ import annotations

import os
import sys
import time

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtTest import QTest

PLUGIN_UI = "plugins/agent_trace"


def _load_modules():
    import importlib
    import importlib.util

    root = os.path.abspath(".")
    ui_path = os.path.join(root, PLUGIN_UI, "ui")
    if ui_path not in sys.path:
        sys.path.insert(0, ui_path)
    if root not in sys.path:
        sys.path.insert(0, root)
    mod_name = "agent_trace_freshness_pkg"
    if sys.modules.get(mod_name) is None:
        spec = importlib.util.spec_from_file_location(mod_name, os.path.join(ui_path, "__init__.py"))
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    return (
        importlib.import_module(f"{mod_name}.trace_collector"),
        importlib.import_module(f"{mod_name}.trace_card"),
        importlib.import_module(f"{mod_name}.trace_models"),
    )


_tc, _tcard, _tmodels = _load_modules()
TraceCollector = _tc.TraceCollector
EntryKind = _tmodels.EntryKind


class _Session:
    def __init__(self, sid: str, messages: list, system_prompt: str = "") -> None:
        self.session_id = sid
        self.messages = messages
        self.system_prompt = system_prompt


class _FakeBackend(QObject):
    _hook_messages_updated = pyqtSignal()
    messages_updated = pyqtSignal()
    stream_started = pyqtSignal()
    stream_chunk = pyqtSignal(str)
    stream_finished = pyqtSignal(str)
    tool_call_started = pyqtSignal(str, str, dict)
    tool_result_received = pyqtSignal(str, str, dict, object)
    context_updated = pyqtSignal(int, int)
    session_changed = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    model_input_captured = pyqtSignal(str, str, object)

    def __init__(self, session=None) -> None:
        super().__init__()
        self._session = session

    def get_current_session(self, sid=None):
        if sid is not None:
            return self._session if getattr(self._session, "session_id", None) == sid else None
        return self._session


class _FakeMainWidget:
    def __init__(self, wid: str, backend: _FakeBackend) -> None:
        self._window_id = wid
        self.backend = backend
        self._current_session_id = backend._session.session_id if backend._session else ""


def _make_caps(backend):
    from types import SimpleNamespace
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend.capabilities.ui_core import _stream_subscribe
    from plugins.foundation.capabilities.ui_core import _ui_events

    reg = CapabilityRegistry()
    reg.register("stream.subscribe", _stream_subscribe)
    reg.register("ui.events", _ui_events)
    pool = reg.build_pool(
        plugin="agent_trace",
        host=SimpleNamespace(backend=backend),
        surface="ui",
        declared={"stream.subscribe", "ui.events"},
    )
    return pool, reg


def _wait_sync(ms: int = _tc._SYNC_INTERVAL_MS + 40):
    QTest.qWait(ms)


def test_user_and_prehooks_visible_on_stream_started_before_persist():
    """发送消息 PreSend 写完 user/hooks 后，stream_started 一进就必须在轨迹里看到 user。"""
    session = _Session("sid-U", [])
    backend = _FakeBackend(session)
    c = TraceCollector()
    pool, reg = _make_caps(backend)
    try:
        c.attach(backend, _FakeMainWidget("win-f1", backend), pool)
        # PreSendWorker 写入：前置 hook + 真实 user（此时没有任何 messages_updated 信号）
        ts = int(time.time() * 1000)
        session.messages.extend([
            {
                "role": "user",
                "content": "<system-reminder>pre hook</system-reminder>",
                "_hook_event": "PreUserMessage",
                "timestamp": "2026-12-27 02:00:00",
                "ts_ms": ts,
            },
            {
                "role": "user",
                "content": "帮我修一下 agent_trace 不更新",
                "timestamp": "2026-12-27 02:00:00",
                "ts_ms": ts + 5,
            },
        ])
        # 这一轮模型只思考＋调工具，流正文尚未产出，落盘工具结果也在几十秒后
        backend.stream_started.emit()
        _wait_sync(150)
        raws = [r.raw or "" for r in c.records]
        assert any("PreUserMessage" not in r.raw[:30] or r.kind == EntryKind.CONTEXT for r in c.records)
        assert any("帮我修一下 agent_trace 不更新" in r for r in raws), (
            f"用户消息已写入 session.messages，但轨迹在 stream_started 后仍未显示: {raws}"
        )
    finally:
        c.detach()


def test_user_visible_on_first_stream_chunk_without_messages_updated():
    """模型直接输出正文（无工具调用，整轮结束前不发 messages_updated）→ 首个 stream_chunk 就要投影 user。"""
    session = _Session("sid-C", [])
    backend = _FakeBackend(session)
    c = TraceCollector()
    pool, reg = _make_caps(backend)
    try:
        c.attach(backend, _FakeMainWidget("win-f2", backend), pool)
        ts = int(time.time() * 1000)
        session.messages.append({"role": "user", "content": "先打招呼", "timestamp": "2026-12-27 02:00:00", "ts_ms": ts})
        backend.stream_started.emit()
        backend.stream_chunk.emit("你好")
        _wait_sync(150)
        assert any("先打招呼" in (r.raw or "") for r in c.records), "首个正文到达后仍未投影已写入的 user 消息"
    finally:
        c.detach()


def test_manual_stop_persists_partial_without_signals_sees_sync():
    """手动停止不发 messages_updated / stream_finished / error_occurred，只能靠轻量轮询兜底。"""
    session = _Session("sid-STOP", [{"role": "user", "content": "开始", "timestamp": "2026-12-27 02:00:00", "ts_ms": 1}])
    backend = _FakeBackend(session)
    c = TraceCollector()
    try:
        c.attach(backend, None)
        c._on_stream_started()
        # 手动停止：cancel_worker 断开 callback，interrupted 走 _apply_interrupted_messages_to_session
        # → session.set_messages([...partial...])，不发任何 backend 信号。
        session.messages.append({"role": "assistant", "content": "只生成了一半的回复", "timestamp": "2026-12-27 02:00:03", "ts_ms": int(time.time() * 1000)})
        # 这里保留 Anystate：测试用内部兜底轮询钩子模拟 tick
        tick = getattr(c, "_poll_tick", None)
        assert callable(tick), "TraceCollector 必须有 _poll_tick 兜底轮询（捕获停止/撤销等无信号写入）"
        tick()
        p = getattr(c, "_poll_tick_timer", None)
        if p is not None:
            p.stop()
        _wait_sync(_tc._SYNC_INTERVAL_MS * 10 + 150)
        assert any("只生成了一半的回复" in (r.raw or "") for r in c.visible_records), (
            "手动停止写入的中断回复没有任何信号，轻量轮询未将其投影出来"
        )
    finally:
        if getattr(c, "_poll_tick_timer", None) is not None:
            c._poll_tick_timer.stop()
        c.detach()


def test_truncate_without_signal_detected_by_poll():
    """撤销/截断 set_messages 后没有信号 → 轮询发现 _messages_version / 尾部差异后自动清掉已撤回记录。"""
    msgs = [
        {"role": "user", "content": "第一句", "timestamp": "2026-12-27 02:00:00", "ts_ms": 1000},
        {"role": "assistant", "content": "第一句回复", "timestamp": "2026-12-27 02:00:01", "ts_ms": 1100},
        {"role": "user", "content": "第二句（待撤回）", "timestamp": "2026-12-27 02:00:02", "ts_ms": 1200},
        {"role": "assistant", "content": "第二句回复（待撤回）", "timestamp": "2026-12-27 02:00:03", "ts_ms": 1300},
    ]
    for m in msgs:
        m["_messages_version_test"] = m.get("_messages_version_test")
    session = _Session("sid-TRUNC", list(msgs))
    session._messages_version = 1
    backend = _FakeBackend(session)
    c = TraceCollector()
    try:
        c.attach(backend, None)
        assert any("待撤回" in (r.raw or "") for r in c.records)
        # 模拟 main_widget._persist_session_after_mutation：set_messages 截短，不发信号
        session.messages[:] = msgs[:2]
        session._messages_version = 2
        tick = getattr(c, "_poll_tick", None)
        assert callable(tick)
        for _ in range(10):
            tick()
            _wait_sync(30)
            if not any("待撤回" in (r.raw or "") for r in c.records):
                break
        assert not any("待撤回" in (r.raw or "") for r in c.records), "截断后已撤回的消息仍留在轨迹列表里"
    finally:
        c.detach()


def test_offloaded_tool_arguments_read_from_extras():
    """TOOL 的 arguments 被 offload 到 extras（只有 _x_idx）时，字段检查器能读到入参。"""
    msg = {
        "role": "tool",
        "tool_call_id": "call-x",
        "name": "read",
        "content": "文件内容",
        "_x_idx": 42,
        "timestamp": "2026-12-27 02:00:00",
        "ts_ms": 1000,
    }
    loaded = {}

    class _Caps(dict):
        pass

    snap = {"session_id": "sid-X", "messages": [msg], "extras": lambda idxs: {42: {"arguments": {"path": "/tmp/a.py"}}}}
    caps = _Caps({"session.read": lambda session_id=None: snap})
    c = TraceCollector()
    c._caps = caps
    # active sid must match for loader; we intentionally don't filter by current session in independent snaps
    recs = c._project_messages([msg], system_prompt="", session_id="sid-X")
    tool_rec = next(r for r in recs if r.kind == EntryKind.TOOL)
    # If lazy-provided, detail_panel or accessor must expose arguments
    args_loader_fn = getattr(tool_rec, "args_loader", None) or (lambda: tool_rec.meta.get("arguments") or "")
    args = args_loader_fn()
    assert args, f"TOOL arguments 已剥离到 extras，但轨迹既未合并读取也没有懒读入口: meta={tool_rec.meta.keys()}"
    assert "/tmp/a.py" in args


def test_session_bound_event_refreshes_open_card_without_signals(qapp):
    """只发 ui.events 的 session_bound（无 backend.session_changed / _hook_messages_updated）时卡片即时切会话。"""
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    session_a = _Session("sid-A", [{"role": "user", "content": "会话A内容", "timestamp": "2026-12-27 02:00:00", "ts_ms": 1}])
    session_b = _Session("sid-B", [{"role": "user", "content": "会话B内容", "timestamp": "2026-12-27 02:00:00", "ts_ms": 1}])
    backend = _FakeBackend(session_a)
    mw = _FakeMainWidget("win-shared", backend)

    card = _tcard.TraceCardWidget()
    card.show()
    try:
        card._ctx_provider = lambda: {
            "window_id": "win-shared",
            "main_widget": mw,
            "colors": {},
            "is_dark": True,
            "font_size": 13,
        }
        card.set_context_provider(card._ctx_provider)
        qapp.processEvents()
        assert any("会话A内容" in (r.raw or "") for r in [x for x in card._turn_list._records])

        # 静默切到会话 B（session_manager.set_current_session 路径 + EV_SESSION_BOUND）
        backend._session = session_b
        mw._current_session_id = "sid-B"
        UIEventBus.get_instance().publish("session_bound", session_id="sid-B", prev_session_id="sid-A", window_id="win-shared")
        qapp.processEvents()
        QTest.qWait(150)
        qapp.processEvents()

        raws = "".join(r.raw or "" for r in card._turn_list._records)
        assert "会话B内容" in raws, f"session_bound 后轨迹仍停在旧会话（card._active_sid={card._active_sid}）"
        assert "会话A内容" not in raws
    finally:
        card.close()
        card.deleteLater()


def test_timeline_draws_bars_from_migration_sharing_mismatched_enum_identity(qapp):
    """跨插件热重载：时间线条计算模型不能与 paintEvent 的 Lane Enum 身份强绑定。

    回归：时间线 `_paint_lane` 原写作 `if rec.lane != lane: continue`，一旦采集器与
    时间线面板来自不同模块代（热重载后 collector 常驻保留旧实例），两边 `Lane` 枚举
    对象身份不一致，全部泳道一个条带都画不出来（实测截图：轨道底轨和刻度正常、0 条带）。
    """
    import enum

    class _ForeignLane(enum.Enum):
        INPUT = "Input"
        MODEL = "Model"
        TOOLS = "Tools"

    from plugins.agent_trace.ui.timeline_panel import TimelinePanel
    from plugins.agent_trace.ui.trace_models import TraceRecord, EntryKind

    base_recs = [
        TraceRecord(EntryKind.USER, "User", "你好", "你好", start_ts=1700000000.0, end_ts=0.0),
        TraceRecord(EntryKind.ASSISTANT, "Assistant", "你好", "你好", start_ts=1700000000.5, end_ts=1700000002.0),
        TraceRecord(EntryKind.TOOL, "bash", "ok", "ok", start_ts=1700000003.0, end_ts=1700000004.0),
    ]
    lane_val_for = {
        EntryKind.USER: _ForeignLane.INPUT,
        EntryKind.ASSISTANT: _ForeignLane.MODEL,
        EntryKind.TOOL: _ForeignLane.TOOLS,
    }

    class _MockRec:
        def __init__(self, base, lane):
            self._base = base
            self._lane = lane

        def __getattr__(self, name):
            return getattr(self._base, name)

        @property
        def lane(self):
            return self._lane

    mock_recs = [_MockRec(r, lane_val_for[r.kind]) for r in base_recs]
    tp = TimelinePanel()
    tp.resize(800, 140)
    tp.set_records(mock_recs)
    _ = tp.grab()
    assert len(tp._hit_areas) == 3, f"跨模块代 Lane 枚举身份不同导致泳道条带全空/缺失: hit_areas={len(tp._hit_areas)}"
