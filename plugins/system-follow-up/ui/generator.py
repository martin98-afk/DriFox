"""提前预测用户下一句话：完成即备好、后台会话预生成、切走也能落缓存。"""

import threading
from collections import OrderedDict
from typing import NamedTuple, Optional

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal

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
    turn_id: str
    fingerprint: int


def _turn_key(sid: str, model: str, history: list[dict]) -> _Turn:
    users = sum(1 for row in history if row["role"] == "user")
    fingerprint = hash((len(history), tuple((m["role"], m["content"]) for m in history)))
    return _Turn(sid, model, str(users), fingerprint)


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
        self.ready.connect(self._on_collected, Qt.QueuedConnection)
        self.ended.connect(self._turn_ended, Qt.QueuedConnection)
        self._bridge = None

        # session_id -> (_Turn | None, str)。空字符串表示无建议或用户已拒绝。
        self._cache = OrderedDict()
        self._prefetch_hits = {}
        self._leases = {}  # (window_id, session_id) -> dict(key, show)
        self._inflight = {}  # _Turn -> dict(cancelled, provisional, windows)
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
        if pool is not None and "ui.events" in pool:
            subscribe = pool["ui.events"]()["subscribe"]
            subscribe("session.reply_ready", self.request)
            subscribe("session_bound", self._schedule)
            subscribe("tab_switched", self._schedule)
            subscribe("session:turn_ended", self.ended.emit)
            subscribe("session_removed", self._removed)

        from PyQt5.QtCore import Qt

        self._bridge = _EventBridge()
        self._bridge.session_event.connect(self._on_backend_session_event, Qt.QueuedConnection)
        self._bridge.chunk.connect(self._on_stream_chunk, Qt.QueuedConnection)
        self._bridge.tool.connect(self._on_tool_signal, Qt.QueuedConnection)
        self._refresh_window_watches()

    def stop(self):
        self._closed = True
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
        win = self._owned_windows().get(str(wid or ""))
        if win is None:
            # 离线/测试池不带真实窗口时从能力池快照读当前会话编号。
            pool = self._pool(wid)
            if pool is not None and "session.read" in pool:
                try:
                    return str((pool["session.read"]() or {}).get("session_id") or "")
                except Exception:
                    return ""
            return ""
        backend = getattr(win, "backend", None)
        selected = str(getattr(backend, "selected_session_id", "") or "") if backend is not None else ""
        return selected or str(getattr(win, "_current_session_id", "") or "")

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
            owner_sid = str(getattr(getattr(win, "backend", None), "selected_session_id", "") or "")
            if not owner_sid:
                owner_sid = str(getattr(win, "_current_session_id", "") or "")
            if owner_sid:
                bridge.chunk.emit(owner_sid, piece if isinstance(piece, str) else str(piece or ""))

        def on_tool(kind, _wid=wid):
            owner_sid = str(getattr(getattr(win, "backend", None), "selected_session_id", "") or "")
            if not owner_sid:
                owner_sid = str(getattr(win, "_current_session_id", "") or "")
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
    def _remember(self, sid, key, text):
        if self._closed or not sid:
            return
        self._cache[sid] = (key, text)
        self._cache.move_to_end(sid)
        if len(self._cache) > _CACHE_SIZE:
            self._cache.popitem(last=False)

    def _removed(self, event):
        sid = str((event or {}).get("session_id") or "") if isinstance(event, dict) else ""
        if not sid:
            return
        self._cache.pop(sid, None)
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
        turns = self._final_turns(sid, wid, draft=None)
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
        pending = {"window_id": wid, "session_id": sid}
        self._catch_up_window[wid] = pending
        if wid in self._win_timers:
            old, _ = self._win_timers.pop(wid)
            old.stop()
            old.deleteLater()
        delay = 0 if (sid and self._cache.get(sid, (None, ""))[1]) else _CATCH_UP_MS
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
        if (catch_up or not sid) and cur_sid and cur_sid != sid:
            if catch_up:
                return

        if catch_up:
            has_follow_up_cfg = "plugin.config.read" in pool
            config = pool["plugin.config.read"] if has_follow_up_cfg else None
            if callable(config) and not config("follow_up_catch_up", True):
                cache_entry = self._cache.get(sid)
                if not cache_entry or not cache_entry[1]:
                    return

        turns = self._final_turns(sid, wid)
        if not turns:
            return
        self._ensure_turn_prediction(
            wid,
            sid,
            turns=turns,
            allow_draft_cache=bool(catch_up or (self._cache.get(sid) and self._cache[sid][1])),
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
            except (RuntimeError, AttributeError):
                return True
        return False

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
        allow_draft_cache: bool = False,
        catch_up: bool = False,
    ):
        if self._closed or not sid:
            return
        if turns is None:
            turns = self._final_turns(sid, window_id, draft=draft)
        if not turns or turns[-1]["role"] != "assistant":
            return

        pool = self._pool(window_id) or self._pool("")
        if pool is None or "model.complete" not in pool:
            return
        model = self._model_name(pool)
        key = _turn_key(sid, model, turns)

        sid_running = sid in self._run_sids
        if not sid_running:
            self._latest_keys[sid] = key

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
            if prev_text and self._is_session_visible(window_id, sid) and (
                allow_draft_cache or not self._draft_guard_blocks_input(window_id, sid)
            ):
                self._present(window_id, sid, allow_draft=allow_draft_cache)
            return

        is_visible = self._is_session_visible(window_id, sid)
        if (
            is_visible
            and not allow_draft_cache
            and self._draft_guard_blocks_input(window_id, sid)
        ):
            # 用户正在该会话输入框敲草稿/贴了附件：像原先一样不打断也不预填。
            return

        wants = set()
        owner_wid = self._window_for_session(sid, window_id)
        if owner_wid and not self._draft_guard_blocks_input(owner_wid, sid) and not sid_running:
            wants.add(owner_wid)

        if key in self._inflight:
            self._inflight[key]["windows"].update(wants)
            self._inflight[key]["provisional"] = False
            return

        cancelled = threading.Event()
        self._inflight[key] = {
            "cancelled": cancelled,
            "provisional": False,
            "windows": wants,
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
                    temperature=0.2,
                    max_tokens=1536,
                    timeout=20,
                )
        except Exception as exc:
            logger.debug(f"[{_PLUGIN}] 跳过推荐 {type(exc).__name__}")
        if not cancelled.is_set():
            self.ready.emit(key, cancelled, raw or "")

    def _on_collected(self, key: _Turn, cancelled, raw: str):
        info = self._inflight.pop(key, None)
        if self._closed or cancelled.is_set():
            return
        if not isinstance(key, _Turn):
            return
        sid = key.session_id
        text = prediction(raw) if raw else ""
        entry_cache = self._cache.get(sid)
        # 只让与当前会话最新终态一致的预测更新 _cache（预计算结果也会先传进同一份内存）。
        if raw:
            latest_key = self._latest_keys.get(sid)
            is_latest = latest_key == key and not self._is_busy_other_latest(sid, key)
            if is_latest or (entry_cache is not None and entry_cache[0] == key):
                # 与终态一致或它刚补来的同 key：转正进正式缓存。
                self._remember(sid, key, text)
            elif not (info and info.get("provisional")) and (entry_cache is None or entry_cache[0] is None):
                self._remember(sid, key, text)
            elif info and info.get("provisional"):
                # 纯预计算结果先暂存到独立旁路：只有终态键与之一字不差时才被提取转正，绝不污染已确立的推荐。
                self._prefetch_hits[sid] = (key, text)
                return
            else:
                return

        # 模型一路跑完时用户可能仍停在该会话或早已切回：只要此刻任何窗口正在看 sid 且该结果对得上缓存，就亮出来。
        # 若用户在等待期间已敲了草稿：用 allow_draft=True 把推荐存进候选但不显示文字，清掉草稿即刻可见（保留下沉恢复）。
        if not text:
            return
        if self._cache.get(sid, (None, ""))[0] != key:
            return
        for wid in self._owned_windows():
            if sid not in self._run_sids and self._is_session_visible(wid, sid):
                has_draft = self._draft_guard_blocks_input(wid, sid)
                self._present(wid, sid, allow_draft=has_draft)

    def _is_busy_other_latest(self, sid: str, key: _Turn) -> bool:
        # 没有另外一个同 session 的非预取 key 正在在途竞争
        for other_key, info in self._inflight.items():
            if (
                other_key != key
                and other_key.session_id == sid
                and not info.get("provisional")
            ):
                return True
        return False

    # ── UI 展示租约 ─���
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
            backend = getattr(win, "backend", None)
            if backend is not None and hasattr(backend, "session_snapshot"):
                try:
                    snap = backend.session_snapshot(sid) or {}
                except Exception:
                    snap = {}
                if any(snap.get(k) for k in ("running", "queued", "pending")) or getattr(win, "_is_streaming", False):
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
        if pool is None or "input.suggest" not in pool:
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
                self._remember(_sid, _key, "")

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
            return
        self._leases[slot] = {"key": key, "show": show}
        show(text)

    def _arm_show_retry(self, wid: str, sid: str, allow_draft: bool):
        slot = (wid, sid)
        tries = self._show_retries.get(slot, 0)
        if tries >= _SHOW_RETRY_LIMIT:
            self._show_retries.pop(slot, None)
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
        entry = self._cache.get(sid)
        if self._closed or not entry or not entry[1]:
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
            self._run_sids[sid] = wid
            self._drafts[sid] = ""
            self._prefetch_hits.pop(sid, None)
            self._latest_keys.pop(sid, None)
            self._cache.pop(sid, None)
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
                allow_draft_cache=False,
            )

    def _on_stream_chunk(self, sid, piece):
        if self._closed or not sid or not piece:
            return
        if sid not in self._run_sids:
            self._run_sids[sid] = self._window_for_session(sid)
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
        if pool is None or "model.complete" not in pool:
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
        self._inflight[key] = {"cancelled": cancelled, "provisional": True, "windows": set()}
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



