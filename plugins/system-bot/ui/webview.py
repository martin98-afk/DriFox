"""原版 PI Bot Web UI。两个页面使用同一个 Python 会话和任务控制器。"""

import json
from functools import lru_cache
from html import escape
from pathlib import Path

from PyQt5.QtCore import QObject, QTimer, QUrl, pyqtSlot
from PyQt5.QtGui import QCursor, QGuiApplication
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QPlainTextEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from app.plugins.sdk import WebView
from app.utils.theme_manager import theme_manager

from . import controller
from .api import live_rows, selection

WEB = Path(__file__).resolve().parents[1] / "web"


@lru_cache(maxsize=1)
def document():
    scripts = "\n".join(
        (WEB / file).read_text(encoding="utf-8") for file in ("channel.js", "transcript.js", "host.js", "panel.js")
    )
    return scripts.replace("</script>", r"<\/script>")


class Bridge(QObject):
    def __init__(self, parent: "Pane"):
        super().__init__(parent)
        self.pane = parent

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
            elif channel == "drifox.copy":
                clipboard = QGuiApplication.clipboard()
                if not clipboard:
                    raise ValueError("系统剪贴板不可用")
                clipboard.setText(payload["text"])
                result = True
            elif channel == "drifox.attach":
                paths, _ = QFileDialog.getOpenFileNames(self.pane, "选择附件")
                result = [self.pane.c.store.attach(Path(name)) for name in paths]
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
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(0, 0, 0, 0)
        if self.c.fault:
            self.layout_box.addWidget(QLabel(self.c.fault))
            return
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
            self.sync()
            return
        view = WebView(self)
        self.view = view
        self.layout_box.addWidget(view)
        view.setInputMethodPersistent(True)
        self.channel = QWebChannel(view)
        self.bridge = Bridge(self)
        self.channel.registerObject("piBot", self.bridge)
        view.page().setWebChannel(self.channel)
        config = json.dumps(dict(driSide=self.side, driVisible=True, driTheme=self.theme(), driCompact=self.compact))
        html = (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<style>html,body,#app{height:100%;margin:0;overflow:hidden}</style></head>"
            '<body><div id="app"></div><script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
            "<script>Object.assign(window," + config + ");\n" + document() + "</script></body></html>"
        )
        view.setHtml(html, QUrl.fromLocalFile(str(WEB) + "/"))

    def hideEvent(self, a0):
        if not self.side:
            self.c.reading = False
        self.emit_web("visible", False)
        super().hideEvent(a0)

    def emit_web(self, event, value):
        if self.view is not None and not self.c.closed:
            self.view.page().runJavaScript(f"window.__drifoxEmit?.({json.dumps(event)},{json.dumps(value)})")

    def theme(self):
        return "light" if theme_manager.is_light_theme() else "dark"

    def refresh_style(self, *_):
        self.emit_web("theme", self.theme())

    def sync(self):
        if self.isVisible() and not self.c.fault:
            self.emit_web("sync", selection(self.c.current))

    def error(self, text):
        self.emit_web("error", text)

    def aside_progress(self, card):
        if self.isVisible() and self.c.current["id"] == card["targetId"]:
            self.emit_web("aside", card)

    def progress(self, key):
        if self.isVisible() and self.c.current["id"] == key and key in self.c.active:
            rows = live_rows(self.c.current, self.c.active[key].job)
            for row in rows:
                if row.pop("aside", False):
                    row["who"] = "侧问 · " + row["who"]
            self.emit_web("progress", dict(id=key, rows=rows))

    def request(self, payload):
        if self.side or payload.get("button") == "navigate":
            if self.side and payload.get("button") == "navigate" and self.isVisible():
                self.emit_web("navigate", payload)
            return
        if payload.get("button") in {"coding", "toggle-sidebar", "workspace"}:
            from app.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow

            tm = TabManagerWindow.get_instance()
            if tm and payload["button"] == "toggle-sidebar":
                tm._toggle_sidebar_from_handle()
            elif tm and payload["button"] == "workspace":
                tm.set_workbench_visible(True)
            elif tm:
                tm.titleBar.set_active_tab(CHAT_TAB_ID)
                tm._on_titlebar_tab_clicked(CHAT_TAB_ID)
        elif payload.get("button") == "review":
            QTimer.singleShot(0, self.review)
        else:
            if self.view is not None:
                self.view.setFocus()
            self.emit_web("action", payload)

    def review(self):
        key = self.c.current["id"]
        request = next((r for r in self.c.pending.get(key, []) if "card" not in r), None)
        if not request:
            return
        d = QDialog(self)
        d.setWindowTitle(request["bot"] + " · " + request["name"])
        layout = QVBoxLayout(d)
        prompt = QPlainTextEdit(request["detail"])
        prompt.setReadOnly(True)
        layout.addWidget(prompt)
        buttons = QDialogButtonBox(d)
        reject = buttons.addButton("拒绝", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.addButton("仅允许这一次", QDialogButtonBox.ButtonRole.AcceptRole)
        if reject is not None:
            reject.setDefault(True)
        buttons.accepted.connect(d.accept)
        buttons.rejected.connect(d.reject)
        layout.addWidget(buttons)
        d.resize(530, 330)
        ok = d.exec_()
        self.c.answer(key, request, True if ok else None)
        d.deleteLater()


class Chat(Pane):
    pass


class Sidebar(Pane):
    side = True
