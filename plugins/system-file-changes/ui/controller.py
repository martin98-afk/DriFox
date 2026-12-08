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
        session = host.session_manager.get_current_session()
        if not session or not host.backend.file_recorder:
            return
        if "messages" in event:
            messages = event["messages"]
            ids = collect_tool_call_ids(messages, 0, len(messages))
        else:
            ids = [event["tool_call_id"]]
        if not ids:
            return
        calls = self.calls.setdefault(card, {})
        calls.update(dict.fromkeys(ids))
        self.pending[ref(card)] = (ref(host), session.session_id, tuple(calls), "messages" in event)
        self._start_next()

    def restore_open_cards(self):
        """启用或热重载时补回已经渲染的卡片。"""
        from app.core.infra.window_registry import alive_window_instances

        for host in alive_window_instances():
            batches = getattr(host, "_message_batch", ())
            for index, cards in enumerate(getattr(host, "_batch_cards", ())):
                if index >= len(batches):
                    break
                for card in cards or ():
                    if not sip.isdeleted(card) and card.role == "assistant":
                        self.on_card({"host": host, "card": card, "messages": batches[index]})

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
        return host is not None and not sip.isdeleted(host) and host._current_session_id_for_extras() == sid

    def _apply(self, target, rows):
        self.busy = False
        if not self.active:
            return
        card_ref, host_ref, sid, history = target
        host, card = host_ref(), card_ref()
        if rows is not None and card is not None and not sip.isdeleted(card) and self._current(host, sid):
            if rows:
                panel = card.ensure_inline_panel("file-changes", collapsed=history)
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
