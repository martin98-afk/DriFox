"""提前预测用户下一句话：完成即备好、后台会话预生成、切走也能落缓存。"""

import hashlib
import json
import threading
import time
from collections import OrderedDict
from typing import NamedTuple, Optional

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal

from .history_cache import HistoryCache
from .prediction import PROMPT, SYSTEM, conversation, draft_conversation, prediction

_PLUGIN = "system-follow-up"
_CACHE_SIZE = 64
_CATCH_UP_MS = 650
# 流式正文/工具停顿进入收尾窗口时提前预测；结果只在回合平息后展示。
_QUIET_PREFETCH_MS = 1800
_TOOL_PREFETCH_MS = 2600
_SHOW_RETRY_MS = 120
_SHOW_RETRY_LIMIT = 35
_MIN_PREFETCH_CHARS = 24


class _Turn(NamedTuple):
    session_id: str
    model: str
    fingerprint: str


def _turn_key(sid: str, model: str, history: list[dict]) -> _Turn:
    # Python hash 跨进程不稳定。只保存摘要，恢复时重新核对模型与可见对话。
    payload = json.dumps(history, ensure_ascii=False, separators=(",", ":")).encode()
    return _Turn(sid, model, hashlib.blake2b(payload, digest_size=16).hexdigest())


class _EventBridge(QObject):
    """流式/后台回调先入信号，由 Qt 主线程槽串行处理，不在 worker 线程直接摸缓存与输入框。"""

    session_event = pyqtSignal(str, str, str, object)
    chunk = pyqtSignal(str, str)
    tool = pyqtSignal(str, str)


def _pool_for(host=None, *, active=False):
    from drifox_zero.sdk import pool_for

    return pool_for(_PLUGIN, surface="ui", host=host, active=active)


class Controller(QObject):
    ready = pyqtSignal(object, object, str)
    ended = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._closed = False
        self._saved = None
        self._empty_until = {}
        self._deferred = {}
        self.ready.connect(self._on_collected, Qt.QueuedConnection)
        self.ended.connect(self._turn_ended, Qt.QueuedConnection)
        self._bridge = None

        # session_id -> (_Turn | None, str)。空字符串表示无建议或用户已拒绝。
        self._cache = OrderedDict()
        self._prefetch_hits = {}
        self._leases = {}  # (window_id, session_id) -> dict(key, show)
        self._inflight = {}  # _Turn -> dict(cancelled, provisional)
        self._latest_keys = {}  # session_id -> _Turn
        self._run_sids = {}  # session_id -> window_id（正在流式/运行中的会话）
        self._drafts = {}  # session_id -> 已追踪的流式文本
        self._prefetch_timers = {}  # session_id -> QTimer
        self._win_timers = {}  # window_id -> (QTimer, pending dict)
        self._catch_up_window = {}  # window_id -> 当前窗口待 catch_up 的事件（兼容原语义）
        self._show_timers = {}
        self._show_retries = {}
        self._window_subs = {}  # wid -> (close_handle, bridge)

    # ── 生命周期 ──
    def start(self):
        self._closed = False
        self._cache = OrderedDict()
        self._prefetch_hits = {}
        self._inflight = {}
        self._leases = {}
        self._latest_keys = {}
        self._run_sids = {}
        self._drafts = {}
        self._prefetch_timers = {}
        self._win_timers = {}
        self._catch_up_window = {}
        self._show_timers = {}
        self._show_retries = {}
        self._window_subs = {}

        pool = _pool_for()
        self._saved = HistoryCache(self, pool, _CACHE_SIZE)
        for sid, (model, fingerprint, text) in self._saved.entries.items():
            self._cache[sid] = (_Turn(sid, model, fingerprint), text)
        if pool is not None and "ui.events" in pool:
            subscribe = pool["ui.events"]()["subscribe"]
            subscribe("session.reply_ready", self.request)
            subscribe("session_bound", self._schedule)
            subscribe("tab_switched", self._schedule)
            subscribe("session:turn_ended", self.ended.emit)
            subscribe("session_removed", self._removed)
            subscribe("plugin.config.changed", self._config_changed)

        self._bridge = _EventBridge()
        self._bridge.session_event.connect(self._on_backend_session_event, Qt.QueuedConnection)
        self._bridge.chunk.connect(self._on_stream_chunk, Qt.QueuedConnection)
        self._bridge.tool.connect(self._on_tool_signal, Qt.QueuedConnection)
        self._refresh_window_watches()
        # 启动或热重载可能晚于 session_bound，补查已经显示的窗口。
        for wid, win in self._owned_windows().items():
            sid = getattr(win, "_current_session_id", "")
            if sid and sid in self._cache:
                self._schedule({"window_id": wid, "session_id": sid})

    def _config_changed(self, event):
        if self._closed or event.get("plugin_name") != _PLUGIN or event.get("key") != "follow_up_enabled":
            return
        pool = _pool_for()
        if pool is None or pool["plugin.config.read"]("follow_up_enabled", True):
            return
        # 已发出的请求可能稍后返回，关闭后不再展示旧结果或占用 Tab。
        for info in self._inflight.values():
            info["cancelled"].set()
        self._inflight.clear()
        for wid, _sid in list(self._leases):
            self._safe_dismiss_area(self._owned_windows().get(wid))
        self._leases.clear()

    def stop(self):
        self._closed = True
        if self._saved and self._saved.timer.isActive():
            self._saved.flush()
        for info in list(self._inflight.values()):
            info["cancelled"].set()
        self._inflight.clear()

        stopped = set()
        timer_sources = list(self._prefetch_timers.values()) + list(self._show_timers.values())
        for entry in list(self._win_timers.values()):
            timer_sources.append(entry[0] if isinstance(entry, tuple) else entry)
        for timer in timer_sources:
            if id(timer) in stopped:
                continue
            stopped.add(id(timer))
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass
        self._prefetch_timers.clear()
        self._show_timers.clear()
        self._win_timers.clear()
        self._catch_up_window.clear()
        self._show_retries.clear()
        self._drafts.clear()
        self._run_sids.clear()
        self._latest_keys.clear()

        for wid in list(self._deferred):
            self._clear_deferred(wid)
        for wid in list(self._window_subs):
            self._disconnect_window(wid)
        if self._bridge is not None:
            try:
                self._bridge.deleteLater()
            except RuntimeError:
                pass
            self._bridge = None

        self._leases.clear()
        self._prefetch_hits = {}
        for win in self._owned_windows().values():
            self._safe_dismiss_area(win)
        self._cache.clear()
        self._prefetch_hits.clear()

    # ── 窗口与池解析（按 window_id / session_id 严格区分） ──
    def _alive_pool(self):
        try:
            from drifox_zero.sdk import alive_window_instances

            return list(alive_window_instances() or ())
        except Exception as exc:
            logger.debug(f"[{_PLUGIN}] alive_window_instances 异常: {exc}")
            return []

    def _owned_windows(self):
        out = {}
        for w in self._alive_pool():
            try:
                wid = str(getattr(w, "_window_id", "") or "")
                if wid and not getattr(w, "_is_destroyed", False):
                    out[wid] = w
            except RuntimeError:
                continue
        return out

    def _pool(self, window_id: str = ""):
        wid = str(window_id or "")
        win = self._owned_windows().get(wid) if wid else None
        if win is not None:
            pool = _pool_for(win, active=False)
            if pool is not None:
                return pool
        pool = _pool_for(None, active=False)
        if pool is None:
            pool = _pool_for(None, active=True)
        return pool

    def _ui_session_of_window(self, wid: str) -> str:
        # 每个流片段和工具事件都进这里。直接读窗口当前绑定，切换会话后不沿用旧值。
        sid = getattr(self._owned_windows().get(wid), "_current_session_id", None)
        if isinstance(sid, str) and sid:
            return sid
        pool = self._pool(wid)
        if pool is not None and "session.read" in pool:
            try:
                return str((pool["session.read"](identity_only=True) or {}).get("session_id") or "")
            except TypeError:
                return str((pool["session.read"]() or {}).get("session_id") or "")
            except (PermissionError, RuntimeError):
                return ""
        return ""

    def _busy(self, wid, sid):
        for _, pool in self._session_read_candidates(wid):
            try:
                state = pool["session.read"](session_id=sid, runtime_only=True)
            except (TypeError, PermissionError, RuntimeError):
                continue
            if state and state.get("session_id") == sid:
                return bool(state.get("running") or state.get("queued") or (state.get("pending") or {}).get("type"))
        return False

    def _window_for_session(self, sid: str, hint_wid: str = "") -> str:
        sid = str(sid or "")
        hint = str(hint_wid or "")
        owned = self._owned_windows()
        if hint and hint in owned and str(getattr(owned[hint], "_current_session_id", "") or "") == sid:
            return hint
        for wid, win in owned.items():
            if str(getattr(win, "_current_session_id", "") or "") == sid:
                return wid
        return hint

    # ── 提前生成的流式事件订阅 ──
    def _refresh_window_watches(self):
        if self._closed:
            return
        windows = self._owned_windows()
        for wid in list(self._window_subs):
            if wid not in windows:
                self._disconnect_window(wid)
        for wid, win in windows.items():
            self._ensure_window_watches(wid, win)

    def _ensure_window_watches(self, wid: str, win=None):
        wid = str(wid or "")
        if not wid or self._closed:
            return
        windows = self._owned_windows()
        if wid not in windows or wid in self._window_subs:
            return
        win = win or windows[wid]
        pool = _pool_for(win, active=False) or self._pool(wid)
        bridge = self._bridge
        if pool is None or bridge is None or "stream.subscribe" not in pool:
            return
        sub_fn = pool["stream.subscribe"]
        if not callable(sub_fn):
            return

        def on_session_event(sid, name, payload, _wid=wid):
            bridge.session_event.emit(str(sid or ""), str(name or ""), _wid, dict(payload or {}))

        def on_chunk(piece, _wid=wid):
            owner_sid = self._ui_session_of_window(_wid)
            if owner_sid:
                bridge.chunk.emit(owner_sid, piece if isinstance(piece, str) else str(piece or ""))

        def on_tool(kind, _wid=wid):
            owner_sid = self._ui_session_of_window(_wid)
            if owner_sid:
                bridge.tool.emit(owner_sid, kind)

        mappings = {
            "session_event": on_session_event,
            "stream_chunk": on_chunk,
            "tool_call_started": lambda *args: on_tool("started"),
            "tool_result_received": lambda *args: on_tool("finished"),
        }
        try:
            close = sub_fn(mappings)
        except Exception as exc:
            logger.debug(f"[{_PLUGIN}] stream.subscribe 失败: {exc}")
            return
        self._window_subs[wid] = (close, bridge)

    def _disconnect_window(self, wid: str):
        record = self._window_subs.pop(wid, None)
        if not record:
            return
        close, _bridge = record
        fn = getattr(close, "close", None)
        try:
            if callable(fn):
                fn()
            elif callable(close):
                close()
        except Exception:
            pass

    # ── 缓存维护 ──
    def _remember(self, sid, key, text, *, rejected=False):
        if self._closed or not sid:
            return
        self._cache[sid] = (key, text)
        self._cache.move_to_end(sid)
        self._empty_until.pop(sid, None)
        if self._saved:
            if key and (text or rejected):
                self._saved.remember(key, text, self._pool())
            else:
                self._saved.forget(sid)
        if key and not text and not rejected:
            # 模型暂时没有合适的下文。允许日后再次打开时补算，不能与用户 Esc 混为一谈。
            self._empty_until[sid] = time.monotonic() + 120
        if len(self._cache) > _CACHE_SIZE:
            old_sid, _ = self._cache.popitem(last=False)
            self._empty_until.pop(old_sid, None)
            self._latest_keys.pop(old_sid, None)

    def _removed(self, event):
        sid = str((event or {}).get("session_id") or "") if isinstance(event, dict) else ""
        if not sid:
            return
        self._cache.pop(sid, None)
        self._empty_until.pop(sid, None)
        if self._saved:
            self._saved.forget(sid)
        self._prefetch_hits.pop(sid, None)
        self._drafts.pop(sid, None)
        self._run_sids.pop(sid, None)
        self._latest_keys.pop(sid, None)
        self._cancel_prefetch_timer(sid)
        for key in [k for k in self._inflight if k.session_id == sid]:
            self._inflight[key]["cancelled"].set()
            self._inflight.pop(key, None)
        for slot in [s for s in self._leases if s[1] == sid]:
            self._leases.pop(slot, None)

    def _turn_ended(self, event):
        if self._closed or not isinstance(event, dict):
            return
        sid = str(event.get("session_id") or "")
        if not sid:
            return
        if event.get("reason") != "completed" or not event.get("ok"):
            self._cancel_prefetch_timer(sid)
            self._run_sids.pop(sid, None)
            self._drafts.pop(sid, None)
            self._cache.pop(sid, None)
            self._prefetch_hits.pop(sid, None)
            self._remember(sid, None, "")
            # 失败/取消轮次的所有在途预测一并取消以免浪费 token 或在失败后弹出推荐。
            for key in [k for k in self._inflight if k.session_id == sid]:
                self._inflight[key]["cancelled"].set()
                self._inflight.pop(key, None)
            return
        # turn_ended 成功结束：为会话补一份终态缓存（后台会话常常在这里才被看到）。已经在途的同 key 会直接复用。
        wid = str(event.get("window_id") or self._run_sids.get(sid, "")) or self._window_for_session(sid)
        self._run_sids.pop(sid, None)
        self._cancel_prefetch_timer(sid)
        turns = self._final_turns(sid, wid, draft=None)
        self._drafts.pop(sid, None)
        if turns:
            self._ensure_turn_prediction(wid, sid, turns=turns)

    # ── 窗口切换 / 历史浏览调度（每窗口独立定时器，不互相覆盖） ──
    def _schedule(self, event):
        if self._closed or not isinstance(event, dict):
            return
        wid = str(event.get("window_id") or "")
        sid = str(event.get("session_id") or "")
        if not wid:
            self._refresh_window_watches()
            return
        self._ensure_window_watches(wid)
        if wid in self._deferred and sid and self._deferred[wid][0] != sid:
            self._clear_deferred(wid)
        pending = {"window_id": wid, "session_id": sid}
        self._catch_up_window[wid] = pending
        if wid in self._win_timers:
            old, _ = self._win_timers.pop(wid)
            old.stop()
            old.deleteLater()
        delay = 0 if (sid or self._ui_session_of_window(wid)) in self._cache else _CATCH_UP_MS
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda w=wid: self._on_catch_up_timer(w))
        self._win_timers[wid] = (timer, pending)
        timer.start(delay)

    def _on_catch_up_timer(self, wid: str):
        entry = self._win_timers.pop(wid, None)
        pending = (entry[1] if entry else None) or {}
        self._catch_up_window.pop(wid, None)
        if self._closed:
            return
        timer = entry[0] if entry else None
        if timer is not None:
            timer.deleteLater()
        # 等绑定事件重排 catch-up，而不是读取正在切换的会话镜像。
        host = self._owned_windows().get(wid)
        if host is not None and host.__dict__.get("_history_activation_pending"):
            return
        sid = str(pending.get("session_id") or "") or self._ui_session_of_window(wid)
        cur_sid = self._ui_session_of_window(wid)
        if cur_sid and sid and cur_sid != sid:
            sid = cur_sid
        self.request({"window_id": wid, "session_id": sid}, catch_up=True)

    def request(self, event, *, catch_up=False):
        """处理 session.reply_ready 或窗口延迟 reopen / catch_up 触发。"""
        if self._closed or not isinstance(event, dict):
            return
        wid = str(event.get("window_id") or "") if isinstance(event, dict) else ""
        self._ensure_window_watches(wid)
        entry = self._win_timers.pop(wid, None)
        if entry:
            entry[0].stop()
            entry[0].deleteLater()
        self._catch_up_window.pop(wid, None)

        pool = self._pool(wid)
        if pool is None:
            return
        sid = str(event.get("session_id") or "") or self._ui_session_of_window(wid)
        if not sid:
            return

        cur_sid = self._ui_session_of_window(wid)
        if catch_up and cur_sid and cur_sid != sid:
            return

        if catch_up:
            if sid in self._empty_until and self._empty_until[sid] <= time.monotonic():
                self._empty_until.pop(sid, None)
                self._cache.pop(sid, None)
            if sid not in self._cache and not pool["plugin.config.read"]("follow_up_catch_up", True):
                return

        turns = self._final_turns(sid, wid)
        if not turns:
            return
        self._ensure_turn_prediction(
            wid,
            sid,
            turns=turns,
            catch_up=catch_up,
        )

    # ── 历史与轮次构造 ──
    def _session_read_candidates(self, wid: str):
        found = {}
        for cand_wid in dict.fromkeys([wid, ""]):
            pool = self._pool(cand_wid)
            if pool is not None and "session.read" in pool and id(pool) not in found:
                found[id(pool)] = (cand_wid, pool)
        return list(found.values())

    def _read_session_messages(self, sid: str, wid: str):
        for pwid, pool in self._session_read_candidates(wid):
            # 已授权当前窗口的会话读取，优先使用同一会话的本地投影。后台会话仍按 ID 读取。
            win = self._owned_windows().get(pwid)
            if sid and getattr(win, "_current_session_id", None) == sid:
                current = getattr(getattr(win, "session_manager", None), "get_current_session", None)
                session = current() if callable(current) else None
                if getattr(session, "session_id", None) == sid and session.messages:
                    return list(session.messages)
            reader = pool["session.read"]
            attempts = []
            if pwid:
                attempts.append(lambda r=reader, w=pwid, s=sid: r(window_id=w, session_id=s))
            attempts.append(lambda r=reader, s=sid: r(session_id=s))
            attempts.append(lambda r=reader: r())
            for call in attempts:
                try:
                    data = call()
                except TypeError:
                    continue
                except Exception:
                    break
                if isinstance(data, dict) and str(data.get("session_id") or "") == sid:
                    msgs = data.get("messages") or []
                    if msgs:
                        return list(msgs)

        # 内存里还没有这条会话（冷切中/消息已释放）：按 sid 查持久化只读历史。
        for cand_wid in [wid, ""]:
            pool = self._pool(cand_wid)
            if pool is not None and "session.history" in pool:
                try:
                    got = pool["session.history"]["messages"](sid)
                    if got:
                        return list(got)
                except Exception:
                    pass
        return []

    def _final_turns(self, sid: str, wid: str, draft: Optional[str] = None) -> list:
        messages = self._read_session_messages(sid, wid)
        base = conversation(messages)
        if draft is None:
            # 把 draft 情况下未合并的尾部正文留作请求历史兜底。
            if base:
                return base
            buf_draft = self._drafts.get(sid, "")
            return draft_conversation(messages, buf_draft or "") if buf_draft else []
        draft_turns = draft_conversation(messages, draft)
        if draft_turns and draft_turns[-1]["role"] == "assistant":
            # 若会话消息里已经合并出与 draft 末尾一致的回复，两者 key 相同，返回 base 同样效果。
            return draft_turns
        return base

    def _model_name(self, pool) -> str:
        try:
            config = pool["plugin.config.read"] if "plugin.config.read" in pool else None
            return str(config("follow_up_model", "") if callable(config) else "").strip()
        except Exception:
            return ""

    def _draft_guard_blocks_input(self, window_id: str, sid: str) -> bool:
        if not window_id:
            return False
        win = self._owned_windows().get(window_id)
        if win is None or str(getattr(win, "_current_session_id", "") or "") != sid:
            return False
        if getattr(win, "_attachments", None):
            return True
        area = getattr(win, "input_area", None)
        if area is not None:
            try:
                return bool(area.toPlainText().strip())
            except RuntimeError, AttributeError:
                return True
        return False

    def _clear_deferred(self, wid):
        item = self._deferred.pop(wid, None)
        if item:
            item[1].close()

    def _wait_for_empty(self, pool, wid, sid, catch_up):
        # 回复结束前已经有草稿。清空后再读取当时的会话，避免错过唯一一次完成信号。
        if wid in self._deferred or "input.subscribe" not in pool:
            return

        def changed():
            win = self._owned_windows().get(wid)
            if not win or not win.input_area.document().isEmpty():
                return
            self._clear_deferred(wid)
            QTimer.singleShot(0, resume)

        def resume():
            if self._closed or not self._is_session_visible(wid, sid) or sid in self._run_sids:
                return
            if not self._draft_guard_blocks_input(wid, sid):
                self.request({"window_id": wid, "session_id": sid}, catch_up=catch_up)

        self._deferred[wid] = (sid, pool["input.subscribe"](changed=changed))

    def _is_session_visible(self, wid: str, sid: str) -> bool:
        win = self._owned_windows().get(str(wid or ""))
        if win is None:
            return False
        return str(getattr(win, "_current_session_id", "") or "") == sid

    def _ensure_turn_prediction(
        self,
        window_id: str,
        sid: str,
        *,
        turns: list = None,
        draft: Optional[str] = None,
        catch_up: bool = False,
    ):
        if self._closed or not sid:
            return
        if turns is None:
            turns = self._final_turns(sid, window_id, draft=draft)
        if not turns or turns[-1]["role"] != "assistant":
            return

        pool = self._pool(window_id) or self._pool("")
        if pool is None or "model.complete" not in pool or not pool["plugin.config.read"]("follow_up_enabled", True):
            return
        model = self._model_name(pool)
        key = _turn_key(sid, model, turns)

        # 实时终态、后台终态和重新打开会话均以当前轮为准。旧请求不能挡住最新结果。
        if catch_up and sid in self._run_sids:
            win = self._owned_windows().get(window_id)
            if win is None or getattr(win, "_is_streaming", False) or self._busy(window_id, sid):
                return
        self._run_sids.pop(sid, None)
        self._latest_keys[sid] = key
        for old in [k for k in self._inflight if k.session_id == sid and k != key]:
            self._inflight.pop(old)["cancelled"].set()

        cached_pf = self._prefetch_hits.get(sid)
        if cached_pf is not None and cached_pf[0] == key:
            # 提前生成的预取 key 与终态回复的最终 input 完全一致：瞬间转正显示，不再调用模型。
            self._prefetch_hits.pop(sid, None)
            self._remember(sid, key, cached_pf[1])
        prev_key, has_prev, prev_text = self._peek_cache(sid)
        # 取消/失败的轮次明确记为 (None, "")：仅对打开时的补齐(catch_up)保持沉默（实时新回复完成仍会正常预生成）。
        if catch_up and has_prev and prev_key is None:
            return
        if has_prev and prev_key == key and prev_key is not None:
            if prev_text and self._is_session_visible(window_id, sid):
                self._present(window_id, sid, allow_draft=True)
            return

        if key in self._inflight:
            self._inflight[key]["provisional"] = False
            return

        if catch_up and not pool["plugin.config.read"]("follow_up_catch_up", True):
            return
        if self._draft_guard_blocks_input(window_id, sid):
            self._wait_for_empty(pool, window_id, sid, catch_up)
            return

        cancelled = threading.Event()
        self._inflight[key] = {
            "cancelled": cancelled,
            "provisional": False,
        }
        complete = pool["model.complete"]
        try:
            threading.Thread(
                target=self._generate,
                args=(complete, turns, key, cancelled),
                daemon=True,
                name="follow-up",
            ).start()
        except Exception as exc:
            self._inflight.pop(key, None)
            logger.debug(f"[{_PLUGIN}] 预测线程启动失败 {type(exc).__name__}")

    def _peek_cache(self, sid: str):
        entry = self._cache.get(sid)
        if entry is None:
            return None, False, ""
        return entry[0], True, entry[1]

    # ── 后台模型计算与主线程汇总 ──
    def _generate(self, complete, history, key, cancelled):
        raw = ""
        try:
            if not cancelled.is_set():
                raw = complete(
                    PROMPT,
                    history=history,
                    system=SYSTEM,
                    model_query=key.model,
                    session_id=key.session_id,
                    cancelled=cancelled.is_set,
                    retry_transient=True,
                    temperature=0.2,
                    max_tokens=1536,
                    timeout=20,
                )
        except Exception as exc:
            logger.debug(f"[{_PLUGIN}] 跳过推荐 {type(exc).__name__}")
        if not cancelled.is_set():
            self.ready.emit(key, cancelled, raw or "")

    def _on_collected(self, key: _Turn, cancelled, raw: str):
        info = self._inflight.get(key)
        if self._closed or cancelled.is_set() or not info or info["cancelled"] is not cancelled:
            return
        self._inflight.pop(key)
        sid = key.session_id
        text = prediction(raw) if raw else ""
        if not raw:
            logger.debug(f"[{_PLUGIN}] 请求未返回内容 sid={sid[:8]}")
            return
        if not text:
            logger.debug(f"[{_PLUGIN}] 模型未给出可用推荐 sid={sid[:8]}")
        if info["provisional"]:
            # 预取未命中不应阻止完整回复再生成。不同内容的预取绝不覆盖终态。
            if text:
                self._prefetch_hits[sid] = (key, text)
            return
        if self._latest_keys.get(sid) != key:
            return
        self._remember(sid, key, text)
        if text and sid not in self._run_sids:
            for wid in self._owned_windows():
                if self._is_session_visible(wid, sid):
                    self._present(wid, sid, allow_draft=True)

    # ── UI 展示租约 ──
    def _safe_dismiss_area(self, win):
        if win is None:
            return
        try:
            area = getattr(win, "input_area", None)
        except RuntimeError:
            return
        if area is not None and getattr(area, "_suggestion_close", None) is not None:
            area.dismiss_suggestion()

    def _present(self, window_id: str, session_id: str, *, allow_draft=False):
        wid = str(window_id or "")
        sid = str(session_id or "")
        if self._closed or not wid or not sid:
            return
        win = self._owned_windows().get(wid)
        if win is not None:
            if str(getattr(win, "_current_session_id", "") or "") != sid or getattr(win, "_is_destroyed", False):
                return
            if self._busy(wid, sid) or getattr(win, "_is_streaming", False):
                self._arm_show_retry(wid, sid, allow_draft)
                return

        entry = self._cache.get(sid)
        if not entry or entry[0] is None or not entry[1]:
            return
        key, text = entry

        # 只能都挂载在已定位的真实窗口池或离线测试的指定窗口池上；如果 wid 不属于现存窗口且不是 mock 允许的情况不碰别的。
        if win is None:
            # 有明确 window_id 但窗口不存在，不降级写到别的窗口。
            return

        pool = self._pool(wid)
        if pool is None or "input.suggest" not in pool or not pool["plugin.config.read"]("follow_up_enabled", True):
            return

        slot = (wid, sid)
        area = getattr(win, "input_area", None)
        if area is not None and getattr(area, "_suggestion_close", None) is not None:
            # 同一段缓存已在该输入框展示（含删光草稿后由 input_area 自己恢复）时复用现有租约、不闪烁；
            # 其余情况先关闭旧租约再挂新的，on_close(dismissed=False) 不会误记为“用户拒绝”。
            if area._suggestion_candidate == text and area._suggestion_text == text:
                if slot in self._leases:
                    self._leases[slot] = {**self._leases[slot], "key": key}
                return
            self._safe_dismiss_area(win)

        # 清除本控制器在该窗口残留的其他会话旧引用。
        for old_slot in [s for s in self._leases if s[0] == wid and s != slot]:
            self._leases.pop(old_slot, None)

        def on_close(rejected=False, _slot=slot, _sid=sid, _key=key):
            self._leases.pop(_slot, None)
            if rejected and not self._closed:
                self._remember(_sid, _key, "", rejected=True)
            elif not self._closed and self._is_session_visible(wid, _sid) and _sid not in self._run_sids:
                # 同一会话被重新绑定时，草稿恢复会关闭展示回调，不一定再次发布 session_bound。
                self._arm_show_retry(wid, _sid, True)

        try:
            show = pool["input.suggest"](
                window_id=wid,
                session_id=sid,
                on_close=on_close,
                allow_draft=allow_draft,
            )
        except Exception as exc:
            logger.debug(f"[{_PLUGIN}] input.suggest 异常: {exc}")
            return
        if show is None:
            if not getattr(win, "_attachments", None):
                self._arm_show_retry(wid, sid, True)
            return
        self._leases[slot] = {"key": key, "show": show}
        if show(text):
            self._show_retries.pop(slot, None)
            timer = self._show_timers.pop(slot, None)
            if timer:
                timer.stop()
                timer.deleteLater()
            logger.debug(f"[{_PLUGIN}] 已挂载推荐 sid={sid[:8]}")

    def _arm_show_retry(self, wid: str, sid: str, allow_draft: bool):
        slot = (wid, sid)
        tries = self._show_retries.get(slot, 0)
        if tries >= _SHOW_RETRY_LIMIT:
            self._show_retries.pop(slot, None)
            logger.debug(f"[{_PLUGIN}] 输入框仍不可用 sid={sid[:8]}")
            return
        self._show_retries[slot] = tries + 1
        timer = self._show_timers.get(slot)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda w=wid, s=sid, a=allow_draft: self._tick_show_retry(w, s, a))
            self._show_timers[slot] = timer
        timer.start(_SHOW_RETRY_MS)

    def _tick_show_retry(self, wid: str, sid: str, allow_draft: bool):
        timer = self._show_timers.pop((wid, sid), None)
        if timer:
            timer.deleteLater()
        entry = self._cache.get(sid)
        if self._closed or not entry or not entry[1] or not self._is_session_visible(wid, sid):
            self._show_retries.pop((wid, sid), None)
            return
        self._present(wid, sid, allow_draft=allow_draft)

    # ── 流式/工具阶段的提前计算（只写缓存，不在输出中途显示影子字） ──
    def _on_backend_session_event(self, sid, name, wid, payload):
        if self._closed:
            return
        sid = str(sid or "")
        if not sid or not isinstance(payload, dict) or payload.get("dropped"):
            return
        payload_sid = str(payload.get("session_id") or "")
        if payload_sid and payload_sid != sid:
            return

        if name == "stream_started":
            # 用户在会话里发了新内容或引擎拉起新轮：上一段回复的推荐已过时。
            # 这与“切去别的会话”不同：切会话没有 stream_started，预测会保留并在后台落缓存；
            # 同一 sid 开启新轮则必须作废旧预测，避免迟到的旧建议在数秒后抢占新轮输入框。
            if wid in self._deferred and self._deferred[wid][0] == sid:
                self._clear_deferred(wid)
            self._run_sids[sid] = wid
            self._drafts[sid] = ""
            self._prefetch_hits.pop(sid, None)
            self._latest_keys.pop(sid, None)
            self._cache.pop(sid, None)
            self._empty_until.pop(sid, None)
            if self._saved:
                self._saved.forget(sid)
            self._cancel_prefetch_timer(sid)
            for key in [k for k in self._inflight if k.session_id == sid]:
                self._inflight[key]["cancelled"].set()
                self._inflight.pop(key, None)
            return
        if name == "messages_updated":
            if sid in self._run_sids:
                self._schedule_prefetch(wid, sid, delay_ms=_QUIET_PREFETCH_MS)
            return

        if name == "error_occurred":
            self._cancel_prefetch_timer(sid)
            self._prefetch_hits.pop(sid, None)
            self._run_sids.pop(sid, None)
            self._drafts.pop(sid, None)
            for key in [k for k in self._inflight if k.session_id == sid]:
                self._inflight[key]["cancelled"].set()
                self._inflight.pop(key, None)
            self._cache.pop(sid, None)
            self._remember(sid, None, "")
            return

        if name == "stream_finished":
            self._run_sids.pop(sid, None)
            self._drafts.pop(sid, None)
            self._cancel_prefetch_timer(sid)
            response = str(payload.get("response") or "")
            target_wid = wid or self._window_for_session(sid)
            # 正文刚齐立即用完整 response 开算，跟渲染后半段/收尾钩子并发：
            turns = self._final_turns(sid, target_wid, draft=response if response.strip() else None)
            self._ensure_turn_prediction(
                target_wid,
                sid,
                turns=turns,
            )

    def _on_stream_chunk(self, sid, piece):
        if self._closed or not sid or not piece:
            return
        if sid not in self._run_sids:
            # 收尾后才投递的最后几个分片不能让会话再次进入运行态。
            return
        self._drafts[sid] = (self._drafts.get(sid, "") + str(piece))[-16000:]
        self._schedule_prefetch(self._run_sids.get(sid, ""), sid, delay_ms=_QUIET_PREFETCH_MS)

    def _on_tool_signal(self, sid, _kind):
        if self._closed or not sid or sid not in self._run_sids:
            return
        self._schedule_prefetch(self._run_sids.get(sid, ""), sid, delay_ms=_TOOL_PREFETCH_MS)

    def _schedule_prefetch(self, wid: str, sid: str, *, delay_ms: int):
        if self._closed or not sid:
            return
        old = self._prefetch_timers.pop(sid, None)
        if old is not None:
            old.stop()
            old.deleteLater()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda s=sid, w=wid: self._fire_prefetch(s, w))
        self._prefetch_timers[sid] = timer
        timer.start(delay_ms)

    def _cancel_prefetch_timer(self, sid: str):
        timer = self._prefetch_timers.pop(sid, None)
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass

    def _fire_prefetch(self, sid: str, wid: str):
        self._prefetch_timers.pop(sid, None)
        if self._closed or sid not in self._run_sids:
            return
        pool = self._pool(wid)
        if pool is None or "model.complete" not in pool or not pool["plugin.config.read"]("follow_up_enabled", True):
            return

        draft = self._drafts.get(sid, "")
        messages = self._read_session_messages(sid, wid)
        if not draft.strip():
            for m in reversed(messages or []):
                if isinstance(m, dict) and m.get("role") == "assistant" and m.get("_partial"):
                    val = m.get("content")
                    if isinstance(val, str):
                        draft = val
                    break
        turns = draft_conversation(messages or [], draft)
        if not turns or turns[-1]["role"] != "assistant":
            return
        if len(str(turns[-1].get("content") or "").strip()) < _MIN_PREFETCH_CHARS:
            return

        model = self._model_name(pool)
        key = _turn_key(sid, model, turns)
        cached = self._cache.get(sid)
        pf_cached = self._prefetch_hits.get(sid)
        if key in self._inflight or (cached and cached[0] == key) or (pf_cached and pf_cached[0] == key):
            return

        cancelled = threading.Event()
        self._inflight[key] = {"cancelled": cancelled, "provisional": True}
        try:
            threading.Thread(
                target=self._generate,
                args=(pool["model.complete"], turns, key, cancelled),
                daemon=True,
                name="follow-up-prefetch",
            ).start()
        except Exception as exc:
            self._inflight.pop(key, None)
            logger.debug(f"[{_PLUGIN}] 预计算启动异常 {type(exc).__name__}")
