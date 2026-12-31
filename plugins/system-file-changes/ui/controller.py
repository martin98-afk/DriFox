"""按卡片合并刷新请求；文件读取和行数比较均在后台完成。"""

from itertools import islice
from weakref import WeakKeyDictionary, WeakSet, ref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, QThreadPool, Qt, pyqtSignal

from drifox_zero.sdk import collect_tool_call_ids

from .snapshots import Changes, append_message_diffs, compute_file_changes


class _CallHistory:
    """每张卡按首次出现顺序合并流式登记、落库消息与结果事件。"""

    __slots__ = ("ids", "diffs", "_order", "_last", "_size")

    def __init__(self):
        self.ids = {}
        self.diffs = {}
        self._order = self._last = None
        self._size = 0

    def remember_diff(self, key, name, result):
        if not key or name not in ("write", "edit", "multi_edit") or not result:
            return
        if isinstance(result, dict):
            success, diff = result.get("success", True), result.get("diff")
        else:
            success, diff = getattr(result, "success", True), getattr(result, "diff", None)
        if success and isinstance(diff, str) and diff.startswith("--- "):
            self.diffs[key] = diff

    def merge_order(self, order):
        # MessageCard 只在流式登记时追加 id → 序号，清卡时整表清空。
        # 热重载、换表、缩短或非标准序号均从完整的登记表补齐。
        if type(order) is not dict or not order:
            self._order = None
            if order:
                self.ids.update(dict.fromkeys(order))
            return
        added = len(order) - self._size
        if order is self._order and added >= 0 and order.get(self._last) == self._size - 1:
            if not added:
                return
            if added == 1:
                self.ids[next(reversed(order))] = None
            else:
                for key in reversed(list(islice(reversed(order), added))):
                    self.ids[key] = None
        else:
            self.ids.update(dict.fromkeys(order))
        self._order, self._last, self._size = order, next(reversed(order)), len(order)


class ChangesController(QObject):
    ready = pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        self.calls = WeakKeyDictionary()
        self.cards = WeakSet()
        self.pending = {}
        self.busy = False
        self.active = True
        self.ready.connect(self._apply, Qt.QueuedConnection)

    def on_card(self, event):
        host, card = event["host"], event["card"]
        if not self.active or card is None or sip.isdeleted(card):
            return
        # 事件带 session_id 时按它归属（后台会话的驻留卡片不属于当前 UI 会话）；
        # 缺省回退当前会话（原有 UI 回调/历史渲染路径）。
        sid = str(event.get("session_id") or "")
        if not sid:
            session = host.session_manager.get_current_session()
            if not session:
                return
            sid = str(session.session_id or "")
        if not sid:
            return
        # 卡片自身在流式期间按调用序记录过全量 tool_call_id（update_tool_streaming
        # 写入 _tool_call_order）。热重载补回时 _message_batch 里的当前回合 batch
        # 仍是空列表（消息只在落盘后才进 batch），只靠 messages 会拿到空集 →
        # 整个回合的编辑丢失。以卡片表为基座，messages 与事件 id 追加。
        order = getattr(card, "_tool_call_order", None)
        messages = event.get("messages")
        if "messages" in event:
            ids = collect_tool_call_ids(messages, 0, len(messages))
            if not order and not ids:
                return
        else:
            ids = (event["tool_call_id"],)
        calls = self.calls.get(card)
        if calls is None:
            self.calls[card] = calls = _CallHistory()
        if messages:
            for msg in messages:
                if isinstance(msg, dict) and msg.get("role") == "tool":
                    calls.remember_diff(msg.get("tool_call_id"), msg.get("name"), msg)
        elif "tool_call_id" in event:
            calls.remember_diff(event["tool_call_id"], event.get("tool_name"), event.get("result"))
        calls.merge_order(order)
        for key in ids:
            calls.ids[key] = None
        # 排队时只更新目标。等后台空闲再取一次不可变快照，空 messages 的补回不折叠。
        history = bool(messages) and not event.get("streaming", False)
        self.pending[ref(card)] = (ref(host), sid, history)
        self._start_next()

    def restore_open_cards(self):
        """启用或热重载时补回已经渲染的卡片。"""
        from drifox_zero.sdk import alive_window_instances

        for host in alive_window_instances():
            batches = getattr(host, "_message_batch", ())
            for index, cards in enumerate(getattr(host, "_batch_cards", ())):
                # 超出 batches 的是流式追加的空槽位，不能中断循环：
                # 否则后面真实存在的卡片全被漏补。
                batch = batches[index] if index < len(batches) else []
                for card in cards or ():
                    if not sip.isdeleted(card) and card.role == "assistant":
                        self.on_card({"host": host, "card": card, "messages": batch})

    def _start_next(self):
        if self.busy or not self.active:
            return
        while self.pending:
            card_ref = next(iter(self.pending))
            host_ref, sid, history = self.pending.pop(card_ref)
            host, card = host_ref(), card_ref()
            if card is None or sip.isdeleted(card) or not self._current(host, sid):
                continue
            calls = self.calls[card]
            ids = tuple(calls.ids)
            diffs = calls.diffs.copy()
            changes = Changes(host)
            self.busy = True

            def compute():
                rows = None
                try:
                    ops = changes.for_calls(sid, ids)
                    rows = compute_file_changes(ops)
                    if diffs:
                        append_message_diffs(rows, ops, diffs)
                except Exception:
                    logger.exception("读取卡片文件更改失败")
                self.ready.emit((card_ref, host_ref, sid, history), rows)

            QThreadPool.globalInstance().start(compute, -1)
            return

    @staticmethod
    def _current(host, sid):
        if host is None or sip.isdeleted(host):
            return False
        if host._current_session_id_for_extras() == sid:
            return True
        # 后台会话（切走后驻留卡片）：sid 仍在驻留表里就允许收集并挂到驻留卡片，
        # 切回时卡片树零重建恢复，更改栏已是最新。
        kept = getattr(host, "_kept_session_tabs", None)
        return isinstance(kept, dict) and sid in kept

    def _apply(self, target, rows):
        self.busy = False
        if not self.active:
            return
        card_ref, host_ref, sid, history = target
        host, card = host_ref(), card_ref()
        if rows is not None and card is not None and not sip.isdeleted(card) and self._current(host, sid):
            if rows:
                panel = card.ensure_inline_panel(
                    "file-changes", collapsed=history or getattr(card, "_studio_flow", False)
                )
                if panel is not None:
                    self.cards.add(card)
                    panel.set_changes(rows, host, sid)
            else:
                card.remove_inline_panel("file-changes")
        self._start_next()

    def close(self):
        self.active = False
        self.pending.clear()
        self.calls.clear()
        for card in list(self.cards):
            if not sip.isdeleted(card):
                panel = card.get_inline_panel("file-changes")
                if panel is not None:
                    panel.deactivate()
                card.remove_inline_panel("file-changes")
        self.cards.clear()
