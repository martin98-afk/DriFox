"""按卡片合并刷新请求；文件读取和行数比较均在后台完成。"""

from weakref import WeakKeyDictionary, WeakSet, ref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, QThreadPool, Qt, pyqtSignal

from app.widgets.ui_helpers import collect_operations_for_round, collect_tool_call_ids

from .snapshots import compute_file_changes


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
        if card is None or sip.isdeleted(card):
            return
        # 事件带 session_id 时按它归属（后台会话的驻留卡片不属于当前 UI 会话）；
        # 缺省回退当前会话（原有 UI 回调/历史渲染路径）。
        sid = str(event.get("session_id") or "")
        if not sid:
            session = host.session_manager.get_current_session()
            if not session:
                return
            sid = str(session.session_id or "")
        if not sid or not host.backend.file_recorder:
            return
        # 卡片自身在流式期间按调用序记录过全量 tool_call_id（update_tool_streaming
        # 写入 _tool_call_order）。热重载补回时 _message_batch 里的当前回合 batch
        # 仍是空列表（消息只在落盘后才进 batch），只靠 messages 会拿到空集 →
        # 整个回合的编辑丢失。以卡片表为基座，messages 与事件 id 追加。
        ids = list(getattr(card, "_tool_call_order", None) or ())
        if "messages" in event:
            ids.extend(collect_tool_call_ids(event["messages"], 0, len(event["messages"])))
        else:
            ids.append(event["tool_call_id"])
        ids = list(dict.fromkeys(ids))
        if not ids:
            return
        calls = self.calls.setdefault(card, {})
        calls.update(dict.fromkeys(ids))
        # 空 messages 属流式中的补回，不按历史折叠面板
        history = bool(event.get("messages"))
        self.pending[ref(card)] = (ref(host), sid, tuple(calls), history)
        self._start_next()

    def restore_open_cards(self):
        """启用或热重载时补回已经渲染的卡片。"""
        from app.core.infra.window_registry import alive_window_instances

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
            host_ref, sid, ids, history = self.pending.pop(card_ref)
            host, card = host_ref(), card_ref()
            if card is None or sip.isdeleted(card) or not self._current(host, sid):
                continue
            recorder = host.backend.file_recorder
            self.busy = True

            def compute():
                rows = None
                try:
                    rows = compute_file_changes(collect_operations_for_round(recorder, sid, ids))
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
                panel = card.ensure_inline_panel("file-changes", collapsed=history or getattr(card, "_studio_flow", False))
                if panel is not None:
                    self.cards.add(card)
                    panel.set_changes(rows, host, sid)
            else:
                card.remove_inline_panel("file-changes")
        self._start_next()

    def close(self):
        self.active = False
        self.pending.clear()
        for card in list(self.cards):
            if not sip.isdeleted(card):
                panel = card.get_inline_panel("file-changes")
                if panel is not None:
                    panel.deactivate()
                card.remove_inline_panel("file-changes")
        self.cards.clear()
