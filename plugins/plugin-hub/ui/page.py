# -*- coding: utf-8 -*-
"""Web UI for the plugin entry selector."""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

from PyQt5.QtCore import QEvent, Qt, pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget

from app.plugins.sdk import EV_PLUGIN_ENTRIES_CHANGED, EV_THEME_CHANGED, caps_for

from .studio import PLACEMENTS, editable_entries, make_request
from .webui import WebUIPage

_PLUGIN = "plugin-hub"
_CARD_ID = "plugin-hub"
_CREATE_PROMPT = (
    "/plugin-creator 帮我创建一个插件：先问清我要的功能、入口形态"
    "（侧栏项/浮动卡/设置页）和需要哪些配置项，再按项目插件规范"
    "生成完整插件目录，并验证能正常加载。"
)
_POSITIONS = ("bottom", "left", "right", "full")


class PluginHubPage(WebUIPage):
    """侧栏插件选择器。"""

    closed = pyqtSignal()

    def __init__(self, parent=None):
        self._events = None
        self._watching = False
        self._studio_draft = None
        super().__init__(parent)
        self._subscribe_events()

    def _create_view(self) -> None:
        super()._create_view()
        # 右键由文档处理，不再向侧栏冒泡。挂起重建后也要给新视图绑定。
        view = self.view
        if view is None:
            return
        target = view.focusProxy() or view
        target.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        target.installEventFilter(self)
        set_hover_safe = getattr(target, "setHoverSafePoint", None)
        if callable(set_hover_safe):
            set_hover_safe(0.5, 0.5)

    def eventFilter(self, a0, a1) -> bool:  # noqa: N802
        if a1 is None:
            return False
        obj, kind = a0, a1.type()
        if not self._watching:
            # 仅在 Web 正在交互时观察外部点击，平时不挂全应用过滤器。
            if kind in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonPress) and self.isVisible():
                app = QApplication.instance()
                if app is not None:
                    self._watching = True
                    app.installEventFilter(self)
        elif kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget):
            # 空白区域等 NoFocus 控件不会触发 FocusOut，且原始点击仍要交给它。
            if obj is not self and not self.isAncestorOf(obj):
                self._dismiss_interaction()
                if self.view is not None and self.view.hasFocus():
                    self.view.clearFocus()
        elif kind == QEvent.Type.FocusOut and self.view is not None and obj is self.view.focusProxy():
            self._dismiss_interaction()
        elif kind == QEvent.Type.WindowDeactivate and obj is self.window():
            self._dismiss_interaction()
        return False

    def _dismiss_interaction(self) -> None:
        if self._watching:
            self._watching = False
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self.run_js("window.dismissHubInteraction && window.dismissHubInteraction()")

    def hideEvent(self, event):  # noqa: N802
        self._dismiss_interaction()
        super().hideEvent(event)

    def _api(self) -> dict:
        try:
            factory = caps_for("plugin.entries", plugin=_PLUGIN, surface="ui")
            api = factory() if callable(factory) else None
            return api if isinstance(api, dict) else {}
        except Exception:
            return {}

    def _entries(self, api: dict) -> list[dict]:
        grouped = api.get("grouped")
        if not callable(grouped):
            return []
        try:
            snapshot = grouped() or {}
            return list(snapshot.get("custom") or []) if isinstance(snapshot, dict) else []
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
        except OSError, ValueError, TypeError:
            return ""

    def _payload(self) -> dict:
        api = self._api()
        rows = []
        for entry in self._entries(api):
            key = str(entry.get("key") or "")
            if not key or key == _CARD_ID:
                continue
            kind = str(entry.get("kind") or "")
            badge = entry.get("badge")
            rows.append(
                {
                    "id": f"{kind}:{key}",
                    "key": key,
                    "kind": kind,
                    "container": entry.get("container") or "",
                    "plugin": str(entry.get("plugin_name") or ""),
                    "title": str(entry.get("title") or key),
                    "badge": "•" if getattr(badge, "dot", False) else str(getattr(badge, "text", badge) or ""),
                    "pinned": bool(entry.get("pinned")),
                    "icon": self._icon_data(entry, api),
                }
            )
        return {"entries": rows, "count": len(rows), "targets": self._targets(api)}

    def _targets(self, api: dict) -> list[dict]:
        try:
            factory = caps_for("plugin.read", plugin=_PLUGIN, surface="ui")
            return editable_entries(api, factory()) if callable(factory) else []
        except Exception:
            return []

    def build(self) -> None:
        self.emit("entries", self._payload())
        if self._studio_draft:
            self.emit("studio-draft", self._studio_draft)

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
            subscribe = events.get("subscribe") if isinstance(events, dict) else None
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

    def _find_entry(self, api: dict, key: str, kind: str) -> dict | None:
        # 菜单打开期间可能热重载或被移到常驻区。只操作仍在列表里的同类条目。
        if not key or key == _CARD_ID:
            return None
        return next(
            (e for e in self._entries(api) if e.get("key") == key and (not kind or e.get("kind") == kind)),
            None,
        )

    def rpc_entries(self) -> dict:
        return self._payload()

    def _open_entry(self, action: str, key: str, kind: str, *args: str) -> dict:
        api = self._api()
        entry = self._find_entry(api, key, kind)
        dispatch = api.get(action)
        if not entry or not callable(dispatch):
            return {"ok": False}
        if action == "popout" and entry["kind"] not in ("card", "window"):
            return {"ok": False}
        if not dispatch(entry["kind"], key, *args):
            return {"ok": False}
        return self.rpc_close()

    def rpc_activate(self, key: str = "", kind: str = "") -> dict:
        return self._open_entry("activate", key, kind)

    def rpc_popout(self, key: str = "", kind: str = "") -> dict:
        return self._open_entry("popout", key, kind)

    def rpc_move(self, key: str = "", container: str = "") -> dict:
        if container not in _POSITIONS:
            return {"ok": False}
        return self._open_entry("move", key, "card", container)

    def rpc_pin(self, key: str = "", pinned: bool = False, kind: str = "") -> dict:
        api = self._api()
        entry = self._find_entry(api, key, kind)
        set_pinned = api.get("set_pinned")
        if not entry or not entry.get("plugin_name") or not callable(set_pinned):
            return {"ok": False}
        result = set_pinned(entry["plugin_name"], bool(pinned))
        self.refresh()
        return {"ok": result is not False}

    def rpc_draft(self, brief: str = "", position: str = "", plugin: str = "", active: bool = True) -> None:
        # 隐藏 8 秒后 Web 文档会销毁，未交给输入框的需求仅留在本卡内存中。
        if position in (*PLACEMENTS, "keep") and isinstance(brief, str) and isinstance(plugin, str):
            self._studio_draft = {
                "brief": brief[:2000], "position": position, "plugin": plugin, "active": bool(active)
            }

    def rpc_create(self, brief: str | None = None, position: str = "", plugin: str = "") -> dict:
        if brief is None:  # 通用插件仍可直接从原入口开始。
            prompt, title, context = _CREATE_PROMPT, "", ""
        else:
            target = None
            if plugin:
                target = next((row for row in self._targets(self._api()) if row["plugin"] == plugin), None)
                if target is None:
                    return {"ok": False, "error": "这个插件已不在可修改列表中，请重新选择。"}
            try:
                prompt, title, context = make_request(brief, position, target)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        try:
            writer = caps_for("input.write", plugin=_PLUGIN, surface="ui")
            if not callable(writer):
                raise RuntimeError("输入框不可用")
            if context:
                writer(prompt, context_title=title, context_text=context, focus=True)
                self._studio_draft = None
            else:
                writer(prompt, append=True, focus=True)
        except Exception:
            return {"ok": False, "error": "暂时无法写入输入框，请打开一个对话再试。"}
        return self.rpc_close()

    def rpc_close(self) -> dict:
        self.closed.emit()
        self.hide()
        return {"ok": True}
