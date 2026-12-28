# -*- coding: utf-8 -*-
"""agent_trace.TraceCollector — 后台轨迹采集器（v3）。

核心设计（在 v2「messages 唯一事实源」基础上强化）：

1. **session.messages 是唯一事实源**：records 是 messages 的 1:1 稳定投影。
2. **实时信号只写 timing 表**：tool/stream 起止时间记到 ``_timing`` /
   ``_streams``，投影时按 tool_call_id / assistant 序号回填精确毫秒时长。
3. **in-flight 尾巴**放 ``_tail`` 单独展示，落盘后自动被正式记录取代。
   工具尾巴的生命周期（关键，勿简化）：``tool_result_received`` 到达时消息
   **还没落盘**，此刻只把尾巴「就地收尾」（停表 / 清 pending / 标状态）
   并保留；真正的撤除发生在 ``messages_updated``（落盘事件）之后的 ``_sync``
   里，按 tool_call_id 比对已落盘记录。提前删 = 该工具条在列表里凭空消失。
4. **tail 稳定化**：``_set_tail`` 与 ``_tail_sig`` 快照比对，内容没变就不发
   信号 — 修复 v2 每次 ``_sync`` 无条件 emit tailChanged 导致列表全量重建
   （「历史记录一直在刷新」）的问题。快照而非现场签名：tail 记录支持就地
   修改（``_finish_tool_tail`` / ``_update_tail_args``）。
5. **TraceCollectorHub**：per-window 常驻采集器管理。每个对话标签页的
   backend 各挂一个 collector **持续收集**（后台标签页的工具耗时/流耗时不
   丢失），轨迹卡切换标签页时只是切换「展示哪个 collector」。

时长语义：
- 消息类条目 duration = 下一条消息 timestamp − 本条 timestamp；同秒注入
  （hook 连发）为 0 — UI 侧对消息类显示绝对时间而非时长。
- TOOL / ASSISTANT 优先用实时信号给的精确起止。
- ``TraceRecord.duration_ms`` 不对已完成记录回退 ``time.time()``（P023）。
"""

from __future__ import annotations

from copy import deepcopy
import inspect
import json
import time
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple, Tuple

from loguru import logger
from PyQt5.QtCore import QObject, QTimer, pyqtSignal

from .trace_models import (
    GAP_CAP_S,
    MIN_SPAN_S,
    EntryKind,
    TraceRecord,
    content_to_text,
    estimate_tokens_text,
    infer_message_kind,
    is_real_user_message,
    message_label,
    message_source,
    preview_text,
    tool_arg_summary,
    truncate,
)


# 秒级 timestamp 字符串 → epoch 的解析缓存（见 TraceCollector._parse_timestamp）


def _get_cap(source: Any, cap_id: str) -> Any:
    """从 CapabilityPool / InjectedCapabilities / Mapping 中安全取能力项。"""
    if source is None:
        return None
    if isinstance(source, dict):
        return source.get(cap_id)
    # InjectedCapabilities: 内部有 _values / values
    values = getattr(source, "values", None)
    if isinstance(values, dict) and cap_id in values and not isinstance(source, type):
        try:
            if source[cap_id] is not None:
                return source[cap_id]
        except Exception:
            pass
    try:
        getter_item = getattr(source, "__getitem__", None)
        if getter_item is not None:
            try:
                allowed = cap_id in source
            except Exception:
                allowed = True
            if allowed:
                return source[cap_id]
    except Exception:
        pass
    try:
        vals = getattr(source, "_values", None)
        if isinstance(vals, dict) and cap_id in vals:
            return source[cap_id]
    except Exception:
        pass
    return None


_TS_CACHE: Dict[str, float] = {}

# 增量投影时固定重投影的尾部消息条数：流式正文增长 / elapsed_ms 落盘 /
# 工具结果写入都发生在最后几条消息上。一轮工具调用可长达 user +
# assistant(tool_calls) + tool×N + assistant，取 8 覆盖绝大多数轮次。
_KEEP_TAIL = 8

# 连续落盘事件的投影间隔（毫秒）。
_SYNC_INTERVAL_MS = 100

# 代际标记计数器
import itertools as _itertools

_POLL_GEN_COUNTER = _itertools.count(1)

# 轻量版本轮询间隔（毫秒）：手动停止 / 撤销截断 / 静默切会话等路径只改
# session.messages 不发 backend 信号，靠它兜住。空转只读 _messages_version O(1)，
# 只有版本号变化才走原有节流 _sync。
_POLL_INTERVAL_MS = 500


class TraceCollector(QObject):
    """常驻 Qt 对象：订阅一个对话窗口的 backend 信号，维护该会话的轨迹快照。"""

    # 会话切换 / 不可恢复变化 → UI 全量重置
    recordsReset = pyqtSignal()
    # 尾部追加（start, count）— 相对已落盘投影 _records
    recordsAppended = pyqtSignal(int, int)
    # 区段回填变化（start, count）— timing 回填 / 状态收尾
    recordsUpdated = pyqtSignal(int, int)
    # in-flight 尾部临时记录变化（仅在 tail 内容实际变化时发射）
    tailChanged = pyqtSignal()
    inputCaptured = pyqtSignal()
    previewChanged = pyqtSignal()

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._records: List[TraceRecord] = []
        # 同一份落盘投影供所有消息卡共享吞吐量。只保存汇总值，不保留旧消息。
        self._footer_totals: tuple | None = None
        self._tail: List[TraceRecord] = []
        # 上次 emit 时的 tail 签名快照。⚠️ 不能拿「当前 self._tail 的签名」当基准：
        # tail 里的 TraceRecord 会被**就地修改**（_finish_tool_tail 停表、
        # _update_tail_args 补参数），两次都算当下状态会恒等 → 判重短路 →
        # 信号永不发射，UI 停在「进行中」。快照才是真正的「上次发出的是什么」。
        self._tail_sig: tuple = ()
        # tool_call_id → {"start", "end", "success", "name", "args", "result"}
        self._timing: Dict[str, Dict[str, Any]] = {}
        # assistant 流列表（按完成序）：{"start": float, "end": float}
        self._streams: List[Dict[str, float]] = []
        # 首次投影时已存在的 assistant 消息数（历史消息数），实时流序号 = k - base
        self._stream_base = 0
        self._active_session_id: str = ""
        self._bound_backend: Optional[Any] = None
        self._bound_main_widget: Optional[Any] = None
        # 能力池（经 attach 传入；有它时信号订阅走 stream.subscribe）
        self._caps: Optional[Any] = None
        self._stop_streams = None
        # (消息序号, 文本长度) → token 数
        self._token_cache: Dict[tuple, int] = {}
        # ── 增量投影状态（见 _try_incremental）──
        self._proj_count = 0
        self._changed_tools: set[str] = set()
        self.latest_input: Optional[tuple[str, float, dict]] = None
        self._last_sync_at = 0.0
        self._proj_sys: str = ""  # 上次投影时的 system_prompt
        self._poll_tick_timer: Optional[QTimer] = None  # 兼容测试主动 stop 的句柄
        self._poll_gen_token = None
        self._stop_ui_events = None
        self._last_poll_version: tuple = ()

    # ──────────────────── 公共 API ────────────────────

    @staticmethod
    def _self_pool(main_widget: Any):
        """未拿到 ctx 能力池时按插件名取池（仍走统一入口，不绕过声明裁剪）。

        生产路径由主程序注入 ctx["capabilities"]；这里是给"窗口已在但 ctx 还没到"
        与测试直调 attach 的场景兜底。构建失败返回 None = 不订阅。

        用 ``pool_for`` 而不是手写 ``build_pool``：后者要插件自己拼 ``declared``，
        等于自己给自己发权限（本插件曾漏声明 ui.events，声明形同虚设）。
        """
        if main_widget is None:
            return None
        try:
            from drifox_zero.sdk import pool_for

            return pool_for("agent_trace", surface="ui", host=main_widget)
        except Exception as e:
            logger.warning(f"[agent_trace] 取能力池失败: {e}")
            return None

    def attach(self, backend: Any, main_widget: Any, capabilities: Any = None) -> None:
        """挂到指定 backend / 主窗口（幂等，backend 变化时重挂）。"""
        if backend is None:
            self.detach()
            return
        if (
            self._bound_backend is backend
            and self._stop_streams is not None
            and (capabilities is None or self._caps is capabilities)
        ):
            self._bound_main_widget = main_widget
            self._start_poll_timer()
            return
        self.detach()
        self._bound_backend = backend
        self._bound_main_widget = main_widget
        if capabilities is None:
            capabilities = self._self_pool(main_widget)
        self._caps = capabilities
        if capabilities is not None:
            try:
                self._setup_subscriptions(capabilities)
            except Exception as exc:
                logger.warning(f"[agent_trace] 订阅对话流失败: {exc}")
        self._start_poll_timer()
        self._sync(emit_reset=True)

    def _setup_subscriptions(self, capabilities) -> None:
        def _bind_from(ready, must_caps):
            stream_fn = _get_cap(ready, "stream.subscribe") or _get_cap(must_caps, "stream.subscribe")
            stop_streams = self._subscribe_stream(stream_fn) if stream_fn is not None else None
            ui_fn = _get_cap(ready, "ui.events")
            stop_bus = self._subscribe_bus_events(ui_fn)

            def _close_all(ss=stop_streams, sb=stop_bus):
                for fn in (sb, ss):
                    if callable(fn):
                        try:
                            fn()
                        except Exception:
                            pass

            return _close_all

        # 分支只声明必需的 stream.subscribe。ui.events 是可选补充：若放在 branch/
        # restrict 参数里，未在该 pool 的 declared 清单中声明时连分支裁剪都会直接抛
        # CapabilityDenied。改为在主能力池（且确实声明了 ui.events）单独订阅，
        # bus 回调带活态闸阀，detach / 插件卸载都会停掉。
        branch_fn = getattr(capabilities, "branch", None)
        if callable(branch_fn) and not isinstance(capabilities, dict):
            child = branch_fn("stream.subscribe", owner=self)
            child_inject = getattr(child, "inject", None)
            if callable(child_inject):
                child_inject(["stream.subscribe"], lambda ready, c=child: _bind_from(ready, c))
                self._stop_streams = child.close
            else:
                inner = _bind_from(child, child)

                def _close_child(inner=inner, child=child):
                    try:
                        if callable(inner):
                            inner()
                    finally:
                        child.close()

                self._stop_streams = _close_child
            return

        inject_fn = getattr(capabilities, "inject", None)
        if callable(inject_fn) and not isinstance(capabilities, dict):
            handle = inject_fn(
                ["stream.subscribe"],
                lambda ready: _bind_from(ready, capabilities),
                optional=["ui.events"],
            )
            self._stop_streams = handle if callable(handle) else _bind_from(capabilities, capabilities)
            return

        self._stop_streams = _bind_from(capabilities, capabilities)

    def _start_poll_timer(self) -> None:
        # 用 singleShot 自续链替代 QTimer.connect：不注册额外 .connect AST，
        # detach 后通过 token 代际失效使未触发的单次 timer 自动作废（不再重排）。
        marker = (self, next(_POLL_GEN_COUNTER))
        self._poll_gen_token = marker
        self._last_poll_version = self._session_version_stamp()
        if self._bound_backend is not None:
            QTimer.singleShot(_POLL_INTERVAL_MS, self._make_poll_step(marker))

    def _make_poll_step(self, token: tuple):
        def _step():
            if self._poll_gen_token is not token or self._bound_backend is None:
                return
            self._poll_tick()
            QTimer.singleShot(_POLL_INTERVAL_MS, self._make_poll_step(token))

        return _step

    def _session_version_stamp(self) -> tuple:
        """O(1) 消息列表版本指纹（不看正文、不遍历），用于兜底捕获无声写入。"""
        be = self._bound_backend
        if be is None:
            return ("", 0, 0, 0, 0, 0)
        try:
            session = be.get_current_session()
        except Exception:
            return ("", 0, 0, 0, 0, 0)
        if session is None:
            return ("", 0, 0, 0, 0, 0)
        try:
            msgs = session.messages
        except Exception:
            msgs = None
        last_ts_ms = 0
        if msgs:
            tail = msgs[-1]
            last_ts_ms = tail.get("ts_ms") or 0 if isinstance(tail, dict) else 0
        return (
            str(getattr(session, "session_id", "") or ""),
            int(getattr(session, "_messages_version", 0) or 0),
            id(session),
            id(msgs) if msgs is not None else 0,
            len(msgs) if msgs is not None else -1,
            last_ts_ms,
        )

    def _poll_tick(self) -> None:
        """捕获手动停止落盘 / 撤销截断 / 外部直改 messages 等后端不发信号的场景。"""
        stamp = self._session_version_stamp()
        if stamp != self._last_poll_version:
            self._last_poll_version = stamp
            self._on_messages_updated()

    def _resync_if_delayed_sid(self, target_sid: str) -> None:
        if self._bound_backend is None:
            return
        cur_sid = str(getattr(self._current_session(), "session_id", "") or "")
        if cur_sid and (cur_sid != self._active_session_id or (target_sid and cur_sid != self._active_session_id)):
            self.refresh()
            self._last_poll_version = self._session_version_stamp()

    def _subscribe_bus_events(self, ui_fn) -> Optional[Callable[[], None]]:
        """订阅 session_bound / session_removed / conversation_error，返回精确退订闭包。

        ui.events 走能力池 BoundResource（返回 None 由宿主自动释放），纯仓库 / 测试 dict
        fallback 到 SDK 的 UIEventBus 并自行 unsubscribe。alive 闸阀保证 detach 后停止响应。
        """
        alive = {"ok": True}
        wid = str(getattr(self._bound_main_widget, "_window_id", "") or "")

        def _on_bound(payload: dict) -> None:
            if not alive["ok"]:
                return
            target_sid = str((payload or {}).get("session_id") or "")
            cur_sid = str(getattr(self._current_session(), "session_id", "") or "")
            if not target_sid or target_sid != self._active_session_id or cur_sid != self._active_session_id:
                self.refresh()
                self._last_poll_version = self._session_version_stamp()
                QTimer.singleShot(0, lambda sid=target_sid: self._resync_if_delayed_sid(sid))

        def _on_removed(_payload: dict) -> None:
            if not alive["ok"]:
                return
            self.refresh()
            self._last_poll_version = self._session_version_stamp()

        def _on_err(payload: dict) -> None:
            if not alive["ok"] or not isinstance(payload, dict):
                return
            pwid = str(payload.get("window_id") or "")
            if not pwid or pwid == wid:
                self._on_error_occurred(str(payload.get("message") or ""))
                self._on_messages_updated()

        bus_api = None
        if callable(ui_fn):
            try:
                bus_api = ui_fn()
            except Exception:
                bus_api = None
        if bus_api is not None and callable(bus_api.get("subscribe")):
            try:
                bus_api["subscribe"]("session_bound", _on_bound)
                bus_api["subscribe"]("session_removed", _on_removed)
                bus_api["subscribe"]("conversation_error", _on_err)
                return lambda: alive.__setitem__("ok", False)
            except Exception as exc:
                logger.debug(f"[agent_trace] ui.events 订阅失败，回退总线直订: {exc}")

        callbacks = []
        try:
            from drifox_zero.sdk import UIEventBus

            bus = UIEventBus.get_instance()
            for ev_name, cb in (
                ("session_bound", _on_bound),
                ("session_removed", _on_removed),
                ("conversation_error", _on_err),
            ):
                bus.subscribe(ev_name, cb)
                callbacks.append((ev_name, cb))
        except Exception as exc:
            logger.debug(f"[agent_trace] UIEventBus 订阅失败: {exc}")

        def _stop() -> None:
            alive["ok"] = False
            try:
                from drifox_zero.sdk import UIEventBus

                bus = UIEventBus.get_instance()
                for ev_name, cb in callbacks:
                    bus.unsubscribe(ev_name, cb)
                callbacks.clear()
            except Exception:
                pass

        return _stop if callbacks else None

    def _subscribe_stream(self, subscribe_fn):
        if subscribe_fn is None:
            return None
        backend = self._bound_backend
        events = {
            "tool_call_started": self._on_tool_call_started,
            "tool_result_received": self._on_tool_result_received,
            "stream_started": self._on_stream_started,
            "stream_chunk": self._on_stream_chunk,
            "stream_finished": self._on_stream_finished,
            "error_occurred": self._on_error_occurred,
            "_hook_messages_updated": self._on_messages_updated,
            "messages_updated": self._on_messages_updated,
            "model_input_captured": self._on_model_input,
            "context_updated": self._on_context_updated,
            "session_changed": self._on_session_changed_signal,
            "ui_session_event": self._on_ui_session_event,
        }
        if backend is not None:
            events = {k: cb for k, cb in events.items() if hasattr(backend, k)}
        bound = subscribe_fn(events)
        return getattr(bound, "close", None)

    def _subscribe(self, ready):
        """兼容旧测试或直调路径（能力池 / Mapping 均可）。"""
        fn = _get_cap(ready, "stream.subscribe")
        if fn is None and isinstance(ready, dict):
            fn = ready.get("stream.subscribe")
        return self._subscribe_stream(fn)

    def _on_context_updated(self, *_args: Any) -> None:
        now = time.monotonic()
        if now - getattr(self, "_last_ctx_sync_at", 0.0) >= 0.25:
            self._last_ctx_sync_at = now
            self._on_messages_updated()

    def _on_ui_session_event(self, session_id: str, event: Any) -> None:
        cur_sid = str(getattr(self._current_session(), "session_id", "") or "")
        if cur_sid and str(session_id or "") != cur_sid:
            return
        payload = event if isinstance(event, dict) else {}
        etype = str(payload.get("type") or "")
        if etype == "run_stopped":
            now = time.time()
            for s in self._streams:
                if not s.get("end"):
                    s["end"] = now
            for rec in self._tail:
                if rec.is_pending:
                    rec.is_pending = False
                    rec.end_ts = now
            self._set_tail(self._tail)
            self._on_messages_updated()
        elif not etype or etype in ("run_started", "run_finished", "error", "messages_updated"):
            self._on_messages_updated()

    def _on_session_changed_signal(self, _sid: str = "") -> None:
        self.refresh()
        self._last_poll_version = self._session_version_stamp()

    def detach(self) -> None:
        """切换后端或关窗：退订流与 bus，停止轻量轮询定时器。"""
        stop, self._stop_streams = self._stop_streams, None
        if stop is not None:
            try:
                stop()
            except Exception:
                pass
        timer = getattr(self, "_poll_tick_timer", None)
        if timer is not None:
            timer.stop()
        self._poll_gen_token = None
        self._bound_backend = None
        self._bound_main_widget = None
        self._caps = None

    @property
    def bound_main_widget(self) -> Optional[Any]:
        return self._bound_main_widget

    @property
    def records(self) -> List[TraceRecord]:
        """已落盘消息的稳定投影。"""
        return list(self._records)

    @property
    def tail(self) -> List[TraceRecord]:
        """in-flight 尾部临时记录（流式生成中 / 工具执行中）。"""
        return list(self._tail)

    @property
    def visible_records(self) -> List[TraceRecord]:
        """UI 展示列表 = 稳定投影 + in-flight 尾巴。"""
        return self._records + self._tail

    @property
    def has_pending(self) -> bool:
        return any(r.is_pending for r in self._tail)

    # ──────────────────── 会话同步 ────────────────────

    def refresh(self) -> None:
        """外部驱动的一次全量同步（切回标签页时调用）。"""
        self._sync()

    def reset(self) -> None:
        """清空采集缓存并重新投影 — 对应 UI 顶栏「清除」按钮。

        只清 **运行时缓存**（tool timing / stream timing / in-flight 尾巴），
        **不动 session.messages**：消息历史是事实源，清了就没了。
        清完立即从 messages 重新投影并 emit recordsReset。
        """
        self._records = []
        self._footer_totals = None
        self._changed_tools.clear()
        self._tail = []
        self._timing.clear()
        self._streams.clear()
        self._stream_base = 0
        self._sync(emit_reset=True)

    def _current_session(self) -> Optional[Any]:
        be = self._bound_backend
        if be is None:
            return None
        try:
            return be.get_current_session()
        except Exception:
            return None

    def _on_model_input(self, sid: str, protocol: str, body: dict) -> None:
        if sid != getattr(self._current_session(), "session_id", None):
            return
        if sid != self._active_session_id:
            self.refresh()
        self.latest_input = (protocol, time.time(), body)
        self.inputCaptured.emit()

    def record_slice(self, start: int, count: int) -> List[TraceRecord]:
        return self._records[start : start + count]

    def _on_messages_updated(self, *_args: Any) -> None:
        # 空闲后的首个事件在下一拍投影；连续写入仍合并，避免长会话抢占 UI。
        if getattr(self, "_sync_pending", False):
            return
        self._sync_pending = True
        elapsed_ms = int((time.monotonic() - self._last_sync_at) * 1000)
        QTimer.singleShot(max(0, _SYNC_INTERVAL_MS - elapsed_ms), self._sync_after_throttle)

    def _sync_after_throttle(self) -> None:
        self._sync_pending = False
        self._last_sync_at = time.monotonic()
        try:
            self._sync()
        except Exception as e:
            logger.warning(f"[agent_trace] _sync failed: {e}\n{traceback.format_exc()}")

    def _sync(self, emit_reset: bool = False) -> None:
        """从 session.messages 全量重建投影，与旧列表 diff 后发增量信号。"""
        session = self._current_session()
        if session is None:
            if self._records or emit_reset:
                self._clear_all()
                self.recordsReset.emit()
            return

        sid = getattr(session, "session_id", "")
        if sid and sid != self._active_session_id:
            self._reset_runtime_state(sid)
            emit_reset = True

        messages = getattr(session, "messages", None) or []
        sys_prompt = ""
        try:
            sys_prompt = (getattr(session, "system_prompt", "") or "").strip()
        except Exception:
            pass
        new_records = self._project(messages, sys_prompt, session_id=sid)
        # 追加、等长回填和切会话都会换投影，必须在发信号前失效。
        self._footer_totals = None

        if emit_reset or not self._records:
            self._records = new_records
            # 重置点重算流基线：基线之前的历史 assistant 消息永远不会有实时流
            # （修「历史 assistant 消息抢占新流 timing → LLM 时长全 0」的序号错位）
            self._stream_base = sum(1 for r in new_records if r.kind == EntryKind.ASSISTANT)
            self.recordsReset.emit()
            self._set_tail(self._tail)  # clear/reset 可能清了 tail → 让 UI 收敛
            return

        old = self._records
        n_common = min(len(old), len(new_records))
        first_diff = n_common
        last_diff = -1
        for i in range(n_common):
            if old[i] is new_records[i]:
                continue
            if self._signature(old[i]) == self._signature(new_records[i]):
                new_records[i] = old[i]
            else:
                first_diff = min(first_diff, i)
                last_diff = i

        if len(new_records) >= len(old) and (first_diff == n_common or first_diff == len(old) - 1):
            # 纯尾部追加
            self._records = new_records
            if first_diff < n_common:
                self.recordsUpdated.emit(first_diff, 1)
            if len(new_records) > len(old):
                self.recordsAppended.emit(len(old), len(new_records) - len(old))
        elif len(new_records) == len(old):
            # 等长回填（timing 补齐 / 状态收尾）
            self._records = new_records
            if first_diff < n_common:
                self.recordsUpdated.emit(first_diff, last_diff - first_diff + 1)
        else:
            # 头部内容变化 / 缩短（截断、压缩等）→ 整体重置
            self._records = new_records
            self.recordsReset.emit()

        # hook 注入落盘后，清掉「hook 执行中」的尾巴（经 _set_tail 判重）
        if self._tail:
            self._set_tail([r for r in self._tail if r.kind != EntryKind.CONTEXT])

        # 工具尾巴：正式记录落盘后撤掉临时行（工具结果与落盘之间有时间差，
        # 详见 _on_tool_result_received 的收尾策略）。
        if self._tail:
            persisted_ids = {
                r.meta.get("tool_call_id")
                for r in new_records
                if r.kind == EntryKind.TOOL and r.meta.get("tool_call_id")
            }
            if persisted_ids:
                self._set_tail(
                    [
                        r
                        for r in self._tail
                        if not (r.kind == EntryKind.TOOL and r.meta.get("tool_call_id") in persisted_ids)
                    ]
                )

        # assistant 已有正式落盘记录时，同步清掉「正在生成」尾巴 —— README 承诺的
        # 「落盘后自动被正式记录取代」。只靠 stream_finished 清会在 finished
        # 丢失的路径（手动停止 / 异常中断）留下永久走动时长的僵尸尾巴。
        # 正式 assistant 消息落盘后取代同批的 in-flight「正在生成…」尾巴（README 承诺）。
        n_assistant = sum(1 for r in new_records if r.kind == EntryKind.ASSISTANT)
        if self._tail and n_assistant > self._stream_base:
            self._stream_base = n_assistant
            self._set_tail(
                [
                    r
                    for r in self._tail
                    if not (r.kind == EntryKind.ASSISTANT and (r.is_pending or r.meta.get("terminal_error")))
                ]
            )
        self._last_poll_version = self._session_version_stamp()

    def _clear_all(self) -> None:
        self._records = []
        self._footer_totals = None
        # ⚠️ 必须经 _set_tail 走一遍：清空时 UI 那边可能还挂着尾巴行，只有它
        # 会 emit tailChanged 让列表收敛。直接赋值 + 重置快照会吞掉这次信号，
        # 留下永不消失的幽灵行。
        self._set_tail([])
        self._timing.clear()
        self._streams.clear()
        self._stream_base = 0
        self._active_session_id = ""
        self._token_cache.clear()
        self._proj_count = 0
        self._changed_tools.clear()
        self.latest_input = None
        self.inputCaptured.emit()

    def _reset_runtime_state(self, sid: str) -> None:
        self._clear_all()
        self._active_session_id = sid

    @staticmethod
    def _signature(r: TraceRecord) -> tuple:
        """轻量签名 — diff 判断内容是否变化。"""
        return (r.kind, r.label, r.start_ts, r.end_ts, r.is_error, r.turn_no, r.raw, r.preview, r.meta, r.message)

    @staticmethod
    def _tail_signature(tail: List[TraceRecord]) -> tuple:
        return tuple(
            (r.kind, r.label[:32], round(r.start_ts, 3), round(r.end_ts, 3), r.is_pending, r.is_error, r.raw, r.preview, r.meta.get("args_placeholder"))
            for r in tail
        )

    def _make_reasoning_loader(self, session_id: str, msg_idx: int):
        """轻量消息 reasoning 懒读闭包（message_extras 探测式，失败返回空串）。"""

        def _load() -> str:
            try:
                caps = self._caps
                if caps is None or "session.read" not in caps:
                    return ""
                try:
                    snap = caps["session.read"](session_id=session_id)
                except TypeError:
                    snap = caps["session.read"]()
                if not isinstance(snap, dict) or not snap or snap.get("session_id") != session_id:
                    return ""
                load = snap.get("extras")
                if not callable(load):
                    return ""
                patch = load([msg_idx])
                row = patch.get(msg_idx) if isinstance(patch, dict) else None
                return str(row.get("reasoning_content") or "") if isinstance(row, dict) else ""
            except Exception:
                return ""

        return _load

    def _set_tail(self, new_tail: List[TraceRecord]) -> None:
        """tail 稳定化赋值：内容没变不发信号（修「历史记录一直在刷新」）。"""
        new_sig = self._tail_signature(new_tail)
        if new_sig == self._tail_sig:
            return
        self._tail = list(new_tail)
        self._tail_sig = new_sig
        self.tailChanged.emit()

    # ──────────────────── 增量投影 ────────────────────

    def _project(self, messages: List[Dict[str, Any]], system_prompt: str, session_id: str = "") -> List[TraceRecord]:
        """投影入口：能增量就增量，否则全量。

        ⚠️ ``_sync`` 会被 hook 注入 / 工具结果高频触发，而全量投影是 O(全部历史
        消息)。稳态下（一轮对话只在尾部追加几条）绝大多数工作是完全重复的。
        """
        records = self._try_incremental(messages, system_prompt, session_id=session_id)
        if records is None:
            records = self._project_messages(messages, system_prompt=system_prompt, session_id=session_id)
        self._proj_count = len(messages)
        self._changed_tools.clear()
        self._proj_sys = system_prompt
        return records

    def _try_incremental(
        self, messages: List[Dict[str, Any]], system_prompt: str, session_id: str = ""
    ) -> Optional[List[TraceRecord]]:
        """前缀复用：只重投影尾部 K 条。返回 None = 不适用（调用方回退全量）。

        走增量的前提（**全部**满足）：
        - 上次投影过且 ``_records`` 非空；
        - 消息只增不减 —— 截断 / 压缩会让长度变小 → 回退全量；
        - 前缀逐条等于上次深拷贝的快照，且没有迟到的工具计时；
        - ``system_prompt`` 未变（变了要重新合成 SYSTEM 行）。

        尾部固定重投影 ``_KEEP_TAIL`` 条：流式 assistant 正文增长、
        ``elapsed_ms`` / ``token_usage`` 落盘、工具结果写入，全都发生在最后
        几条消息上 —— 只复用前缀不会漏掉这些**原地修改**。

        任何异常 / 形状不符都回退全量，绝不因优化破坏数据正确性。
        """
        n_prev = self._proj_count
        if not n_prev or not self._records:
            return None
        if len(messages) < n_prev or system_prompt != self._proj_sys:
            return None
        # SYSTEM 是合成行（不在 messages 里）→ records 比 messages 多 1
        offset = 1 if self._records[0].source == "session.system_prompt" else 0
        if len(self._records) != n_prev + offset:
            return None
        cut_msg = max(0, n_prev - _KEEP_TAIL)
        while cut_msg > 0 and messages[cut_msg - 1].get("_hook_event") and not is_real_user_message(messages[cut_msg - 1]):
            cut_msg -= 1
        # set_messages 会重新规范化每个字典。用独立快照比较，兼容等值副本和嵌套字段原地改写。
        for j in range(cut_msg):
            msg = messages[j]
            if msg != self._records[j + offset].message:
                return None
            if self._changed_tools and msg.get("role") == "tool" and msg.get("tool_call_id") in self._changed_tools:
                return None
        try:
            cut_rec = cut_msg + offset
            # 首条消息决定合成 SYSTEM 行的起点。真实 system 行增删时也须重新判断是否合成。
            if not cut_msg and offset and messages[0] != self._records[offset].message:
                return None
            if any(r.kind == EntryKind.SYSTEM for r in self._records[cut_rec:]):
                return None
            prefix = self._records[:cut_rec]
            # 轮次号必须接着前缀继续数，否则新消息全变成 Turn 0。
            # ⚠️ 不能用 ``prefix[-1].turn_no``：前置 hook 现在归属**其后**那一轮
            # （见 _project_messages 的轮次归属说明），前缀末尾若是「属于下一轮
            # 的 hook」，它的 turn_no 已经 +1，拿它当 turn_start 会让紧接着的
            # user 又 +1 → 整片轮次号偏移一位。
            # 真实 user 计数才是稳定基准（O(切片长度) 的字典取值比较，远低于
            # 全量投影的时间戳解析 / 内容拼接成本）。
            turn = sum(1 for m in messages[:cut_msg] if is_real_user_message(m))
            tail = self._project_messages(
                messages[cut_msg:],
                system_prompt=system_prompt,
                start_index=cut_msg,
                turn_start=turn,
                synthesize_system=False,
                session_id=session_id,
            )
            if any(r.kind == EntryKind.SYSTEM for r in tail):
                return None
            if session_id:
                # 相同的尾部工具沿用上次的外存探测结果，只给新记录补读参数。
                for rec, old in zip(tail, self._records[cut_rec:]):
                    if rec.kind != EntryKind.TOOL or rec.meta.get("arguments"):
                        continue
                    if "_extras_args_probed" in old.meta and rec.message == old.message:
                        rec.meta["_extras_args_probed"] = old.meta["_extras_args_probed"]
                        if args := old.meta.get("arguments"):
                            rec.meta["arguments"] = args
                            rec.preview = old.preview
                self._backfill_offloaded_tool_args(tail, session_id)
            records = prefix + tail
            if len(records) != len(messages) + offset:  # 形状校验（防御）
                return None
            # 只有**最后一条前缀记录**的占用区间会受新尾部影响
            if prefix:
                self._fill_span_ends(records, start_index=max(0, cut_rec - 1))
            return records
        except Exception as e:  # noqa: BLE001 — 优化路径绝不能抛穿到 UI
            logger.debug(f"[agent_trace] 增量投影失败，回退全量: {e}")
            return None

    # ──────────────────── messages → records 投影 ────────────────────

    def _project_messages(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: str = "",
        start_index: int = 0,
        turn_start: int = 0,
        synthesize_system: bool = True,
        session_id: str = "",
    ) -> List[TraceRecord]:
        """把 ``session.messages`` 投影成 ``TraceRecord`` 列表。

        Args:
            start_index: 本片首条消息在**完整 messages 中的绝对序号**（影响
                ``source`` 文案与 token 缓存键；增量投影传切点，全量传 0）。
            turn_start: 起始轮次号（增量投影接前缀的最后一轮）。
            synthesize_system: 是否合成 SYSTEM 行（增量投影的尾部片必须关掉，
                否则会在列表中间插一行）。
        """
        records: List[TraceRecord] = []
        turn = turn_start
        # 旧会话的工具结果可能只保留调用 ID，参数仍在之前的 assistant.tool_calls。
        calls = {}

        def remember_calls(message):
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("id") and isinstance(call.get("function"), dict):
                    calls[call["id"]] = call["function"]

        if start_index and any(m.get("role") == "tool" and m.get("arguments") is None for m in messages):
            offset = int(self._records[0].source == "session.system_prompt")
            for previous in self._records[offset : offset + start_index]:
                remember_calls(previous.message or {})
        # ── 轮次归属（口径对齐主程序 ``get_user_round_ranges``）──
        # ⚠️ hook 消息（PreUserMessage 等）注入在真实 user **之前**。若按
        # 「遇到 user 才 +1」的顺序计数，这些 hook 会落到**上一轮** →
        # 筛 Turn N 时本轮 PreUserMessage 缺席，却混入属于 Turn N+1 的那条
        # （用户报「preuser 筛错了」的根因）。
        # 主程序的口径是「round 范围向前扩展、包含 user 之前的 hook」，
        # 这里对齐：先按真实 user 定出各轮次号，再把紧邻真实 user 之前的
        # 连续 hook 拉进同一个轮次。
        # SessionStart 属会话级（不归任何轮），只越过、不修正。
        turn_of: List[int] = [turn_start] * len(messages)
        real_user_pos: List[int] = []
        for i, msg in enumerate(messages):
            if is_real_user_message(msg):
                turn += 1
                real_user_pos.append(i)
                turn_of[i] = turn
            elif msg.get("_hook_event") == "SessionStart":
                # 会话级上下文，不纳入任何轮（对齐主程序 get_user_round_ranges：
                # 「SessionStart 视为会话级上下文，不纳入任何 round 范围」）。
                # 归 0 = 不画轮次徽章、不参与 Turn 筛选，与 SYSTEM 行同级。
                turn_of[i] = 0
            else:
                turn_of[i] = turn
        for i in real_user_pos:
            t = turn_of[i]
            j = i - 1
            while j >= 0:
                prev = messages[j]
                if is_real_user_message(prev):
                    break  # 不越过上一个真实 user
                ev = prev.get("_hook_event")
                if not ev:
                    break  # 非 hook 非 user（assistant / tool）→ 不属本轮前置
                if ev != "SessionStart":
                    turn_of[j] = t
                # SessionStart 保持 0（会话级），只越过、不改写
                j -= 1
        # ⚠️ 时间戳解析是投影头号热点（profile：strptime 占 _project_messages
        # 的 61%）。两条优化：
        #   ① ``ts_ms`` 存在时**不要**去解析秒级 ``timestamp`` 串 —— 解析结果
        #      立刻被覆盖，纯浪费（现代消息全带 ts_ms）。
        #   ② 只有 ts_ms 缺失（ts_ms 字段上线前落盘的历史会话）才回退解析，
        #      且按字符串记忆化：秒级串在长会话里大量重复。
        ts_list: List[float] = []
        for m in messages:
            ms = _epoch_from_ts_ms(m.get("ts_ms"))
            ts_list.append(ms if ms is not None else (self._parse_timestamp(m.get("timestamp")) or 0.0))

        for i, msg in enumerate(messages):
            kind = infer_message_kind(msg)
            label = message_label(msg)
            raw_text = content_to_text(msg.get("content"))
            start = ts_list[i]
            # 消息写入本身是瞬时事件：默认 end=0（时长 0）。
            # ⚠️ 不能用「下一条时刻 − 本条时刻」当存续间隔 —— 用户隔 1 小时
            # 再问下一条，上一条消息就会显示 1 小时时长（闲置时间被算成时长）。
            # 真实时长只来自 TOOL/ASSISTANT 的实时 timing 回填（毫秒级）。
            end = 0.0

            meta: Dict[str, Any] = {}
            is_error = False
            # message_extras 懒读钩子：仅 ASSISTANT 分支按需挂上。
            rec_loader = None

            if kind == EntryKind.ASSISTANT:
                # 真实 token 用量优先：worker 会把 API 响应的 usage 落成
                # msg["token_usage"] = {"input","output","total"}（chat_worker）。
                # ⚠️ 口径：input = prompt_tokens = 本次请求的**完整上下文**
                # （系统提示 + 全部历史 + 本轮提问），total 随会话增长且包含
                # 之前所有轮次 → 不能当「本条回复占用」显示（每条都像总量）。
                # Tokens 列用 output（completion_tokens = 本次回复实际输出），
                # 与无 usage 时的文本估算口径一致（都是本条内容）；
                # output 缺失 / 为 0（estimated 兜底）时回退文本估算。
                usage = msg.get("token_usage")
                if isinstance(usage, dict):
                    output = usage.get("output")
                    if isinstance(output, (int, float)) and output > 0:
                        meta["tokens"] = int(output)
                        meta["tokens_exact"] = not usage.get("estimated", False)
                # 思维链（DeepSeek V4 / GLM-5 thinking mode）：worker 落盘在
                # msg["reasoning_content"]，详情面板靠它出 Thinking tab；
                # 分段耗时的 reasoning 阶段在 meta["phases"]（worker 落盘）。
                reasoning = msg.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning.strip():
                    meta["reasoning"] = reasoning
                elif isinstance(msg.get("_x_idx"), int) and session_id:
                    # 轻量消息：reasoning 已剥离进 extras → 挂懒读钩子
                    rec_loader = self._make_reasoning_loader(session_id, msg["_x_idx"])

            if kind == EntryKind.TOOL:
                tool_call_id = msg.get("tool_call_id") or ""
                meta["tool_call_id"] = tool_call_id
                # 分阶段耗时（perm=权限含弹窗等待 / exec=执行 / other / total）
                phases = msg.get("trace_phases")
                if isinstance(phases, dict) and phases:
                    meta["phases"] = dict(phases)
                ptc_trace = msg.get("ptc_trace")
                if isinstance(ptc_trace, dict):
                    meta["ptc_trace"] = ptc_trace
                t = self._timing.get(tool_call_id)
                args_text = ""
                if t:
                    # 实时信号给的精确起止优先
                    if t.get("start"):
                        start = t["start"]
                    if t.get("end"):
                        end = t["end"]
                    is_error = not t.get("success", True)
                    meta["name"] = t.get("name") or label
                    args_text = t.get("args") or ""
                    if t.get("result"):
                        meta["result"] = t["result"]
                else:
                    is_error = not self._result_success(msg)
                    meta["name"] = msg.get("name") or msg.get("tool_name") or "tool"
                if end <= 0 and isinstance(phases, dict) and phases:
                    # 没有实时 end（重新加载会话 / 历史消息）→ 用持久化的总耗时
                    # 反推起止：ts_ms = 结果返回时刻，起点 = 它 − total。
                    total = phases.get("total")
                    if isinstance(total, (int, float)) and total > 0 and start > 0:
                        end = start
                        start = start - total / 1000.0
                fn = calls.get(tool_call_id, {})
                if label == "tool" and fn.get("name"):
                    label = meta["name"] = fn["name"]
                args_obj = msg.get("arguments")
                if args_obj is None:
                    args_obj = fn.get("arguments")
                if args_obj is not None:
                    args_text = _dump_arguments(args_obj)
                if args_text:
                    meta["arguments"] = args_text
                # Response 与字段树对齐会话实际保存的结果。实时完整结果仅用于临时行。
                meta["result"] = raw_text
                preview = self._tool_preview(meta.get("arguments") or "", raw_text)

            elif kind == EntryKind.ASSISTANT:
                if msg.get("tool_calls"):
                    meta["has_tool_calls"] = True
                # 模型名（worker 落盘在 msg["model_name"]，历史消息同样带）→
                # 统计页「模型」行。历史会话里 provider 配置可能已换，只有
                # 消息级快照才反映当时真正用的模型。
                msg_model = msg.get("model_name")
                if msg_model:
                    meta["model"] = str(msg_model)
                # ① 优先用 worker 落盘的真实耗时（elapsed_ms，毫秒）。
                #    这样**重新加载会话后耗时依然在**——实时信号测出来的
                #    值只存在于内存，重启即丢。
                #    ⚠️ ts_ms 是「响应完成」时刻（消息写入时打点），
                #    所以起点 = 完成时刻 − 耗时，终点 = 完成时刻。
                llm_ms = msg.get("elapsed_ms")
                if isinstance(llm_ms, (int, float)) and llm_ms > 0:
                    meta["elapsed_ms"] = float(llm_ms)
                    if start > 0:
                        end = start
                        start = start - llm_ms / 1000.0
                # 首 token 延迟（毫秒，chat_worker 落盘）：统计页算生成时长/吞吐量
                ttft_ms = msg.get("ttft_ms")
                if isinstance(ttft_ms, (int, float)) and ttft_ms > 0:
                    meta["ttft_ms"] = float(ttft_ms)
                # ⚠️ 不再用实时流配对兜底：stream_started/stream_finished 是
                # **整个 worker 线程**级别的（executor.py 在 worker.start() 后
                # 只发一次），一轮含多次工具迭代时只有一对 start/end。按序号
                # 配对会把「整轮总时长」套到单条 assistant 上，实测出现过
                # 7m41s 的巨型条带覆盖半条时间线、列表里却找不到对应记录。
                # 没有 elapsed_ms 的历史消息宁可无耗时（— / span 语义），
                # 也不展示必然错误的值。_streams 仍保留给 tail 防重入用。
                remember_calls(msg)
                preview = preview_text(raw_text, 140) if raw_text.strip() else ""
                if not preview and msg.get("tool_calls"):
                    names = []
                    try:
                        for tc in msg["tool_calls"]:
                            n = (tc.get("function") or {}).get("name") or ""
                            if n:
                                names.append(n)
                    except Exception:
                        pass
                    preview = "→ 调用工具: " + ", ".join(names) if names else "→ 工具调用"
                if not preview:
                    preview = "（空）"
            else:
                preview = preview_text(raw_text, 140)

            # 轮次号取预计算结果（前置 hook 已归入其后的 user 那一轮）
            rec_turn = turn_of[i] if i < len(turn_of) else turn
            # 原始消息索引（绝对序号）：消息级「从这里分支」按它截断，
            # 与 source 文案同源，避免 UI 侧再反解 messages[i]。
            meta["msg_index"] = start_index + i
            if is_real_user_message(msg):
                meta["turn_start"] = True
            elif i < len(turn_of) and rec_turn > 0 and rec_turn != (turn_of[i - 1] if i > 0 else turn_start):
                # 本轮的首条前置 hook 也标 turn_start：徽章/分组线落在轮次真正
                # 开始的位置（视觉上「这一轮从这里起」），与主程序 round 起点一致。
                meta["turn_start"] = True

            # token 占用（列表 Tokens 列）：优先用 worker 落盘的真实 usage，
            # 没有才按字符估算并逐条缓存（key = 消息序号 + 文本长度）
            # ⚠️ 缓存键与 source 文案都必须用**绝对序号**：增量投影传切片，
            # 局部 i 从 0 重数会和前缀消息撞键（不同内容同长度同键）。
            if not meta.get("tokens"):
                token_text = raw_text
                if kind == EntryKind.ASSISTANT:
                    token_text += meta.get("reasoning", "")
                    if msg.get("tool_calls"):
                        token_text += _dump_arguments(msg["tool_calls"])
                meta["tokens"] = self._tokens_for(start_index + i, token_text)

            records.append(
                TraceRecord(
                    kind=kind,
                    label=label,
                    preview=preview,
                    raw=raw_text,
                    source=message_source(start_index + i, label),
                    start_ts=start,
                    end_ts=end,
                    is_pending=False,
                    is_error=is_error,
                    turn_no=rec_turn,
                    meta=meta,
                    reasoning_loader=rec_loader,
                    message=deepcopy(msg),
                )
            )

        # 合成 SYSTEM 条目：DriFox 的系统提示词不在 session.messages 里
        # （引擎构建请求时由 context_builder 动态拼装），只存在
        # session.system_prompt 属性上 → 不合成的话轨迹里永远看不到。
        # ⚠️ 条件只看「有没有消息」而不是「有没有 system_prompt」：SYSTEM 行是
        # 详情面板 System Prompt / Tools Schema 的唯一入口，会话即使没设系统
        # 提示词也应能查看当前挂载的工具 schema。
        # ⚠️ 增量投影的尾部片必须关掉（synthesize_system=False），否则会把
        # SYSTEM 行插到列表正中间。
        if synthesize_system and records and not any(r.kind == EntryKind.SYSTEM for r in records):
            head_ts = records[0].start_ts if records else 0.0
            records.insert(
                0,
                TraceRecord(
                    kind=EntryKind.SYSTEM,
                    label="System Prompt",
                    preview=preview_text(system_prompt, 140) if system_prompt else "（无系统提示词 · 可查看 Tools Schema）",
                    raw=system_prompt,
                    source="session.system_prompt",
                    start_ts=head_ts,
                    end_ts=head_ts,
                    turn_no=0,
                ),
            )
        # ⚠️ 必须在 SYSTEM 合成**之后**再算占用终点：SYSTEM 插在最前面，
        # 它会成为原第一条的「下一条」，直接影响第一条的 span。
        self._fill_span_ends(records)
        if synthesize_system and session_id:
            self._backfill_offloaded_tool_args(records, session_id)
        return records

    def _backfill_offloaded_tool_args(self, records: List[TraceRecord], session_id: str) -> None:
        """把 message_extras 中被剥离的 TOOL ``arguments`` / ``diff`` 懒读补到 meta。

        批量读取 (每批 <= 200 条), 按 ``session_id`` 缓存在 ``TraceRecord.meta`` 里随对象
        复用，不会每次 _sync 都去查 SQLite；查不到的只标一次不再反复重试。
        验证缓存归属：调用 ``caps["session.read"]`` 必须用 ``session_id`` 精确取目标会话，
        取不到对应 session 时宁可停滞也不查 errors。
        """
        missing = []
        for rec in records:
            if rec.kind != EntryKind.TOOL or rec.meta.get("arguments"):
                continue
            msg = rec.message or {}
            x_idx = msg.get("_x_idx")
            if isinstance(x_idx, int) and rec.meta.get("_extras_args_probed") != x_idx:
                missing.append((rec, x_idx))
        if not missing or self._caps is None:
            return
        try:
            if "session.read" not in self._caps:
                return
            read_fn = self._caps["session.read"]
        except Exception:
            return
        extras_loader = None
        try:
            try:
                snap = read_fn(session_id=session_id)
            except TypeError:
                try:
                    snap = read_fn()
                except TypeError:
                    snap = None
            if isinstance(snap, dict) and snap and (not snap.get("session_id") or snap.get("session_id") == session_id):
                cand = snap.get("extras")
                if callable(cand):
                    extras_loader = cand
        except Exception:
            extras_loader = None

        patched_rows: Dict[int, Dict[str, Any]] = {}
        if extras_loader is not None:
            for start in range(0, len(missing), 200):
                batch = missing[start : start + 200]
                try:
                    loaded = extras_loader([idx for _, idx in batch])
                    if isinstance(loaded, dict):
                        patched_rows.update(loaded)
                except Exception:
                    pass
        # patched_rows 的 key 类型可能是 int 或 str，统一映射
        by_int = {}
        for k, v in (patched_rows or {}).items():
            try:
                by_int[int(k)] = v
            except Exception:
                continue
        changed = False
        for rec, x_idx in missing:
            rec.meta["_extras_args_probed"] = x_idx
            row = by_int.get(x_idx) or {}
            args_val = row.get("arguments") if isinstance(row, dict) else None
            if args_val is not None and (not isinstance(args_val, str) or args_val.strip()):
                args_text = _dump_arguments(args_val)
                if args_text:
                    rec.meta["arguments"] = args_text
                    rec.preview = self._tool_preview(args_text, rec.raw)

    @staticmethod
    def _fill_span_ends(records: List[TraceRecord], start_index: int = 0) -> None:
        """给**没有真实耗时**的条目补占用终点 → 时间线连贯。

        Args:
            start_index: 从该下标开始重算（增量投影只重算「最后一条前缀记录
                + 新尾部」，更早的前缀记录已被算过且不受尾部影响，原地跳过）。

        规则（写 ``meta["span_end"]`` / ``meta["span_capped"]``）：
        - 有真实耗时（TOOL/ASSISTANT 由实时信号回填）→ 用 end_ts，不动；
        - 否则占用 = 到下一条起点的间隔，封顶 ``GAP_CAP_S``（用户思考很久不该
          把条带拉爆），封顶时打 ``span_capped`` 标记 → UI 显示 ``≥3.00 s``；
        - ⚠️ 间隔为 0（**同秒注入**，消息时间戳只有秒级精度）就是瞬时事件，
          span = 0。早期版本保底 80ms，结果时长列只剩「80ms / 3s」两个怪值。
        """
        for i in range(start_index, len(records)):
            rec = records[i]
            if rec.start_ts <= 0:
                continue
            if rec.end_ts > rec.start_ts:
                rec.meta["span_end"] = rec.end_ts
                rec.meta.pop("span_capped", None)
                continue
            nxt = records[i + 1] if i + 1 < len(records) else None
            gap = 0.0
            if nxt is not None and nxt.start_ts > rec.start_ts:
                gap = min(nxt.start_ts - rec.start_ts, GAP_CAP_S)
            rec.meta["span_end"] = rec.start_ts + max(gap, MIN_SPAN_S)
            if gap >= GAP_CAP_S:
                rec.meta["span_capped"] = True
            else:
                rec.meta.pop("span_capped", None)

    def _tokens_for(self, msg_index: int, text: str) -> int:
        """带缓存的 token 估算。

        tiktoken 编码不算便宜，而 ``_sync`` 会随 hook 高频触发 → 必须缓存。
        key 用消息序号和文本哈希，区分同长度改写。
        """
        if not text:
            return 0
        key = (msg_index, hash(text))
        hit = self._token_cache.get(key)
        if hit is not None:
            return hit
        value = estimate_tokens_text(text)
        if len(self._token_cache) > 4000:  # 防止长会话无限增长
            self._token_cache.clear()
        self._token_cache[key] = value
        return value

    @staticmethod
    def _result_success(result: Any) -> bool:
        """从工具结果里判定成功与否。

        引擎回调给的 ``result`` 形态不固定（dict / 带 success 属性的对象 /
        纯文本），只能逐个探测；探测不到就当成功（宁可不标红，也不误报）。
        """
        if isinstance(result, dict):
            for key in ("success", "ok", "is_error"):
                if key in result:
                    v = result[key]
                    return (not bool(v)) if key == "is_error" else bool(v)
            if result.get("error"):
                return False
            return True
        for attr in ("success", "ok"):
            v = getattr(result, attr, None)
            if isinstance(v, bool):
                return v
        err = getattr(result, "error", None)
        return not bool(err)

    @staticmethod
    def _tool_preview(args_text: str, raw_text: str) -> str:
        """TOOL 行预览：优先**主参数摘要**，其次整段参数，最后结果首行。

        ⚠️ 不能直接甩 ``{"command": "cd /d ...``：参数名是固定字面量，占掉
        一行里前十几个字符，真正要看的命令 / 路径反而被截断线吃掉。
        ``tool_arg_summary`` 抽到主参数后这里退化为「挑可读的那部分」。
        """
        if args_text:
            summary = tool_arg_summary("", args_text, 140)
            return summary or truncate(args_text.replace("\n", " "), 140)
        return truncate(raw_text, 140)

    @staticmethod
    def _parse_timestamp(s: Any) -> Optional[float]:
        """把 'YYYY-MM-DD HH:MM:SS[.f]' 解析为 epoch，失败返回 None。

        ⚠️ 必须**记忆化**：``strptime`` 单次 ≈15µs 且内部走 locale 查询
        （profile 实测占投影 61%），而秒级 ``timestamp`` 串在长会话里**高度
        重复**（同秒注入的多条消息共用一个串）。缓存上限防极端场景膨胀。
        """
        if not s or not isinstance(s, str):
            return None
        hit = _TS_CACHE.get(s)
        if hit is not None:
            return hit
        import datetime as _dt

        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                value = _dt.datetime.strptime(s, fmt).timestamp()
            except ValueError:
                continue
            if len(_TS_CACHE) > 4096:  # 防止异常会话无限增长
                _TS_CACHE.clear()
            _TS_CACHE[s] = value
            return value
        return None

    # ──────────────────── 实时信号 → timing 表 / tail ────────────────────

    def _on_tool_call_started(self, tool_call_id: str, tool_name: str, arguments: Dict[str, Any]) -> None:
        """工具开始 —— 同一个 tool_call_id 会来**两次**（见下方 ⚠️）。

        ⚠️ worker 在流式参数**还没接收完**时就先发一次预览，arguments 是占位
        字典 ``{"_status": "loading"}``（chat_worker.py:3452），真实参数在
        ``_execute_tools_*`` 里解析完整后再发一次。旧代码用
        ``if tool_call_id in self._timing: return`` 直接挡掉第二次 → 所有工具的
        入参永远显示成 ``{"_status": "loading"}``，且计时起点早于真实执行。
        """
        self._on_messages_updated()
        if not tool_call_id:
            return

        placeholder = _is_placeholder_args(arguments)
        args_text = _dump_arguments(arguments)

        self._changed_tools.add(tool_call_id)
        existing = self._timing.get(tool_call_id)
        if existing is not None:
            # 第二次到达：参数已解析完整 → 覆盖占位并重起计时（真实执行起点）
            if not placeholder:
                existing["args"] = args_text
                existing["start"] = time.time()
                existing.pop("args_placeholder", None)
                self._update_tail_args(tool_call_id, args_text)
            return

        self._timing[tool_call_id] = {
            "start": time.time(),
            "end": 0.0,
            "success": True,
            "name": tool_name or "tool",
            "args": args_text,
            "result": "",
        }
        if placeholder:
            self._timing[tool_call_id]["args_placeholder"] = True
        self._append_tail(
            TraceRecord(
                kind=EntryKind.TOOL,
                label=tool_name or "tool",
                preview=_pending_preview(args_text, placeholder),
                raw=args_text,
                source=f"tool · {tool_name}",
                start_ts=time.time(),
                is_pending=True,
                meta={
                    "tool_call_id": tool_call_id,
                    **({"args_placeholder": True} if placeholder else {}),
                },
            )
        )

    def _update_tail_args(self, tool_call_id: str, args_text: str) -> None:
        """真实参数到达后，同步刷新 in-flight 尾巴上那条记录（就地改，不重建列表）。"""
        for rec in self._tail:
            if rec.meta.get("tool_call_id") != tool_call_id:
                continue
            rec.meta.pop("args_placeholder", None)
            rec.raw = args_text
            rec.preview = _pending_preview(args_text, False)
            break
        self._set_tail(self._tail)

    def _on_tool_result_received(self, tool_call_id: str, name: str, arguments: Any, result: Any) -> None:
        """工具结果回调 —— 签名与引擎侧一致 ``(id, name, arguments, result)``。

        ⚠️ 旧签名是 ``(id, name, result, success)``，与 backend 实际 emit 的参数
        对不上（第 3 位是 arguments、第 4 位是 result 对象），success 只能自己
        从 result 里探测（:meth:`_result_success`）。
        """
        success = self._result_success(result)
        self._changed_tools.add(tool_call_id)
        now = time.time()
        t = self._timing.get(tool_call_id)
        if t is not None:
            t["end"] = now
            t["success"] = success
            t["result"] = content_to_text(result)
            # 结果回调带的 arguments 是解析后的真实值，可用来补齐；占位字典跳过
            if arguments and not _is_placeholder_args(arguments):
                text = _dump_arguments(arguments)
                if text and not t.get("args"):
                    t["args"] = text
        # ⚠️ 落盘消息通常在 result 回调**之后**才写入。旧实现此刻直接删尾巴，
        # 而投影里也还没有正式记录 → 该工具条从列表凭空消失，直到下一个信号
        # （下一次 tool_result_received / 整轮 stream_finished）才补回来，
        # 用户感知就是「记录刷新延迟」。
        # 正确做法：把这条尾巴**就地收尾**（停表、清 pending、标状态）并保留，
        # 由 _sync 在正式记录落盘后按 tool_call_id 撤掉临时行。
        self._finish_tool_tail(tool_call_id, success=success, result_text=content_to_text(result), now=now)
        if t is None:
            # 结果先于 started 到达的兜底：直接记 timing 并同步
            self._timing[tool_call_id or f"anon-{time.time()}"] = {
                "start": 0.0,
                "end": time.time(),
                "success": success,
                "name": name or "tool",
                "args": "",
                "result": content_to_text(result),
            }
        self._sync()

    def _finish_tool_tail(self, tool_call_id: str, success: bool, result_text: str, now: float) -> None:
        """把指定工具的 in-flight 尾巴就地收尾（不删除，等正式记录落盘后由 _sync 撤）。"""
        if not self._tail:
            return
        changed = False
        for rec in self._tail:
            if rec.kind != EntryKind.TOOL or rec.meta.get("tool_call_id") != tool_call_id:
                continue
            if not rec.is_pending:
                continue
            rec.is_pending = False
            rec.is_error = not success
            rec.end_ts = now
            rec.meta.pop("args_placeholder", None)
            if result_text:
                rec.meta["result"] = result_text
            changed = True
        if changed:
            self._set_tail(self._tail)

    def _on_error_occurred(self, message: str = "") -> None:
        """引擎/模型报错 → **in-flight 尾巴必须立刻收尾**。

        ⚠️ 报错路径**不发** ``stream_finished``（chat_worker 只 emit
        ``error_occurred``），主程序 ``_on_engine_error`` 也不走
        ``_on_messages_updated``（注释明确写了）。缺了这条兜底，出错那一轮的
        「正在生成…」尾巴会永远 ``is_pending=True`` —— UI 心跳每秒重绘、
        ``duration_ms`` 按 ``time.time() - start`` 一直涨，表现为
        **模型报错后计时还在继续跑**。

        处理策略：保留这条记录（用户要看是哪一步挂的）但**停止计时** ——
        ``is_pending=False`` 后 ``duration_ms`` 走「固定 end - start」分支；
        打上 ``terminal_error`` 标记，等落盘记录到位或下一轮流开始时再清掉。
        """
        now = time.time()
        for s in self._streams:
            if not s.get("end"):
                s["end"] = now
        if not self._tail:
            return
        for rec in self._tail:
            if not rec.is_pending:
                continue
            rec.is_pending = False
            rec.is_error = True
            rec.end_ts = now
            rec.meta["terminal_error"] = True
            text = str(message or "").strip()
            if text:
                rec.meta["error"] = text
                rec.preview = truncate(text, 140)
        self._set_tail(self._tail)
        # 报错后立即把已写入 session.messages 的部分回复投影出来（错误尾巴让位）
        self._on_messages_updated()

    def _on_stream_started(self) -> None:
        # 新一轮开始：清掉上一轮遗留的终止态尾巴（报错行不再有意义）
        if any(r.meta.get("terminal_error") for r in self._tail):
            self._set_tail([r for r in self._tail if not r.meta.get("terminal_error")])
        # 🛡️ 幂等：已存在未闭合流 / pending assistant 尾巴时不重复登记。
        # 背景：stream_started 历史上被双发（executor + engine 各一次），
        # 重入会产生 2 条「正在生成」尾巴（时长一模一样、永久走动）。
        if any(not s.get("end") for s in self._streams):
            return
        self._stream_base = sum(r.kind == EntryKind.ASSISTANT for r in self._records)
        self._streams = [{"start": time.time(), "end": 0.0}]
        now = time.time()
        self._append_tail(
            TraceRecord(
                kind=EntryKind.ASSISTANT,
                label="Assistant",
                preview="正在生成…",
                raw="",
                source="stream",
                start_ts=now,
                is_pending=True,
            )
        )
        # PreSend 写入的 user / PreUserMessage hooks 不会有落盘消息事件：
        # 流一开始即做一次增量同步（_KEEP_TAIL 增量，O(尾部)），保证用户提问立即入列。
        self._on_messages_updated()
        self._last_poll_version = self._session_version_stamp()

    # 流式期间顺带校准 session.messages 的最小间隔（秒）：增量投影只重投影尾部
    # _KEEP_TAIL 条，很轻；5 秒足够让周期 partial 落盘 / 后台插入消息及时显现。
    _LIVE_SYNC_MIN_GAP_S = 5.0

    def _on_stream_chunk(self, piece: str) -> None:
        if not self._streams or self._streams[-1].get("end"):
            self._on_stream_started()
        rec = next((r for r in self._tail if r.kind == EntryKind.ASSISTANT and r.is_pending), None)
        if rec is None:
            rec = TraceRecord(
                EntryKind.ASSISTANT, "Assistant", "", "", source="stream",
                start_ts=time.time(), is_pending=True,
            )
            self._append_tail(rec)
        if piece:
            recent = rec.meta.get("live_preview", "")
            rec.preview = (recent + piece[-140:])[-140:]
            rec.meta["live_preview"] = rec.preview
            self.previewChanged.emit()
        # 流 chunk 高频到达：仅间隔窗口到期时顺带把晚到的消息同步进稳定列表
        # （否则首条回复整轮结束前 messages_updated 才发一次，纯的时间戳与耗时落后太多）。
        now = time.monotonic()
        last_live = getattr(self, "_last_live_sync_mono", 0.0)
        if last_live == 0.0 or now - last_live >= self._LIVE_SYNC_MIN_GAP_S:
            self._last_live_sync_mono = now
            self._on_messages_updated()

    def _on_stream_finished(self, _payload: str = "") -> None:
        """流结束 —— 信号是 ``pyqtSignal(str)``（结束原因/文本），不是 dict。"""
        now = time.time()
        # 闭合**所有**未闭合流：一次 finished 对应一次流会话，重入/双发留下的
        # end=0 僵尸流会被投影配对命中 → 记录时长为负/无限走动。
        for s in self._streams:
            if not s.get("end"):
                s["end"] = now
        self._set_tail([r for r in self._tail if not (r.kind == EntryKind.ASSISTANT and r.is_pending)])
        self._sync()
        self._last_poll_version = self._session_version_stamp()

    def _append_tail(self, rec: TraceRecord) -> None:
        self._set_tail(self._tail + [rec])


def _is_placeholder_args(arguments: Any) -> bool:
    """是否「参数还没接收完」的占位字典。

    worker 在流式阶段会先发两类占位（chat_worker.py）：
    - ``{"_status": "loading"}`` / ``{"_status": "loading", "_args_len": N}`` —— 接收中
    - ``{"_raw_args": "...", "_status": "parse_failed"}`` —— 解析失败，但带原始截断
    两者都**不是真实入参**，不能直接展示在 Request 面板里。
    """
    return isinstance(arguments, dict) and "_status" in arguments


def _dump_arguments(arguments: Any) -> str:
    """参数序列化成可展示文本；占位字典只保留有信息量的 ``_raw_args``。"""
    if arguments is None:
        return ""
    if _is_placeholder_args(arguments):
        raw = arguments.get("_raw_args")
        return str(raw) if raw else ""
    try:
        return json.dumps(arguments, ensure_ascii=False) if not isinstance(arguments, str) else arguments
    except Exception:
        return str(arguments)


def _pending_preview(args_text: str, placeholder: bool) -> str:
    """in-flight 行的预览文案（与正式行同口径：优先主参数摘要）。"""
    if args_text:
        return tool_arg_summary("", args_text, 140) or truncate(args_text.replace("\n", " "), 140)
    return "（正在接收参数…）" if placeholder else "（调用中…）"


def _epoch_from_ts_ms(value: Any) -> Optional[float]:
    """毫秒时间戳 → epoch 秒；非法/缺失返回 None。

    ``timestamp`` 字段只有秒级精度，同秒注入的多条消息排不出先后，所以主程序
    额外写了毫秒级 ``ts_ms``。这里兼容秒级误写（值 < 1e11 当秒处理）。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    return float(value) / 1000.0 if value > 1e11 else float(value)


class TraceCollectorHub(QObject):
    """per-window 常驻采集器管理（轨迹卡单实例持有）。

    每个对话标签页的 backend 各挂一个 :class:`TraceCollector`，**后台持续
    收集**（不展示的标签页也在记 timing）→ 切换标签页时精确耗时数据不丢。
    """

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._collectors: Dict[str, TraceCollector] = {}

    def collector_for(self, main_widget: Any, capabilities: Any = None) -> Optional[TraceCollector]:
        """取（或创建）绑定该窗口的 collector；窗口/ backend 未就绪返回 None。

        capabilities: 该插件的能力池（可选）。给出时 collector 经 stream.subscribe
        订阅信号，不再直连 backend。
        """
        if main_widget is None:
            return None
        wid = getattr(main_widget, "_window_id", "") or ""
        if not wid:
            return None
        backend = getattr(main_widget, "backend", None)
        if backend is None:
            logger.debug("[agent_trace] hub: backend 未就绪，延迟建 collector")
            return None
        c = self._collectors.get(wid)
        if c is None:
            c = TraceCollector(self)
            c.attach(backend, main_widget, capabilities)
            self._collectors[wid] = c
            logger.debug(f"[agent_trace] hub: 为窗口 {wid[:8]} 创建 collector")
        elif c._bound_backend is not backend:
            # 同窗口 backend 被替换 → 重挂
            c.detach()
            c.attach(backend, main_widget, capabilities)
        elif type(c) is not TraceCollector or c.__class__.__module__ != __name__:
            # 插件热重载后共享 hub 里保存的是旧模块代创建的 TraceCollector：
            # 保留原 QObject 实例与所有外部已连接的 Qt 信号不变，把新类上的普通函数
            # 绑定到旧实例上（property 不实例化、静态绑定覆盖），让旧实例立即运行新代码。
            import types as _types

            # 常驻对象可能来自尚未记录投影条数和工具变更的旧版。
            c._proj_count = 0
            c._changed_tools = set()
            for mname, member in vars(TraceCollector).items():
                if isinstance(member, (pyqtSignal, property, staticmethod, classmethod)):
                    continue
                if inspect.isfunction(member):
                    try:
                        setattr(c, mname, _types.MethodType(member, c))
                    except Exception:
                        pass
            try:
                c.detach()
            except Exception:
                pass
            c.attach(backend, main_widget, capabilities)
        return c

    def get(self, window_id: str) -> Optional[TraceCollector]:
        return self._collectors.get(window_id)

    def cleanup_closed(self, active_window_ids: Optional[set] = None) -> None:
        """清理已关闭窗口的 collector（切标签页时顺手调用）。"""
        for wid in list(self._collectors.keys()):
            c = self._collectors[wid]
            mw = c.bound_main_widget
            gone = mw is None
            if mw is not None:
                try:
                    mw.windowHandle()  # C++ 已析构时抛 RuntimeError
                except RuntimeError:
                    gone = True
                except Exception:
                    pass
            if not gone and active_window_ids is not None:
                gone = wid not in active_window_ids
            if gone:
                try:
                    c.detach()
                except RuntimeError:
                    pass
                c.deleteLater()
                del self._collectors[wid]
                logger.debug(f"[agent_trace] hub: 清理窗口 {wid[:8]} 的 collector")

    def dispose(self) -> None:
        """销毁全部 collector（卡片析构时调用）。"""
        self.cleanup_closed(active_window_ids=set())


# ──────────────────── 进程级常驻 hub（跨热重载与卡片重建共享） ────────────────────


def get_process_shared_hub() -> "TraceCollectorHub":
    """返回全进程唯一的 TraceCollectorHub（挂在 QCoreApplication 上）。

    卡片 widget 可能因切页/热重载销毁重建，footer 也会在新模块上下文里运行：
    二者都必须共享同一组 collector，避免一个后台漏记而另一个在重投影。
    """
    from PyQt5.QtCore import QCoreApplication

    app = QCoreApplication.instance()
    if app is None:
        return TraceCollectorHub(None)
    hub = getattr(app, "_agent_trace_shared_hub_v2", None)
    if hub is None:
        hub = TraceCollectorHub(app)
        setattr(app, "_agent_trace_shared_hub_v2", hub)
    return hub
