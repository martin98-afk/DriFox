"""灵感位直接承载试用控件。试用期间的注册和安装由宿主能力处理。"""

from __future__ import annotations

import json
from pathlib import Path
import traceback

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from app.plugins.sdk import theme_manager


class PreviewTrack:
    def __init__(self, session):
        self.session = session
        self.folder = session.folder
        self.brief = ""
        self.placement = ""
        self.together = True
        self.signal = ""
        self.loaded_signal = ""
        self.entry = ""
        self.error = ""

    def scan(self) -> bool:
        path = self.folder / "ready.json"
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
                return False
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict):
                return False
            signal = data.get("revision")
            if not signal or not isinstance(signal, str) or signal == self.signal:
                return False
            self.signal = signal
            self.entry = str(data.get("entry") or "")
            self.error = str(data.get("error") or "")
            return True
        except OSError, ValueError:
            return False

    def status(self) -> dict:
        return {
            "id": self.folder.name,
            "brief": self.brief,
            "placement": self.placement,
            "together": self.together,
            "signal": self.signal if self.signal != self.loaded_signal else "",
            "version": len(self.session.revisions),
            "plugin": self.session.plugin,
            "installed": self.session.installed,
            "liked": self.session.liked,
        }


def _label(text: str = "") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class TrialPanel(QWidget):
    """原生和 Web 页面都挂到同一块内容区。切回列表时暂存当前控件。"""

    def __init__(self, hub):
        super().__init__(hub)
        self.hub = hub
        self.track = None
        self.content = None
        self.widget = None
        self.error = ""
        self._attempt = 0
        self._checking = QTimer(self)
        self._checking.setInterval(150)
        self._checking.timeout.connect(self._check_web)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(10, 10, 10, 10)
        self._layout.setSpacing(8)
        self.top = QWidget(self)
        self.top.setObjectName("trialTop")
        row = QHBoxLayout(self.top)
        row.setContentsMargins(6, 6, 6, 6)
        self.back = QPushButton("返回", self)
        self.title = _label()
        self.retry = QPushButton("重载", self)
        row.addWidget(self.back)
        row.addWidget(self.title, 1)
        row.addWidget(self.retry)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._layout.addWidget(self.top)
        self.notice = _label()
        self._layout.addWidget(self.notice)
        self.controls = QHBoxLayout()
        self.edit = QPushButton("再改改", self)
        self.like = QPushButton("☆ 喜欢", self)
        self.install = QPushButton("安装", self)
        for button in (self.edit, self.like, self.install):
            button.setMinimumWidth(0)
            self.controls.addWidget(button, 1)
        self._layout.addLayout(self.controls)
        self.back.clicked.connect(self.leave)
        self.retry.clicked.connect(lambda: self.load(self.track))
        self.edit.clicked.connect(self.revise)
        self.like.clicked.connect(self.favorite)
        self.install.clicked.connect(self.review)
        self.reviewing = False
        self.refresh_style()
        self.hide()

    def refresh_style(self):
        dark = not theme_manager.is_light_theme()
        text = "#eff1f6" if dark else "#1b2942"
        accent = "#99baff" if dark else "#275fcb"
        self.top.setStyleSheet(
            "QWidget#trialTop {background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            "stop:0 #3556a3,stop:1 #162746); border-radius:12px;}"
            "QLabel {color:#ffffff; background:transparent; font-weight:600; font-size:14px;}"
            "QPushButton {color:#ffffff; background:rgba(255,255,255,28); border:none;"
            "border-radius:8px; padding:6px 9px; font-size:13px;}"
            "QPushButton:hover, QPushButton:focus {background:rgba(255,255,255,55);}"
        )
        self.notice.setStyleSheet(
            f"color:{text}; background:rgba(110,139,220,22); padding:10px; border-radius:10px; font-size:13px;"
        )
        for button in (self.edit, self.like, self.install):
            fg, bg = ("#fff", "#295ed5") if button is self.install else (text, "rgba(120,140,175,24)")
            button.setStyleSheet(
                f"QPushButton {{color:{fg}; background:{bg}; border:1px solid transparent;"
                "border-radius:9px; padding:8px 1px; font-size:13px; font-weight:500;}"
                f"QPushButton:hover, QPushButton:focus {{border-color:{accent};}}"
                f"QPushButton:disabled {{color:{accent}; background:rgba(110,135,180,22);}}"
            )
        if self.error and self.content:
            self.content.setStyleSheet(
                f"color:{text}; background:rgba(220,90,68,12); padding:12px;"
                "border:1px solid rgba(220,90,68,74); border-radius:10px; font-size:14px;"
            )
        if self.widget and callable(getattr(self.widget, "refresh_style", None)):
            try:
                self.widget.refresh_style()
            except Exception as exc:
                self.fail(f"刷新主题时出错\n{exc}")

    def reset(self):
        if self.reviewing:
            self.cancel_review()
        self._checking.stop()
        self._attempt += 1
        self.widget = None
        if self.content:
            self._layout.removeWidget(self.content)
            self.content.hide()
            self.content.deleteLater()
            self.content = None
        if self.track:
            self.track.session.close()
        self.track = None

    def leave(self):
        if self.reviewing:
            self.cancel_review()
        self.hide()
        if self.hub.view:
            self.hub.view.show()
        self.hub.refresh()

    def load(self, track, *, announced=False):
        self.reset()
        self.track = track
        track.loaded_signal = track.signal
        self.error = ""
        self.reviewing = False
        self.retry.setText("重载")
        self.notice.hide()
        self.edit.setText("再改改")
        self.install.setText("安装" if track.session.baseline is None else "更新")
        self.install.setDisabled(True)
        self.like.setText("☆ 喜欢")
        self.like.setDisabled(True)
        self.install.show()
        self.like.show()
        self.content = QWidget(self)
        slot = QVBoxLayout(self.content)
        slot.setContentsMargins(0, 0, 0, 0)
        self._layout.insertWidget(1, self.content, 1)
        if self.hub.view:
            self.hub.view.hide()
        self.show()
        try:
            if announced and track.error:
                raise ValueError(track.error)
            widget = track.session.load(self.content, entry=track.entry)
            self.widget = widget
            slot.addWidget(widget)
            if hasattr(widget, "closed"):
                widget.closed.connect(self.leave)
            widget.show()
            if track.session.ready is None:
                self._watch_web(widget)
            else:
                self._ready()
        except (Exception, SystemExit) as exc:
            self.fail(self._diagnostic(exc))

    def _diagnostic(self, exc):
        frames = []
        for frame in traceback.extract_tb(exc.__traceback__):
            file = Path(frame.filename)
            if self.track and file.is_relative_to(self.track.folder) and "ui" in file.parts:
                relative = "/".join(file.parts[file.parts.index("ui") :])
                frames.append(f"{relative} · 第 {frame.lineno} 行 · {frame.name}\n{frame.line or ''}")
        detail = "".join(traceback.format_exception_only(exc)).strip()
        return "\n\n".join([detail, *reversed(frames)])[:4500]

    def _watch_web(self, widget):
        self.title.setText("正在加载…")
        self._ticks = 0
        self._web_error = ""
        # WebChannel 在 Qt 槽中异步调用 on_ready。只保护试用实例首次 build，避免异常越过槽边界。
        ready = getattr(widget, "on_ready", None)
        if callable(ready):

            def start():
                if self.widget is not widget:
                    return
                widget.on_ready = ready
                try:
                    ready()
                except (Exception, SystemExit) as exc:
                    self._web_error = self._diagnostic(exc)

            widget.on_ready = start
        self._checking.start()

    def _check_web(self):
        if not self.isVisible():
            return
        if self._web_error:
            self.fail(self._web_error)
            return
        self._ticks += 1
        if self._ticks >= 40:
            self.fail("ui/view.js 未显示内容，请检查脚本、#root 和 WebView 连接。")
            return
        widget = self.widget
        if not widget or widget.view is None:
            return
        attempt = self._attempt

        def checked(result):
            if attempt != self._attempt or not self._checking.isActive():
                return
            if self._web_error:
                self.fail(self._web_error)
            elif isinstance(result, list) and result:
                line = result[1] if len(result) > 1 else None
                where = f" · 第 {int(line)} 行" if isinstance(line, (int, float)) and line > 0 else ""
                self.fail(f"ui/view.js{where} 载入失败\n{result[0]}")
            elif widget._ready and result:
                self._ready()

        widget.view.page().runJavaScript(
            "window.__trialLoadError || !!document.querySelector('#root')?.childNodes.length", checked
        )

    def _ready(self):
        self._checking.stop()
        if self.track is None:
            return
        self.track.session.mark_ready()
        self.title.setText(f"试用 · 第 {len(self.track.session.revisions)} 版")
        self.install.setEnabled(True)
        self.like.setEnabled(True)

    def fail(self, reason):
        track = self.track
        self.reset()
        self.track = track
        self.error = reason
        self.title.setText("加载失败")
        self.like.hide()
        self.install.hide()
        self.edit.setText("让 AI 修复")
        self.notice.hide()
        self.retry.setText("重试")
        details = QPlainTextEdit(self)
        details.setReadOnly(True)
        details.setPlainText(reason)
        self.content = details
        self.refresh_style()
        self._layout.insertWidget(1, details, 1)

    def favorite(self):
        if self.track is None:
            return
        self.track.session.liked = len(self.track.session.revisions)
        self.like.setText("★ 已选")
        self.like.setDisabled(True)
        self.title.setText("★★★  已选中")

    def revise(self):
        if self.reviewing:
            self.cancel_review()
            return
        self.leave()
        self.hub.run_js("studio.revise(true)" if self.error else "studio.revise()")

    def review(self):
        if self.track is None:
            return
        session = self.track.session
        revision = session.ready
        if not revision:
            return
        if not self.reviewing:
            self.reviewing = True
            action = "更新已安装的" if session.baseline is not None else "安装到用户插件目录"
            permissions = "、".join(revision.capabilities) or "无"
            self.notice.setText(f"{action} {session.plugin}？\n声明的能力为 {permissions}。确认后会加载正式版本。")
            self.notice.show()
            self.install.setText("确认安装")
            self.edit.setText("取消")
            self.like.hide()
            return
        self.cancel_review()
        try:
            session.install()
        except Exception as exc:
            self.notice.setText(f"安装未完成\n{exc}")
            self.notice.show()
            return
        self.install.setText("已安装")
        self.install.setDisabled(True)
        self.notice.setText(f"{session.plugin} 已安装，返回插件列表即可打开。")
        self.notice.show()
        self.hub.refresh()

    def cancel_review(self):
        if self.track is None:
            return
        self.reviewing = False
        self.notice.hide()
        self.edit.setText("再改改")
        self.install.setText("安装" if self.track.session.baseline is None else "更新")
        self.like.show()
