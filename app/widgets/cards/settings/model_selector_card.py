"""模型选择卡片：Qt 管理配置与生命周期，Servo 负责列表交互。"""

import json

from PyQt5.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from app.core.modelmeta.model_capabilities import resolve_capabilities_for_model
from app.widgets.capability_badges import build_capability_tooltip, effort_values_of
from app.widgets.cards.settings.provider_edit_web_card import _provider_icon_uri
from app.widgets.cards.settings.web_pages import model_selector
from app.widgets.servo_channel import LocalDocumentTransport
from app.widgets.servo_view import ServoView, chat_servo_owner


def _format_cost_number(value) -> str:
    """输入栏和选择卡共用，最多三位小数。"""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return f"{value:.3f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _model_row(model, provider, selected, index):
    caps = resolve_capabilities_for_model(model, provider)
    cost = caps.get("cost") or {}
    prices = [_format_cost_number(cost.get(k)) or "—" for k in ("input", "output", "cache_read")]
    note = (caps.get("note") or "").strip()
    details = [model, build_capability_tooltip(caps)]
    if cost:
        details.append("输入 / 输出 / 缓存读：" + " / ".join(prices) + " 美元 / 百万 Token")
        if cost.get("cache_write") is not None:
            details.append(f"缓存写：{_format_cost_number(cost['cache_write'])} 美元 / 百万 Token")
    return {
        "id": index,
        "name": model,
        "selected": selected,
        "prices": prices,
        "flags": [bool(caps.get("supports_thinking")), bool(effort_values_of(caps)), bool(caps.get("supports_vision"))],
        "note": bool(note),
        "tip": "\n".join(filter(None, [*details, note])),
    }


class _PickerBridge(QObject):
    def __init__(self, card, channel):
        super().__init__(channel)
        self.card = card

    @pyqtSlot()
    def ready(self):
        if self is self.card._bridge:
            self.card._ready = True
            self.card._push(reset=True)

    @pyqtSlot(int, int)
    def choose(self, revision, index):
        card = self.card
        if self is card._bridge and revision == card._revision and 0 <= index < len(card._choices):
            card.modelSelected.emit(*card._choices[index])

    @pyqtSlot()
    def edit(self):
        self.card.editRequested.emit()

    @pyqtSlot()
    def create(self):
        self.card.addRequested.emit()

    @pyqtSlot()
    def dismiss(self):
        self.card.closeRequested.emit()


class ModelSelectorCardContent(QWidget):
    modelSelected = pyqtSignal(str, str)
    editRequested = pyqtSignal()
    addRequested = pyqtSignal()
    closeRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._view = self._bridge = None
        self._ready = False
        self._revision = 0
        self._sent = -1
        self._groups = []
        self._choices = []
        self._icons = []
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._release)

    def set_providers_data(self, provider_models, current_provider, current_model, display_to_provider_name=None):
        names = display_to_provider_name or {}
        groups, choices, icons = [], [], []
        for display, models, _ in provider_models:
            provider = names.get(display, display)
            rows, seen = [], set()
            for model in models:
                key = model.strip().casefold()
                if not key or key in seen:
                    continue
                seen.add(key)
                selected = display == current_provider and key == current_model.strip().casefold()
                rows.append(_model_row(model, provider, selected, len(choices)))
                choices.append((display, model))
            if rows:
                groups.append({"name": display, "icon": _provider_icon_uri(provider), "models": rows})
                icons.append(provider)
        self._icons = icons
        if groups != self._groups:
            self._groups, self._choices = groups, choices
            self._revision += 1
            self._push(reset=False)

    def _push(self, *, reset):
        if not self._ready or not self.isVisible():
            return
        changed = self._sent != self._revision
        if not changed and not reset:
            return
        payload = json.dumps(self._groups, ensure_ascii=False) if changed else "null"
        self._view.runJavaScript(f"window.renderPicker({self._revision},{payload},{json.dumps(reset)})")
        self._sent = self._revision

    def showEvent(self, event):
        super().showEvent(event)
        self._idle.stop()
        if self._view is None:
            view = self._view = ServoView(self, transparent=True, chat_owner=chat_servo_owner(self))
            self._layout.addWidget(view)
            channel = QWebChannel(view)
            self._bridge = _PickerBridge(self, channel)
            channel.registerObject("picker", self._bridge)
            self._transport = LocalDocumentTransport(view, channel, "connectPicker")
            view.setHtml(model_selector.document())
            self._transport.bind_document(view.url())
        self._view.setFocus()
        self._push(reset=True)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._idle.start(30000)

    def _release(self):
        if self._view is not None and not self.isVisible():
            self._ready = False
            self._sent = -1
            self._layout.removeWidget(self._view)
            self._view.deleteLater()
            self._view = self._bridge = self._transport = None

    def refresh_style(self):
        if not self._view:
            return
        if self._ready:
            css = json.dumps(model_selector.theme())
            self._view.runJavaScript(f"document.getElementById('theme').textContent={css};layout()")
        for group, provider in zip(self._groups, self._icons):
            icon = _provider_icon_uri(provider)
            if group["icon"] != icon:
                group["icon"] = icon
                self._revision += 1
        self._push(reset=False)
