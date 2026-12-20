"""单页上可见消息的 Qt 外壳。正文留孔，点击、选区和滚轮直接交给同一个 Servo 页面。"""

from PyQt5.QtCore import QEvent, QPoint, QRect, QTimer
from PyQt5.QtGui import QRegion

from app.core.infra.message_identity import MessageIdentity
from app.widgets.message_card import _LegacyMessageCard


class NativeCard(_LegacyMessageCard):
    def __init__(self, adapter):
        card = adapter.card
        identity = card.identity
        if isinstance(identity, dict):
            identity = MessageIdentity.from_dict(identity)
        super().__init__(
            role=card.role,
            parent=adapter._view,
            chat_host=adapter._host,
            animate_entry=False,
            identity=identity,
            timestamp=card.timestamp,
            source_message=adapter._source_message,
            model_name=card.model_name,
            provider_name=card.provider_name,
            config_id=card.config_id,
        )
        self.adapter = adapter
        self._slot = None
        self._measuring = False
        self._measure_timer = QTimer(self)
        self._measure_timer.setSingleShot(True)
        self._measure_timer.timeout.connect(self.measure)
        if self.role == "assistant":
            placeholder = self._viewer_layout.takeAt(0).widget()
            placeholder.hide()
            placeholder.deleteLater()
            self._viewer_container.setFixedHeight(0)
        for signal in (
            "branchRequested",
            "actionRequested",
            "modelLabelClicked",
            "deleteRequested",
            "undoRequested",
            "contextActionRequested",
            "openFileRequested",
            "subAgentLogRequested",
        ):
            getattr(self, signal).connect(getattr(adapter, signal))
        self.heightChanged.connect(self.schedule_measure)
        self.sync_data()

    def ensure_rendered(self, delay_ms=0):
        # 永远不创建独立的 CodeWebViewer。
        if self.role == "user":
            self._ensure_user_viewer()

    def _footer_stat_context(self, streaming=False, elapsed=None, token_usage=None):
        if not hasattr(self, "adapter"):
            return super()._footer_stat_context(streaming=streaming, elapsed=elapsed, token_usage=token_usage)
        ctx = self.adapter._footer_stat_context(streaming=streaming, elapsed=elapsed, token_usage=token_usage)
        if streaming:
            text = ctx["live_text"]
            sent = getattr(self, "_last_stream_size", 0)
            ctx["live_text_delta"] = text[sent:] if sent <= len(text) else text
            ctx["live_gen_s"] = self.adapter._gen_seconds
            self._last_stream_size = len(text)
        return ctx

    def sync_data(self):
        adapter = self.adapter
        card = adapter.card
        self._round_index = adapter._round_index
        self._message_index = adapter._message_index
        self._turn_id = adapter._turn_id
        if self.role == "user":
            attachments = getattr(adapter, "_input_attachments", None)
            if attachments:
                self.set_input_attachments(*attachments)
            else:
                self.set_content(card.content)
                if card.attachments:
                    self.set_image_attachments([a["path"] for a in card.attachments])
        else:
            self._content_data = adapter._content_data
            self._streaming = card.streaming
            if (self.model_name, self.provider_name, self._provider_config_id) != (
                card.model_name,
                card.provider_name,
                card.config_id,
            ):
                self.set_model_name(card.model_name, card.provider_name, card.config_id)
            elapsed = card.meta.get("elapsed")
            if card.streaming and adapter._elapsed_start and not self._elapsed_timer.isActive():
                self.start_elapsed_tracking()
                self._elapsed_start_time = adapter._elapsed_start
            if not card.streaming:
                self._elapsed_timer.stop()
                if elapsed is not None and elapsed != getattr(self, "_last_elapsed", None):
                    self._last_elapsed = elapsed
                    self.set_meta_info(elapsed, card.meta.get("token_usage"))
        self.schedule_measure()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.LayoutRequest:
            self.schedule_measure()
        return result

    def schedule_measure(self, *_):
        if getattr(self, "_slot", None) and not self._measuring and not self._measure_timer.isActive():
            self._measure_timer.start(0)

    def place(self, x, y, width, body_height):
        self._slot = x, y, width, body_height
        if self.isHidden():
            self.show()
        self.measure()

    def measure(self):
        if self._slot is None or self._measuring:
            return
        self._measuring = True
        try:
            x, y, width, body_height = self._slot
            if self.role == "assistant":
                self._viewer_container.setFixedHeight(body_height)
            else:
                self.sync_width()
                w = min(width, self.maximumWidth(), max(self.minimumWidth(), self.sizeHint().width()))
                x += width - w
                width = w
            self.layout().activate()
            height = self.sizeHint().height()
            self.setGeometry(x, y, width, height)
            self.layout().activate()
            top = 0
            if self.role == "assistant":
                self._assistant_bubble.layout().activate()
                hole = QRect(self._viewer_container.mapTo(self, QPoint()), self._viewer_container.size())
                self.setMask(QRegion(self.rect()).subtracted(QRegion(hole)))
                top = hole.y()
            margins = (top, height - top - body_height)
            if margins != self.adapter.card.meta.get("native_margins"):
                self.adapter.card.meta["native_margins"] = margins
                self.adapter._view._call("nativeMargins", self.adapter._session_id, self.adapter.card_id, *margins)
        finally:
            self._measuring = False

    def release(self):
        self._slot = None
        self.hide()
        self._elapsed_timer.stop()
        self.adapter._shell = None
        self.deleteLater()
