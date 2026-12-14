# -*- coding: utf-8 -*-
"""Web UI for the plugin entry selector."""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

from PyQt5.QtCore import pyqtSignal

from app.plugins.sdk import EV_PLUGIN_ENTRIES_CHANGED, EV_THEME_CHANGED, caps_for
from .webui import WebUIPage

_PLUGIN = "plugin-hub"
_CARD_ID = "plugin-hub"
_CREATE_PROMPT = (
    "/plugin-creator 帮我创建一个插件：先问清我要的功能、入口形态"
    "（侧栏项/浮动卡/设置页）和需要哪些配置项，再按项目插件规范"
    "生成完整插件目录，并验证能正常加载。"
)
_POSITIONS = (("bottom", "下方"), ("left", "左侧"), ("right", "右侧"), ("full", "替换"))


class PluginHubPage(WebUIPage):
    """插件入口网格，保留原来的激活、位置迁移和固定功能。"""

    closed = pyqtSignal()

    def __init__(self, parent=None):
        self._events = None
        super().__init__(parent)
        self._subscribe_events()

    def _api(self):
        try:
            factory = caps_for("plugin.entries", plugin=_PLUGIN, surface="ui")
            return factory() if callable(factory) else {}
        except Exception:
            return {}

    def _entries(self) -> list[dict]:
        grouped = self._api().get("grouped")
        if not callable(grouped):
            return []
        try:
            snapshot = grouped() or {}
            return list(snapshot.get("custom") or [])
        except Exception:
            return []

    @staticmethod
    def _icon_data(entry: dict, api: dict) -> str:
        resolver = api.get("icon_path")
        if not callable(resolver):
            return ""
        try:
            path = Path(str(resolver(entry.get("plugin_name") or "") or ""))
            if not path.is_file() or path.is_symlink():
                return ""
            raw = path.read_bytes()
            if len(raw) > 256 * 1024:
                return ""
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
        except (OSError, ValueError, TypeError):
            return ""

    def _payload(self) -> dict:
        api = self._api()
        rows = []
        for entry in self._entries():
            key = str(entry.get("key") or "")
            if not key or key == _CARD_ID:
                continue
            rows.append({
                "id": key,
                "key": key,
                "kind": str(entry.get("kind") or ""),
                "plugin": str(entry.get("plugin_name") or ""),
                "title": str(entry.get("title") or key),
                "badge": str(entry.get("badge") or ""),
                "pinned": bool(entry.get("pinned")),
                "icon": self._icon_data(entry, api),
            })
        return {"entries": rows, "count": len(rows)}

    def build(self) -> None:
        self.emit("entries", self._payload())

    def refresh(self) -> None:
        self.emit("entries", self._payload())

    def show_card(self) -> None:
        self.setVisible(True)
        self.refresh()

    def refresh_style(self) -> None:
        super().refresh_style()
        self.refresh()

    def _subscribe_events(self) -> None:
        try:
            factory = caps_for("ui.events", plugin=_PLUGIN, surface="ui")
            events = factory() if callable(factory) else None
            subscribe = (events or {}).get("subscribe")
            if callable(subscribe):
                subscribe(EV_PLUGIN_ENTRIES_CHANGED, self._on_entries_changed)
                subscribe(EV_THEME_CHANGED, self._on_theme_changed)
                self._events = events
        except Exception:
            self._events = None

    def _on_entries_changed(self, **_payload) -> None:
        self.refresh()

    def _on_theme_changed(self, **_payload) -> None:
        self.refresh_style()

    def _find_entry(self, key: str) -> dict | None:
        return next((entry for entry in self._entries() if str(entry.get("key") or "") == key), None)

    def rpc_entries(self) -> dict:
        return self._payload()

    def rpc_activate(self, key: str = "") -> dict:
        entry = self._find_entry(key)
        if not entry:
            return {"ok": False}
        activate = self._api().get("activate")
        if not callable(activate):
            return {"ok": False}
        if not activate(entry.get("kind"), key):
            return {"ok": False}
        self.closed.emit()
        self.hide()
        return {"ok": True}

    def rpc_move(self, key: str = "", container: str = "") -> dict:
        if container not in {value for value, _ in _POSITIONS}:
            return {"ok": False}
        entry = self._find_entry(key)
        move = self._api().get("move")
        if not entry or entry.get("kind") != "card" or not callable(move):
            return {"ok": False}
        result = move(entry.get("kind"), key, container)
        self.refresh()
        return {"ok": result is not False}

    def rpc_pin(self, key: str = "", pinned: bool = False) -> dict:
        entry = self._find_entry(key)
        set_pinned = self._api().get("set_pinned")
        if not entry or not entry.get("plugin_name") or not callable(set_pinned):
            return {"ok": False}
        result = set_pinned(entry["plugin_name"], bool(pinned))
        self.refresh()
        return {"ok": result is not False}

    def rpc_create(self) -> dict:
        try:
            writer = caps_for("input.write", plugin=_PLUGIN, surface="ui")
            if not callable(writer):
                return {"ok": False}
            writer(_CREATE_PROMPT, append=True, focus=True)
        except Exception:
            return {"ok": False}
        self.closed.emit()
        self.hide()
        return {"ok": True}

    def rpc_close(self) -> dict:
        self.closed.emit()
        self.hide()
        return {"ok": True}
