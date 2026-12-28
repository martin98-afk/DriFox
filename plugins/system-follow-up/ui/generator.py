"""对成功回复进行实时预测，重新进入会话时按需补齐。"""

import threading
from collections import OrderedDict
from typing import NamedTuple

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal

from .prediction import PROMPT, SYSTEM, conversation, prediction

_PLUGIN = "system-follow-up"
_CACHE_SIZE = 64
_CATCH_UP_MS = 650


class _Turn(NamedTuple):
    session_id: str
    model: str
    turn_id: str
    fingerprint: int


def _pool(*, active=False):
    from drifox_zero.sdk import pool_for

    return pool_for(_PLUGIN, surface="ui", active=active)


class Controller(QObject):
    ready = pyqtSignal(object, object, object, str)
    ended = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.ready.connect(self._display, Qt.QueuedConnection)
        self.ended.connect(self._turn_ended)
        self._closed = False
        # 只缓存每个会话最后一次预测，不保存历史原文。空字符串表示明确无建议或已拒绝。
        self._cache = OrderedDict()
        self._active = {}
        self._pending = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._catch_up)

    def start(self):
        subscribe = _pool()["ui.events"]()["subscribe"]
        subscribe("session.reply_ready", self.request)
        subscribe("session_bound", self._schedule)
        subscribe("tab_switched", self._schedule)
        subscribe("session:turn_ended", self.ended.emit)
        subscribe("session_removed", self._removed)

    def stop(self):
        self._closed = True
        self._timer.stop()
        for _, cancelled in self._active.values():
            cancelled.set()
        self._active.clear()
        self._cache.clear()

    def _remember(self, sid, key, text):
        self._cache[sid] = (key, text)
        self._cache.move_to_end(sid)
        if len(self._cache) > _CACHE_SIZE:
            self._cache.popitem(last=False)

    def _removed(self, event):
        self._cache.pop(event.get("session_id"), None)

    def _turn_ended(self, event):
        sid = event.get("session_id")
        if not sid or self._closed:
            return
        self._cache.pop(sid, None)
        if event.get("reason") != "completed" or not event.get("ok"):
            # 取消或失败时即使最后一段恰好是助手文本，也不补生成。
            self._remember(sid, None, "")

    def _schedule(self, event):
        if not self._closed and event.get("window_id"):
            self._pending = event
            # 已有推荐在下一次事件循环恢复。新请求等待切换稳定，避免经过历史列表时逐条调用。
            self._timer.start(0 if event.get("session_id") in self._cache else _CATCH_UP_MS)

    def _catch_up(self):
        if not self._closed and self._pending:
            try:
                self.request(self._pending, catch_up=True)
            except Exception as exc:
                logger.debug(f"[{_PLUGIN}] 跳过补生成 {type(exc).__name__}")

    def request(self, event, *, catch_up=False):
        if self._closed:
            return
        window_id = event["window_id"]
        if not catch_up and self._pending and self._pending.get("window_id") == window_id:
            self._timer.stop()
            self._pending = None
        pool = _pool(active=True)
        if pool is None:
            return
        session = pool["session.read"]()
        sid = session.get("session_id")
        if not sid or event.get("session_id", sid) != sid:
            return
        previous = self._cache.get(sid)
        if catch_up and previous and previous[0] is None:
            return
        config = pool["plugin.config.read"]
        model = str(config("follow_up_model", "") or "").strip()
        messages = session["messages"]
        history = conversation(messages)
        if not history:
            return
        # 历史重新加载后对象地址、事件序号均可能变化。内容变化（含重新生成）要使旧推荐失效。
        turn_id = next(
            (m["_turn_id"] for m in reversed(messages) if isinstance(m, dict) and m.get("_turn_id")),
            str(len(messages)),
        )
        key = _Turn(sid, model, turn_id, hash(tuple((m["role"], m["content"]) for m in history)))
        if window_id in self._active and self._active[window_id][0] == key:
            return
        cached = previous is not None and previous[0] == key
        if cached and not previous[1]:
            return
        if catch_up and not cached and not config("follow_up_catch_up", True):
            return
        cancelled = threading.Event()

        def closed(rejected):
            cancelled.set()
            current = self._active.get(window_id)
            if current and current[1] is cancelled:
                self._active.pop(window_id)
                if rejected and not self._closed:
                    self._remember(sid, key, "")

        show = pool["input.suggest"](window_id=window_id, session_id=sid, on_close=closed, allow_draft=cached)
        if show is None:
            return
        self._active[window_id] = (key, cancelled)
        if cached:
            show(previous[1])
            return
        try:
            threading.Thread(
                target=self._generate,
                args=(pool["model.complete"], history, key, cancelled, show),
                daemon=True,
                name="follow-up",
            ).start()
        except Exception:
            show("")
            raise

    def _generate(self, complete, history, key, cancelled, show):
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
                    # 包括服务端可能消耗的推理 token。
                    max_tokens=1536,
                    timeout=20,
                )
        except Exception as exc:
            logger.debug(f"[{_PLUGIN}] 跳过推荐 {type(exc).__name__}")
        if not cancelled.is_set():
            self.ready.emit(key, cancelled, show, raw or "")

    def _display(self, key, cancelled, show, raw):
        if self._closed or cancelled.is_set():
            return
        text = prediction(raw)
        accepted = show(text)
        if raw and (not text or accepted):
            self._remember(key.session_id, key, text)
        logger.debug(f"[{_PLUGIN}] {'输入框已接收推荐' if accepted else '未展示推荐'}")
