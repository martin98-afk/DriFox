"""原版 PI Bot Web UI。两个页面使用同一个 Python 会话和任务控制器。"""

import json
from html import escape
from pathlib import Path

from PyQt5.QtCore import QEvent, QObject, Qt, QThreadPool, QTimer, QUrl, pyqtSlot
from PyQt5.QtGui import QCursor, QGuiApplication
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import (
    QFileDialog,
    QLabel,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from drifox_zero.sdk import EV_THEME_CHANGED, UIEventBus, WebView
from drifox_zero.sdk import parse_color
from drifox_zero.sdk import DEFAULT_DARK_THEME, DEFAULT_LIGHT_THEME
from drifox_zero.sdk import theme_manager

from . import controller
from .approval import Approval, EnableSkip
from .presets import MATERIAL_PROMPTS, REVIEW_PROMPT
from .storage_scan import StorageScan

WEB = Path(__file__).resolve().parents[1] / "web"


def bot_palette(theme_id, light):
    """只传递界面需要的色值，Qt 的半透明底色按实际所在区域合成。"""
    colors = (theme_manager.get_theme(theme_id) or {}).get("colors", {})
    window = theme_manager.get_theme_window(theme_id)
    backgrounds = theme_manager.get_theme_backgrounds(theme_id)

    def surface(value, background):
        color = parse_color(value, background)
        if color.alpha() == 255:
            return color.name()
        base = parse_color(background)
        alpha = color.alphaF()
        foreground = (color.red(), color.green(), color.blue())
        backdrop = (base.red(), base.green(), base.blue())
        return "#" + "".join(f"{round(a * alpha + b * (1 - alpha)):02x}" for a, b in zip(foreground, backdrop))

    def region(key, background):
        part = backgrounds.get(key) or {}
        return surface(part.get("color"), background) if part.get("enabled") else background

    def art_opacity(key):
        part = backgrounds.get(key) or {}
        if not part.get("enabled") or not (part.get("image") or part.get("animation") or part.get("video")):
            return 0
        try:
            return max(0, min(1, float(part.get("opacity", 1))))
        except ValueError, TypeError:
            return 0

    start = surface(window.get("gradient_start") or colors.get("content_bg"), "#ffffff" if light else "#141414")
    base = region("window", start)
    bg = region("chat", region("chat_area", base))
    card = surface(colors.get("card_bg_solid"), bg)
    text = surface(colors.get("text_primary"), "#141414" if light else "#f2f2f2")
    accent = surface(colors.get("accent"), "#2563eb" if light else "#84aaff")
    return dict(
        bg=bg,
        chatArt=max(art_opacity("window"), art_opacity("chat"), art_opacity("overlay")),
        sideArt=max(art_opacity("window"), art_opacity("sidebar")),
        sidebar=region("sidebar", surface(window.get("gradient_end"), base)),
        card=card,
        text=text,
        accent=accent,
        bubble=surface(colors.get("assistant_card_bg"), bg),
        bubbleText=surface(colors.get("assistant_card_text"), text),
        user=surface(colors.get("user_card_bg"), bg),
        userText=surface(colors.get("user_card_text"), text),
        input=surface(colors.get("input_bg_start"), card),
        inputText=surface(colors.get("input_text"), text),
        border=surface(colors.get("border"), card),
        danger=surface(colors.get("syntax_error"), "#dc5050"),
    )


class Bridge(QObject):
    def __init__(self, parent: "Pane"):
        super().__init__(parent)
        self.pane = parent
        self.scan = None

    def cancel_scan(self):
        if self.scan:
            self.scan.cancelled.set()
            self.destroyed.disconnect(self.scan.cancelled.set)
            self.scan = None

    def storage(self, payload):
        if self.pane.side or self.pane.c.closed:
            raise ValueError("请从 Bot 对话中打开空间分析")
        action = payload["action"]
        if action == "choose":
            # 目录只能来自原生选择器，不接受网页或模型传来的路径。
            folder = QFileDialog.getExistingDirectory(self.pane, "分析文件夹空间 · 仅读取名称和大小")
            if not folder or self.pane.c.closed:
                return None
            self.cancel_scan()
            scan = StorageScan(folder)
            self.scan = scan
            self.destroyed.connect(scan.cancelled.set)
            scan.start()
            return scan.snapshot()
        if not self.scan or self.scan.id != payload.get("id"):
            return None
        if action == "stop":
            self.cancel_scan()
            return None
        if action == "status":
            return self.scan.snapshot()
        raise ValueError("未知分析操作")

    @pyqtSlot(dict)
    def photo_finished(self, result):
        self.pane.emit_web("avatarPhoto", result)

    def choose_photo(self, ticket):
        if self.pane.side or not self.pane.isVisible() or self.pane.c.closed:
            return False
        from .avatar import PhotoImport

        name, _ = QFileDialog.getOpenFileName(self.pane, "选择头像", "", "头像图片 (*.png *.jpg *.jpeg *.webp *.gif)")
        pool = QThreadPool.globalInstance()
        if not name or self.pane.c.closed or pool is None:
            return False
        job = PhotoImport(Path(name), ticket)
        job.result.finished.connect(self.photo_finished)
        pool.start(job)
        return True

    @pyqtSlot(str)
    def export_finished(self, message):
        self.pane.emit_web("saved", message)

    def save_file(self, payload):
        if self.pane.side or not self.pane.isVisible() or self.pane.c.closed:
            return False
        from .delivery import Export, source

        path, name = source(self.pane.c, payload)
        output, _ = QFileDialog.getSaveFileName(self.pane, f"另存为 · {path}", name)
        if not output or self.pane.c.closed:
            return False
        dest = Path(output)
        if dest.exists() and dest.samefile(path):
            raise ValueError("已在此位置，请选择其他文件名。")
        pool = QThreadPool.globalInstance()
        if pool is None:
            raise ValueError("无法开始保存，请稍后重试。")
        job = Export(path, dest)
        job.result.finished.connect(self.export_finished)
        pool.start(job)
        return True

    @pyqtSlot(str, result="QString")
    def invoke(self, request):
        try:
            msg = json.loads(request)
            channel, payload = msg["channel"], msg.get("payload") or {}
            if channel == "drifox.hint" and self.pane.side:
                if self.pane.underMouse() and self.pane.compact:
                    title = str(payload.get("title", ""))
                    if title:
                        QToolTip.showText(QCursor.pos(), escape(title), self.pane)
                    else:
                        QToolTip.hideText()
                result = True
            elif channel == "drifox.presentation":
                self.pane.presentation_ready()
                result = True
            elif channel == "drifox.copy":
                clipboard = QGuiApplication.clipboard()
                if not clipboard:
                    raise ValueError("系统剪贴板不可用")
                clipboard.setText(payload["text"])
                result = True
            elif channel in ("team.state", "team.bootstrap"):
                return self.pane.c.api.web_state(channel)
            elif channel == "drifox.skipApproval":
                result = self.pane.toggle_skip()
            elif channel == "drifox.activityView":
                result = self.pane.activity_view(payload)
            elif channel == "drifox.speech":
                result = self.pane.speech_control(payload.get("action"))
            elif channel == "drifox.companion":
                result = self.pane.desktop_companion(payload)
            elif channel == "drifox.storage":
                result = self.storage(payload)
            elif channel == "drifox.avatarPhoto":
                result = self.choose_photo(str(payload.get("ticket", ""))[:80])
            elif channel == "drifox.attach":
                paths, _ = QFileDialog.getOpenFileNames(self.pane, "选择附件")
                result = [self.pane.c.store.attach(Path(name)) for name in paths]
            elif channel == "drifox.saveFile":
                result = self.save_file(payload)
            elif channel == "drifox.export":
                path, _ = QFileDialog.getSaveFileName(self.pane, "导出文件", Path(payload["name"]).name)
                if path:
                    Path(path).write_bytes(payload["text"].encode("utf-8"))
                result = bool(path)
            else:
                result = self.pane.c.api.invoke(channel, payload)
            return json.dumps(dict(ok=True, data=result), ensure_ascii=False)
        except Exception as exc:
            return json.dumps(dict(ok=False, error=str(exc) or "未找到对应的会话或记录。"), ensure_ascii=False)


class Pane(QWidget):
    side = False

    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self.c = controller()
        self.compact = False
        self.view = None
        self.companion = self.speech = None
        self.activity_id = ""
        self.drawer_width = 0
        self.input_height = 0
        self.approval = None
        self.skip_panel = None
        self._loading_hint = None
        self._presentation_ready = False
        self._loading_timer = QTimer(self)
        self._loading_timer.setSingleShot(True)
        self._loading_timer.timeout.connect(self._loading_timeout)
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setSpacing(0)
        self.layout_box.setContentsMargins(0, 0, 0, 0)
        if self.c.fault:
            self.layout_box.addWidget(QLabel(self.c.fault))
            return
        UIEventBus.get_instance().subscribe(EV_THEME_CHANGED, self.refresh_style, plugin_name="system-bot")
        self.c.changed.connect(self.sync)
        self.c.error.connect(self.error)
        self.c.action.connect(self.request)
        if not self.side:
            self.c.progress.connect(self.progress)
            self.c.aside_progress.connect(self.aside_progress)
            self.c.compact_changed.connect(self.set_compact)
            self.compact = self.c.compact

    def set_compact(self, compact):
        if self.side and self.c.compact != compact:
            self.c.compact = compact
            self.c.compact_changed.emit(compact)
        self.compact = compact
        self.emit_web("compact", compact)

    def showEvent(self, a0):
        super().showEvent(a0)
        if self.c.fault or self.c.closed:
            return
        if not self.side:
            self.c.reading = True
        if self.view is not None:
            self.emit_web("compact", self.compact)
            self.emit_web("visible", True)
            self.refresh_style()
            self.sync()
            return
        view = WebView(self if self.side else None)
        if not self.side:
            # 顶部头像可拖出到桌面，挂入布局前排除宿主的移动窗口手势。
            view._exclude_title_drag = True
        self.view = view
        self.layout_box.addWidget(view, 1)
        view.setInputMethodPersistent(True)
        self.channel = QWebChannel(view)
        self.bridge = Bridge(self)
        self.channel.registerObject("piBot", self.bridge)
        view.page().setWebChannel(self.channel)
        self._appearance = self.theme()
        self._show_loading_hint()
        from .avatar import AVATARS

        config = json.dumps(
            dict(
                driSide=self.side,
                driAvatars=AVATARS,
                driVisible=True,
                driTheme=self._appearance,
                driCompact=self.compact,
                driReviewPrompt=REVIEW_PROMPT,
                driMaterialPrompts=MATERIAL_PROMPTS,
            )
        )
        html = (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<style>html,body,#app{height:100%;margin:0;overflow:hidden}</style></head>"
            '<body><div id="app"></div><script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
            f"<script>Object.assign(window,{config})</script>"
            '<script src="channel.js"></script><script src="transcript.js"></script>'
            '<script src="composer.js"></script><script src="tasks.js"></script>'
            '<script src="host.js"></script><script src="activity.js"></script>'
            '<script src="avatar-motion.js"></script>'
            '<script src="panel-controls.js"></script><script src="panel-settings.js"></script>'
            '<script src="panel-conversation.js"></script><script src="panel.js"></script>'
            "</body></html>"
        )
        view.setHtml(html, QUrl.fromLocalFile(str(WEB) + "/"))
        self.sync_approval()

    def _show_loading_hint(self):
        if self.view is None:
            return
        # 原生占位不依赖网页脚本或 Servo 首帧，也不建立额外 WebView。
        hint = self._loading_hint = QLabel("正在加载智能体列表…" if self.side else "正在加载 Bot 对话…", self.view)
        hint.setObjectName("botLoadingHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        hint.setGeometry(self.view.rect())
        self._recolor_loading_hint()
        hint.raise_()
        hint.show()
        self.view.installEventFilter(self)
        self.view.framePresented.connect(self._loading_frame)
        self.view.loadFinished.connect(self._loading_navigation)
        self._loading_timer.start(8000)

    def _recolor_loading_hint(self):
        if self._loading_hint is not None:
            ink = self._appearance[self._appearance["base"]]["text"]
            self._loading_hint.setStyleSheet(f"color: {ink}; background: transparent;")

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        view = self.view
        if (
            view is not None
            and obj is view
            and event is not None
            and event.type() == QEvent.Type.Resize
            and self._loading_hint is not None
        ):
            self._loading_hint.setGeometry(view.rect())
        return super().eventFilter(obj, event)

    def presentation_ready(self):
        """网页的样式已可见；等合成回执再让出原生占位。"""
        if self._loading_hint is None or self.c.closed or self._presentation_ready:
            return
        self._presentation_ready = True
        # 静态页可能已先于桥回执送达最终画面，此后不再发帧。
        self._loading_timer.start(500)

    def _loading_frame(self):
        if self._presentation_ready:
            self._finish_loading_hint()

    def _loading_navigation(self, ok):
        if not ok:
            # 让 Servo 自己的错误页露出来，不把失败伪装为持续加载。
            self._finish_loading_hint()

    def _loading_timeout(self):
        if self._presentation_ready:
            self._finish_loading_hint()
        elif self._loading_hint is not None:
            self._loading_hint.setText("加载时间较长，请稍候…")

    def _finish_loading_hint(self):
        hint, self._loading_hint = self._loading_hint, None
        if hint is None:
            return
        self._loading_timer.stop()
        if self.view is not None:
            self.view.removeEventFilter(self)
            self.view.framePresented.disconnect(self._loading_frame)
            self.view.loadFinished.disconnect(self._loading_navigation)
        hint.hide()
        hint.deleteLater()

    def hideEvent(self, a0):
        self.close_skip()
        if self.speech:
            self.speech.stop()
        if not self.side:
            self.c.reading = False
        self.emit_web("visible", False)
        super().hideEvent(a0)

    def emit_web(self, event, value):
        if self.view is not None and not self.c.closed:
            self.view.page().runJavaScript(f"window.__drifoxEmit?.({json.dumps(event)},{json.dumps(value)})")

    def theme(self) -> dict:
        theme_id = theme_manager.get_current_theme_id()
        light = theme_manager.is_light_theme(theme_id)
        if not theme_manager.get_theme(theme_id):
            theme_id = DEFAULT_LIGHT_THEME if light else DEFAULT_DARK_THEME
        return dict(
            base="light" if light else "dark",
            light=bot_palette(theme_id if light else DEFAULT_LIGHT_THEME, True),
            dark=bot_palette(DEFAULT_DARK_THEME if light else theme_id, False),
        )

    def refresh_style(self, *_):
        if self.view is None or self.c.closed or not self.isVisible():
            return
        appearance = self.theme()
        if getattr(self, "_appearance", None) != appearance:
            self._appearance = appearance
            self._recolor_loading_hint()
            self.emit_web("theme", appearance)
            if self.approval:
                self.approval.recolor(appearance)
            if self.skip_panel:
                self.skip_panel.recolor(appearance)

    def sync(self):
        if self.isVisible() and not self.c.fault:
            self.sync_approval()
            from .api import selection

            self.emit_web("sync", selection(self.c.current))

    def error(self, text):
        self.emit_web("error", text)

    def aside_progress(self, card):
        if self.isVisible() and self.c.current["id"] == card["targetId"]:
            self.emit_web("aside", card)

    def progress(self, key, changed):
        turn = self.c.active.get(key)
        if self.isVisible() and turn and self.c.current["id"] == turn.job.get("targetId", key):
            from .api import live_rows

            rows = live_rows(self.c.current, self.c.active[key].job, self.c.pending.get(key, ()), changed)
            for row in rows:
                if row.pop("aside", False):
                    row["who"] = "侧问 · " + row["who"]
            self.emit_web("progress", dict(id=self.c.current["id"], rows=rows))

    def request(self, payload):
        if self.side or payload.get("button") == "navigate":
            if self.side and payload.get("button") == "navigate" and self.isVisible():
                self.emit_web("navigate", payload)
            return
        if payload.get("button") in {"coding", "toggle-sidebar", "workspace"}:
            from drifox_zero.sdk import CHAT_TAB_ID, TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm and payload["button"] == "toggle-sidebar":
                tm._toggle_sidebar_from_handle()
            elif tm and payload["button"] == "workspace":
                tm.set_workbench_visible(True)
            elif tm:
                tm.titleBar.set_active_tab(CHAT_TAB_ID)
                tm._on_titlebar_tab_clicked(CHAT_TAB_ID)
        else:
            if self.view is not None:
                self.view.setFocus()
            self.emit_web("action", payload)

    def speech_control(self, action):
        if self.side or not self.isVisible() or self.c.closed or self.c.fault or self.c.current is not self.c.primary:
            return False
        if not self.speech:
            from .speech import Speech

            self.speech = Speech(self)
        return self.speech.control(action)

    def desktop_companion(self, payload):
        if self.side or not self.isVisible() or self.c.closed or self.c.fault:
            return False
        action = payload.get("action")
        if action not in {"toggle", "drag", "avatar"}:
            return False
        if not self.companion:
            if action == "avatar":
                return False
            from .companion import Companion

            self.companion = Companion(self)
        asset = str(payload.get("asset") or "")
        color = str(payload.get("color") or "")
        if action == "avatar":
            self.companion.set_picture(asset, color)
            self.companion.update()
        elif action == "toggle" and self.companion.isVisible():
            self.companion.hide()
        else:
            self.companion.present(action == "drag", asset, color)
        return self.companion.isVisible()

    def companion_visibility(self, visible):
        self.emit_web("companion", visible)

    def open_primary(self):
        if self.c.closed or self.c.closing or self.c.fault:
            return
        from drifox_zero.sdk import TabManagerWindow

        window = self.window()
        if window is None:
            return
        if window.isMinimized():
            window.showNormal()
        if window.isHidden():
            window.show()
        if not self.isVisible() and (manager := TabManagerWindow.get_instance()):
            manager.activate_registered_titlebar_tab("system-bot")
        if self.c.current is not self.c.primary:
            self.c.select(self.c.primary)
        self.request({"button": "main"})
        if QGuiApplication.platformName() != "offscreen":
            window.raise_()
            window.activateWindow()

    def toggle_skip(self):
        if self.side or not self.isVisible() or self.c.closed or self.c.fault:
            return False
        if self.c.skip_approval:
            self.c.set_skip_approval(False)
        elif self.skip_panel:
            self.close_skip()
        else:
            self.skip_panel = EnableSkip(self)
            self.position_approval()
            self.skip_panel.show()
            self.skip_panel.raise_()
        return True

    def close_skip(self):
        if self.skip_panel:
            self.skip_panel.hide()
            self.skip_panel.deleteLater()
            self.skip_panel = None

    def activity_view(self, payload):
        if self.side or self.c.closed or self.c.fault:
            return False
        key = str(payload.get("id") or "")
        if key != self.c.current["id"]:
            return False
        self.activity_id = str(payload.get("activityId") or "")
        if self.speech:
            self.speech.changed()
        self.drawer_width = max(0, min(self.width(), int(payload.get("drawer", 0))))
        self.input_height = max(0, min(self.height() // 2, int(payload.get("composer", 0))))
        self.sync_approval()
        self.position_approval()
        return True

    def sync_approval(self):
        if self.side or self.view is None:
            return
        if self.c.skip_approval:
            self.close_skip()
        key = self.c.current["id"]
        if self.c.current is not self.c.primary:
            self.activity_id = ""
            self.drawer_width = self.input_height = 0
        pending = [
            (slot, r)
            for slot, turn in self.c.running(key).items()
            if not self.activity_id or turn.job.get("activityId") == self.activity_id
            for r in self.c.pending.get(slot, ())
            if "card" not in r
        ]
        if self.drawer_width and self.width() - self.drawer_width < 325:
            pending = []
        if self.approval:
            if pending and self.approval.request is pending[0][1]:
                self.approval.update_count(len(pending))
                return
            self.approval.hide()
            self.approval.deleteLater()
            self.approval = None
        if pending:
            self.approval = Approval(self, *pending[0], len(pending))
            self.position_approval()
            self.approval.show()
            self.approval.raise_()
            if self.skip_panel:
                self.skip_panel.raise_()

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self.position_approval()

    def position_approval(self):
        if self.skip_panel:
            width = min(334, max(1, self.width() - 24))
            self.skip_panel.setGeometry(self.width() - width - 12, 54, width, self.skip_panel.heightForWidth(width))
        if self.approval:
            available = max(1, self.width() - self.drawer_width)
            width = min(620, available)
            height = self.approval.heightForWidth(width)
            if height < 0:
                height = self.approval.sizeHint().height()
            gap = self.input_height if self.height() >= self.input_height + height else 0
            self.approval.setGeometry((available - width) // 2, max(0, self.height() - gap - height), width, height)


class Chat(Pane):
    pass


class Sidebar(Pane):
    side = True

    def __init__(self, parent=None, context=None):
        super().__init__(parent, context)
        self.panel = (context or {}).get("panel")
        self.auto_rail = self.expanded = False
        if self.panel is not None:
            self.c.shutting_down.connect(self.restore_rail)

    def showEvent(self, a0):
        super().showEvent(a0)
        if self.panel is not None:
            QTimer.singleShot(0, self.prefer_rail)

    def prefer_rail(self):
        # 只有一个入口时给主对话让出空间。已配置团队，或用户主动展开过，就保持原布局。
        if (
            self.c.fault
            or self.c.closed
            or self.c.closing
            or self.expanded
            or self.compact
            or self.panel is None
            or not self.isVisible()
            or self.panel.active_titlebar_list_id != "system-bot"
            or len(self.c.store.targets) != 1
        ):
            return
        window = self.panel.window()
        if not hasattr(window, "_on_sidebar_toggled") or getattr(window, "_left_card_area_active", lambda: False)():
            return
        self.auto_rail = True
        self.panel.set_collapsed(True)
        window._on_sidebar_toggled(True, animate=False, auto=True)

    def set_compact(self, compact):
        if self.auto_rail and not compact:
            self.auto_rail = False
            self.expanded = True
        super().set_compact(compact)

    def hideEvent(self, a0):
        if self.panel is not None and self.auto_rail and self.panel.active_titlebar_list_id != "system-bot":
            self.restore_rail()
        super().hideEvent(a0)

    def restore_rail(self):
        if not self.auto_rail or self.panel is None:
            return
        self.auto_rail = False
        # 只恢复本次为 Bot 自动让出的宽度，不写宿主的侧栏偏好。
        window = self.panel.window()
        if not hasattr(window, "_on_sidebar_toggled") or getattr(window, "_left_card_area_active", lambda: False)():
            return
        self.panel.set_collapsed(False)
        window._on_sidebar_toggled(False, animate=False, auto=True)
