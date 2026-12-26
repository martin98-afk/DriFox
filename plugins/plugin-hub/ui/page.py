# -*- coding: utf-8 -*-
"""Web UI for the plugin entry selector."""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from contextlib import suppress

from PyQt5.QtCore import QEvent, QFileSystemWatcher, Qt, pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget

from app.plugins.sdk import EV_PLUGIN_ENTRIES_CHANGED, EV_THEME_CHANGED, caps_for

from .preview import PreviewTrack, TrialPanel
from .starter import COLORS, STARTERS, create_starter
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
        self._track: PreviewTrack | None = None
        self._projects: dict[str, PreviewTrack] = {}
        self._panels: dict[str, TrialPanel] = {}
        super().__init__(parent)
        self.trial = TrialPanel(self)
        self._layout.addWidget(self.trial, 1)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._check_previews)
        self._subscribe_events()

    def _create_view(self) -> None:
        super()._create_view()
        # 右键由文档处理，不再向侧栏冒泡。挂起重建后也要给新视图绑定。
        view = self.view
        if view is None:
            return
        if hasattr(self, "trial") and not self.trial.isHidden():
            view.hide()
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

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._check_previews()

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
        targets = self._targets(api)
        return {
            "entries": rows,
            "count": len(rows),
            "targets": targets,
            "track": self._track.status() if self._track else None,
            "projects": [t.status() for t in reversed(self._projects.values()) if t is not self._track],
        }

    def _release_panel(self, key: str) -> None:
        panel = self._panels.pop(key)
        panel.reset()
        self._layout.removeWidget(panel)
        panel.deleteLater()

    def _watch_track(self, track: PreviewTrack | None) -> None:
        if track is not self._track:
            previous = self._track
            if previous:
                self.trial.hide()
                if previous.folder.name not in self._projects:
                    self.destroyed.disconnect(previous.session.close)
                    self._release_panel(previous.folder.name)
            if track:
                key = track.folder.name
                self._projects.pop(key, None)
                self._projects[key] = track
                if key in self._panels:
                    self.trial = self._panels.pop(key)
                else:
                    if previous is not None:
                        self.trial = TrialPanel(self)
                        self._layout.addWidget(self.trial, 1)
                    self.destroyed.connect(track.session.close)
                self._panels[key] = self.trial
                # 最多保留三个活跃控件。更早的作品可从其工作目录重新试用。
                if len(self._panels) > 3:
                    oldest = next(iter(self._panels))
                    self.destroyed.disconnect(self._projects[oldest].session.close)
                    self._release_panel(oldest)
            elif previous:
                self.trial = TrialPanel(self)
                self._layout.addWidget(self.trial, 1)
        self._track = track
        old = self._watcher.directories()
        if old:
            self._watcher.removePaths(old)
        if track:
            # 只监听当前任务目录。没有监听权限时，重新展开卡片也会检查。
            with suppress(OSError):
                track.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._watcher.addPaths([str(track.folder), str(track.session.work)])

    def _check_previews(self) -> None:
        track = self._track
        if not track:
            return
        changed = track.scan()
        started = track.started
        track.check_work()
        if self.isVisible():
            changed |= started != track.started
            # 隐藏期间文件通知可能已经消费。重新显示时只替换尚未试过的版本。
            if self.trial.track is track and not self.trial.isHidden() and track.loaded_signal != track.signal:
                self.trial.load(track, announced=True)
                changed = True
            if changed:
                self.refresh()
        elif changed:
            # 静默更新时不抢焦点，也不唤醒挂起的 WebView。
            with suppress(Exception):
                notify = caps_for("ui.notify", plugin=_PLUGIN, surface="ui")
                if callable(notify):
                    notify("试制版已送达", "打开「插件扩展」里的灵感位试用。")

    def rpc_trial(self, track_id: str, announced: bool = False) -> dict:
        track = self._track
        if not track or track_id != track.folder.name or not self.isVisible():
            return {"ok": False}
        if self.trial.track is track and track.loaded_signal == track.signal:
            if self.view:
                self.view.hide()
            self.trial.show()
        else:
            self.trial.load(track, announced=announced)
        return {"ok": True}

    def rpc_start_template(self, key: str, position: str, title: str, color: str) -> dict:
        if not self.isVisible() or not all(isinstance(s, str) for s in (key, position, title, color)):
            return {"ok": False}
        try:
            create = caps_for("plugin.trial", plugin=_PLUGIN, surface="ui")
            if not callable(create):
                raise RuntimeError("试制区不可用，请检查插件权限。")
            track = PreviewTrack(create())
            track.brief, track.hint = create_starter(track.session, key, position, title, color)
            track.placement = PLACEMENTS[position]
        except (OSError, RuntimeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        self._studio_draft = None
        self._watch_track(track)
        self.trial.load(track)
        self.refresh()
        return {"ok": True}

    def rpc_switch_project(self, track_id: str) -> dict:
        track = self._projects.get(track_id)
        if not track or not self.isVisible():
            return {"ok": False}
        self._watch_track(track)
        self._check_previews()
        self.refresh()
        return {"ok": True, "track": track.status()}

    def rpc_dismiss_track(self) -> dict:
        if self._track:
            self._projects.pop(self._track.folder.name, None)
        self._watch_track(next(reversed(self._projects.values()), None))
        self._check_previews()
        self.refresh()
        return {"ok": True}

    def _targets(self, api: dict) -> list[dict]:
        try:
            factory = caps_for("plugin.read", plugin=_PLUGIN, surface="ui")
            reader = factory() if callable(factory) else None
            return editable_entries(api, reader) if isinstance(reader, dict) else []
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
        self.trial.refresh_style()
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

    def rpc_draft(
        self,
        brief: str = "",
        position: str = "",
        plugin: str = "",
        active: bool = True,
        together: bool = True,
        revising: bool = False,
        instant: bool = False,
        starter: str = "checklist",
        name: str = "",
        tint: str = "",
    ) -> None:
        # 隐藏 8 秒后 Web 文档会销毁，未交给输入框的需求仅留在本卡内存中。
        if position in (*PLACEMENTS, "keep") and isinstance(brief, str) and isinstance(plugin, str):
            self._studio_draft = {
                "brief": brief[:2000],
                "instant": bool(instant),
                "starter": starter if isinstance(starter, str) and starter in STARTERS else "checklist",
                "name": str(name)[:24],
                "tint": tint if tint in COLORS else COLORS[0],
                "position": position,
                "plugin": plugin,
                "active": bool(active),
                "revising": bool(revising),
                "together": bool(together),
            }

    def rpc_create(
        self,
        brief: str | None = None,
        position: str = "",
        plugin: str = "",
        together: bool = True,
        revising: bool = False,
    ) -> dict:
        track = None
        if brief is not None and (not isinstance(brief, str) or not 1 <= len(brief.strip()) <= 2000):
            return {"ok": False, "error": "请用 1 到 2000 个字描述想做的功能。"}
        if brief is not None and position not in PLACEMENTS and not (position == "keep" and (plugin or revising)):
            return {"ok": False, "error": "请选择可用的显示位置。"}
        if brief is None:  # 通用插件仍可直接从原入口开始。
            prompt, title, context = _CREATE_PROMPT, "", ""
        else:
            target = None
            if plugin:
                target = next((row for row in self._targets(self._api()) if row["plugin"] == plugin), None)
                if target is None:
                    return {"ok": False, "error": "这个插件已不在可修改列表中，请重新选择。"}
            try:
                if revising:
                    track = self._track
                    if not track:
                        return {"ok": False, "error": "制作记录已移除，请重新开始。"}
                else:
                    create = caps_for("plugin.trial", plugin=_PLUGIN, surface="ui")
                    if not callable(create):
                        return {"ok": False, "error": "当前宿主未提供试制区，请检查插件权限。"}
                    track = PreviewTrack(create(plugin))
                session = track.session
                prompt, title, context = make_request(brief, position, target, together, session.work, revising)
                if revising:
                    context += f"\n当前作品为 {track.title or track.brief}，上一轮需求为 {track.brief}。"
                    context += "只改用户点出的地方，并用一次实际操作判断修改是否生效。"
                if session.liked:
                    folder = session.revisions[session.liked - 1]
                    context += f"\n我喜欢第 {session.liked} 版。只读参考 {folder} 的外观，在工作副本中继续修改。"
                if revising and self.trial.error:
                    context += "\n修复以下加载错误，只修改 work 下的源文件。\n" + self.trial.error
            except (OSError, ValueError, RuntimeError) as exc:
                return {"ok": False, "error": str(exc)}
        was_visible = self.isVisible()
        try:
            writer = caps_for("input.write", plugin=_PLUGIN, surface="ui")
            if not callable(writer):
                raise RuntimeError("输入框不可用")
            if context:
                writer(prompt, context_title=title, context_text=context, focus=True)
            else:
                writer(prompt, append=True, focus=True)
        except Exception:
            return {"ok": False, "error": "暂时无法写入输入框，请打开一个对话再试。"}
        if track is None:
            return self.rpc_close()
        self._studio_draft = None
        track.brief = brief.strip()[:160] if brief else ""
        track.placement = PLACEMENTS.get(position, track.placement or "保持原位")
        track.together = together
        track.waiting = True
        if revising:
            # 等待下一次交付时仍可回到当前版本，保留用户试用中的状态。
            track.error = ""
        self._watch_track(track)
        if not together:
            return self.rpc_close()
        # 全屏制作页让出聊天区时，停到左侧继续共创。普通停靠、工作台和弹窗保持原位。
        api = self._api()
        if was_visible and not self.isVisible():
            move = api.get("move")
            if callable(move):
                move("card", _CARD_ID, "left")
        return {"ok": True, "track": track.status()}

    def rpc_close(self) -> dict:
        self.closed.emit()
        self.hide()
        return {"ok": True}
