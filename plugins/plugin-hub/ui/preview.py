"""灵感位直接承载试用控件。试用期间的注册和安装由宿主能力处理。"""

from __future__ import annotations

import json
from pathlib import Path
import traceback
from uuid import uuid4

from PyQt5.QtCore import QFileSystemWatcher, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPalette
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from drifox_zero.sdk import theme_manager

from .feedback import FeedbackBar
from .studio import PLACEMENTS
from .trial_icons import icon


class PreviewTrack:
    def __init__(self, session):
        self.session = session
        self.folder = session.folder
        self.alias = ""
        self.interruption = ""
        self.brief = ""
        self.placement = ""
        self.together = True
        self.signal = ""
        self.loaded_signal = ""
        self.entry = ""
        self.error = ""
        self.hint = ""
        self.changes = ""
        self.title = ""
        self.waiting = True
        self.progress = ""
        self.decision = ""
        self.progress_id = ""
        self.selection = None
        self.started = False
        self.failed = False
        self.live = False
        self.restored = False
        self.deferred = False
        self._saved = None

    _fields = (
        "alias",
        "interruption",
        "brief",
        "placement",
        "together",
        "title",
        "entry",
        "loaded_signal",
        "live",
        "waiting",
        "started",
        "failed",
        "decision",
        "progress_id",
        "progress",
        "selection",
    )

    @classmethod
    def resume(cls, session):
        track = cls(session)
        for key in cls._fields:
            if key not in session.record:
                continue
            value = session.record[key]
            if key == "selection":
                if isinstance(value, dict) and all(isinstance(value.get(k), str) for k in ("question", "selected")):
                    track.selection = {k: value[k] for k in ("question", "selected")}
            elif type(value) is type(getattr(track, key)):
                setattr(track, key, value)
        track.scan()
        # 已有记录时用保存的进度，未提交的旧任务则读取上一次制作提示。
        if session.record.get("progress_id") and track.signal == track.loaded_signal:
            track.progress = session.record.get("progress", "")
        track.scan_progress()
        track.check_work()
        track.restored = True
        track.deferred = True
        return track

    def save(self, *, touch=False):
        meta = {key: getattr(self, key) for key in self._fields}
        stamp = (meta, self.session.plugin, len(self.session.revisions), self.session.installed, self.session.liked)
        if not touch and stamp == self._saved:
            return
        try:
            self.session.remember(meta)
            self._saved = stamp
        except OSError, ValueError:
            pass

    def check_work(self):
        if self.started:
            return
        try:
            self.started = any(p.is_dir() and not p.name.startswith(".") for p in self.session.work.iterdir())
        except OSError:
            pass

    def scan_progress(self) -> bool:
        path = self.folder / "progress.json"
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
                return False
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict) or data.get("base") != self.signal:
                return False
            key, message = data.get("id"), data.get("message")
            if not isinstance(key, str) or not key or key == self.progress_id or not isinstance(message, str):
                return False
            self.progress_id = key
            self.progress = message.strip()[:60]
            self.decision = str(data.get("decision") or "")[:45] or self.decision
            self.waiting = True
            return True
        except OSError, ValueError, RecursionError:
            return False

    def scan(self) -> bool:
        path = self.folder / "ready.json"
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
                return False
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict):
                return False
            signal = data.get("revision")
            if not signal or not isinstance(signal, str) or signal == self.signal:
                return False
            self.progress = ""
            self.deferred = False
            self.interruption = ""
            self.signal = signal
            self.entry = str(data.get("entry") or "")
            self.error = str(data.get("error") or "")
            self.hint = str(data.get("hint") or "")[:90]
            self.changes = str(data.get("changes") or "")[:90]
            return True
        except OSError, ValueError:
            return False

    def report(self, error=""):
        """仅反馈启动状态和显式选择，不读取试用插件内的输入。"""
        if not self.loaded_signal or self.loaded_signal != self.signal:
            return
        result = {"revision": self.loaded_signal, "ok": not error, "error": error[:4500]}
        if self.live:
            result["live"] = True
        if self.selection and not error:
            result["choice"] = self.selection
        try:
            if self.folder.resolve() != self.folder:
                return
            tmp = self.folder / (".result-" + uuid4().hex)
            tmp.write_bytes(json.dumps(result, ensure_ascii=False).encode())
            tmp.replace(self.folder / "result.json")
        except OSError:
            pass

    def status(self) -> dict:
        return {
            "id": self.folder.name,
            "restored": self.restored,
            "live": self.live,
            "deferred": self.deferred,
            "brief": self.brief,
            "alias": self.alias,
            "interruption": self.interruption,
            "placement": self.placement,
            "together": self.together,
            "signal": self.signal if self.signal != self.loaded_signal else "",
            "version": len(self.session.revisions),
            "plugin": self.title or self.session.plugin,
            "waiting": self.waiting,
            "progress": self.progress,
            "decision": self.decision,
            "started": self.started,
            "failed": self.failed,
            "installed": self.session.installed,
            "liked": self.session.liked,
        }


def _label(text: str = "") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class _PreviewWatch:
    """只监听正在试用的作品。原子保存会让系统移除文件监听，因此也监听父目录并补齐。"""

    def __init__(self, panel):
        self.panel = panel
        self.files = QFileSystemWatcher(panel)
        self.delay = QTimer(panel)
        self.delay.setSingleShot(True)
        self.delay.setInterval(260)
        self.delay.timeout.connect(self._reload)
        self.files.fileChanged.connect(self._queue)
        self.files.directoryChanged.connect(self._queue)
        self.fallback = QTimer(panel)
        self.fallback.setInterval(1000)
        self.fallback.timeout.connect(self._verify)
        self.stamp = {}
        self._remaining = iter(())
        self._partial = False

    def _queue(self):
        self.delay.start()

    def stop(self):
        self.delay.stop()
        self.fallback.stop()
        paths = self.files.files() + self.files.directories()
        if paths:
            self.files.removePaths(paths)

    def sync(self) -> bool:
        self.delay.stop()
        track = self.panel.track
        if not track or not self.panel.isVisible() or track.session.installed:
            self.stop()
            return False
        work = track.session.work
        stamp = {}
        wanted = set()
        try:
            if work.resolve() != work:
                raise ValueError("工作目录已改变")
            wanted.add(str(work))
            # request.json 的进度和回执由面板处理，不触发插件重建。
            for root in work.iterdir():
                if root.name.startswith(".") or not root.is_dir():
                    continue
                if root.is_symlink() or root.is_junction():
                    stamp[root] = None
                    continue
                wanted.add(str(root))
                for folder, dirs, names in root.walk():
                    for name in dirs.copy():
                        path = folder / name
                        if name in ("__pycache__", ".git") or path.is_symlink() or path.is_junction():
                            dirs.remove(name)
                            if name != "__pycache__":
                                stamp[path] = None
                            continue
                        wanted.add(str(path))
                    for name in names:
                        if name.endswith(".pyc"):
                            continue
                        path = folder / name
                        if path.is_symlink() or not path.is_file():
                            stamp[path] = None
                            continue
                        info = path.stat()
                        stamp[path] = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                        wanted.add(str(path))
        except OSError, ValueError:
            stamp[work] = None
        current = set(self.files.files() + self.files.directories())
        if stale := current - wanted:
            self.files.removePaths(list(stale))
        missing = wanted - current
        self._partial = not wanted or bool(missing and self.files.addPaths(list(missing)))
        if not self.fallback.isActive():
            self.fallback.start()
        changed, self.stamp = stamp != self.stamp, stamp
        self._remaining = iter(stamp.items())
        return changed

    def _verify(self):
        # 原子替换后 Qt 可能仍报告已在监听，但后续原地写入没有信号。仅在可见时
        # 轮查一小批文件的元数据，检测到变化再走正常去抖、内容比对和加载流程。
        if self.delay.isActive():
            return
        if self._partial:
            self._reload()
            return
        for _ in range(32):
            item = next(self._remaining, None)
            if item is None:
                self._remaining = iter(self.stamp.items())
                break
            path, previous = item
            if previous is None:
                continue
            try:
                info = path.lstat()
                if previous == (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
                    continue
            except OSError:
                pass
            self._queue()
            break

    def _reload(self):
        # 文件和交付信号可能在同一轮事件中到达，优先使用带操作提示的提交。
        self.panel.hub._check_previews()
        if not self.sync():
            return
        track = self.panel.track
        if track and not track.session.matches_work(track.entry):
            self.panel.load(track, live=True)


class _TrialName(QLabel):
    """标题可用宽度也会因版本标签或安装确认变化。"""

    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setObjectName("trialName")
        self.set_name("")

    def set_name(self, title):
        self.setToolTip(title)
        self.setVisible(bool(title))
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self.toolTip(), Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, a0):  # noqa: N802
        super().resizeEvent(a0)
        self._elide()


class TrialPanel(QWidget):
    """原生和 Web 页面都挂到同一块内容区。切回列表时暂存当前控件。"""

    leave_requested = pyqtSignal()

    def __init__(self, hub):
        super().__init__(hub)
        self.hub = hub
        self.track = None
        self.content = None
        self.widget = None
        self.error = ""
        self._mark_on_ready = False
        self._suppress_leave_signal = False
        self._attempt = 0
        self._probe = None
        self._play_state = None
        self._state_notice = ""
        self._watch = _PreviewWatch(self)
        self._autosave = QTimer(self)
        self._autosave.setInterval(1200)
        self._autosave.timeout.connect(self._checkpoint)
        self._checking = QTimer(self)
        self._checking.setInterval(150)
        self._checking.timeout.connect(self._check_web)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(10, 10, 10, 10)
        self._layout.setSpacing(8)
        self.top = QWidget(self)
        self.top.setObjectName("trialTop")
        row = QHBoxLayout(self.top)
        row.setContentsMargins(0, 0, 0, 7)
        row.setSpacing(4)
        self.back = QPushButton()
        self.back.setFixedSize(28, 30)
        self.name = _TrialName()
        self.title = _label()
        self.title.setWordWrap(False)
        self.retry = QPushButton("重载")
        row.addWidget(self.back)
        row.addWidget(self.name, 1)
        row.addWidget(self.title)
        row.addStretch(0)
        row.addWidget(self.retry)
        self.toolbar = QWidget()
        actions = QHBoxLayout(self.toolbar)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(1)
        self.reload = QPushButton()
        self.like = QPushButton()
        self.adjust = QPushButton()
        for button in (self.reload, self.like, self.adjust):
            button.setFixedSize(28, 30)
            actions.addWidget(button)
        row.addWidget(self.toolbar)
        self.top_row = row
        self._layout.addWidget(self.top)
        self.choice_panel = QWidget(self)
        group = QVBoxLayout(self.choice_panel)
        group.setContentsMargins(0, 0, 0, 0)
        group.setSpacing(6)
        self.question = _label()
        group.addWidget(self.question)
        options = QHBoxLayout()
        options.setSpacing(5)
        self.options = []
        for i in range(3):
            button = QPushButton()
            button.setCheckable(True)
            button.setMinimumWidth(0)
            button.clicked.connect(lambda _, index=i: self.choose(index))
            options.addWidget(button, 1)
            self.options.append(button)
        group.addLayout(options)
        self.choice_panel.hide()
        self._layout.addWidget(self.choice_panel)
        self.notice = _label()
        self._layout.addWidget(self.notice)
        self.feedback = FeedbackBar(self)
        self._layout.addWidget(self.feedback)
        self.controls = QHBoxLayout()
        self.edit = QPushButton("更多调整", self)
        self.install = QPushButton("安装", self)
        self.install.setFixedSize(76, 30)
        self.top_row.addWidget(self.install)
        self.edit.hide()
        self.like.hide()
        self.retry.hide()
        self.controls.addWidget(self.edit, 1)
        self._layout.addLayout(self.controls)
        self.reload.clicked.connect(self.retry.click)
        self.adjust.clicked.connect(self.revise)
        self.back.clicked.connect(self.leave)
        self.retry.clicked.connect(lambda: self.load(self.track))
        self.edit.clicked.connect(self.revise)
        self.like.clicked.connect(self.favorite)
        self.install.clicked.connect(self.review)
        self._confirm_install = None
        self.refresh_style()
        self.hide()

    def _heading(self):
        title = self.name.toolTip()
        self.title.setVisible(not title or self.width() >= 324)
        self.top_row.setStretch(3, 0 if title else 1)

    def resizeEvent(self, a0):  # noqa: N802
        super().resizeEvent(a0)
        self._heading()

    def _favorite_icon(self):
        chosen = bool(
            self.track
            and self.track.session.liked
            and not self.track.live
            and self.track.session.liked == len(self.track.session.revisions)
        )
        icon(
            self.like,
            "star",
            "已选为喜欢的版本" if chosen else "喜欢这个版本",
            "#efa826" if chosen else self.muted,
            filled=chosen,
        )

    def refresh_style(self):
        dark = not theme_manager.is_light_theme()
        text = "#eff1f6" if dark else "#1b2942"
        accent = "#99baff" if dark else "#275fcb"
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor("#20222a" if dark else "#f8f9fb"))
        self.setPalette(pal)
        self.setAutoFillBackground(True)
        self.muted = "#b4bfd4" if dark else "#596984"
        self.feedback.style_bar(text, accent, dark)
        icon(self.back, "back", "返回", text, 19)
        icon(self.reload, "reload", "重载预览", self.muted)
        icon(self.adjust, "adjust", "更多调整", self.muted)
        self._favorite_icon()
        self.top.setStyleSheet(
            "QWidget#trialTop {background:transparent; border-bottom:1px solid rgba(123,143,174,48);}"
            f"QLabel {{color:{self.muted}; background:transparent;font-size:12px;padding:0 4px;}}"
            f"QLabel#trialName {{color:{text};font-weight:600;font-size:15px;padding:0;}}"
            f"QPushButton {{color:{text}; background:transparent;border:none;"
            "border-radius:8px; padding:4px; font-size:13px;}"
            "QPushButton:hover, QPushButton:focus {background:rgba(117,145,192,34);}"
        )
        self.choice_panel.setStyleSheet(
            f"QLabel {{color:{text};font-size:14px;font-weight:600;}}"
            f"QPushButton {{color:{text}; background:rgba(110,139,220,20); border:1px solid transparent;"
            "border-radius:9px; padding:7px 1px; font-size:13px;}"
            f"QPushButton:hover, QPushButton:focus {{border-color:{accent};}}"
            "QPushButton:checked {color:white;background:#295ed5; font-weight:600;}"
        )
        self._style_notice()
        self.edit.setStyleSheet(
            f"QPushButton {{color:{text}; background:rgba(120,140,175,24);border:1px solid transparent;"
            "border-radius:9px; padding:6px 9px; font-size:13px; font-weight:500;}"
            f"QPushButton:hover, QPushButton:focus {{border-color:{accent};}}"
        )
        self.install.setStyleSheet(
            "QPushButton{color:white;background:#2563eb;border-radius:9px;font-size:13px;font-weight:600;padding:0;}"
            "QPushButton:hover{background:#1b51c7;} QPushButton:disabled{background:rgba(74,129,244,106);color:white;}"
        )
        if self.error and self.content and self.track and self.track.failed:
            self.content.setStyleSheet(
                f"color:{text}; background:rgba(220,90,68,12); padding:12px;"
                "border:1px solid rgba(220,90,68,74); border-radius:10px; font-size:14px;"
            )
        if self.widget and callable(getattr(self.widget, "refresh_style", None)):
            try:
                self.widget.refresh_style()
            except Exception as exc:
                self.fail(f"刷新主题时出错\n{exc}")

    def showEvent(self, a0):  # noqa: N802
        super().showEvent(a0)
        self._autosave.start()
        if self.track:
            self._watch.delay.start()

    def hideEvent(self, a0):  # noqa: N802
        self._autosave.stop()
        self._checkpoint()
        self._watch.stop()
        super().hideEvent(a0)

    def reset(self):
        self._mark_on_ready = False
        self.feedback.toggle(False)
        self.name.set_name("")
        self._heading()
        self._watch.stop()
        if self.reviewing:
            self.cancel_review()
        self._checking.stop()
        self.feedback.hide()
        self.choice_panel.hide()
        self._attempt += 1
        if self._probe is not None:
            self._probe.kill()
            self._probe = None
        self.widget = None
        if self.content:
            self._layout.removeWidget(self.content)
            self.content.hide()
            self.content.deleteLater()
            self.content = None
        if self.track:
            self.track.session.close()
        self.track = None

    def begin_annotation(self):
        # 打包版预检和 Web 握手异步完成，等待真实控件就绪后再挂标注层。
        if self.track is None or self.error or self.track.session.installed:
            return
        self._mark_on_ready = self.widget is None or self.track.session.ready is None
        if not self._mark_on_ready and not self.feedback.overlay:
            if self.reviewing:
                self.cancel_review()
            self.feedback.toggle(True)

    def leave(self):
        self._mark_on_ready = False
        self.feedback.toggle(False)
        if self.reviewing:
            self.cancel_review()
        self.hide()
        if self.hub.view:
            self.hub.view.show()
        self.hub.refresh()
        if not self._suppress_leave_signal:
            self.leave_requested.emit()

    def _remember_play(self, track):
        """跨版只传同一任务、同一入口主动导出的少量交互状态，不写入文件或回执。"""
        if self.track is not track or track.session.installed:
            self._play_state = None
            self._state_notice = ""
            return
        revision = track.session.ready
        if not revision:
            # 中间一版打不开时，保留上一个成功版本留下的进度。
            return
        self._play_state = None
        self._state_notice = ""
        export = getattr(self.widget, "export_studio_state", None)
        if callable(export):
            try:
                payload = json.dumps(export(), ensure_ascii=False, allow_nan=False).encode()
                if len(payload) <= 32768:
                    self._play_state = (track.session.plugin, revision.entry, payload)
                else:
                    self._state_notice = "上版试用数据较大，本版从头开始。"
            except Exception, SystemExit:
                self._state_notice = "上版试用进度未能保留，本版从头开始。"

    def _resume_play(self, track, revision):
        state, self._play_state = self._play_state, None
        if not state or state[:2] != (track.session.plugin, revision.entry):
            return
        restore = getattr(self.widget, "restore_studio_state", None)
        if callable(restore):
            try:
                restore(json.loads(state[2]))
            except Exception, SystemExit:
                self._state_notice = "本版未能恢复上次试用进度。"

    def _checkpoint(self):
        track = self.track
        if not track or track.session.installed or not track.session.ready:
            return
        export = getattr(self.widget, "export_studio_state", None)
        if callable(export):
            try:
                payload = json.dumps(export(), ensure_ascii=False, allow_nan=False).encode()
                if len(payload) <= 32768:
                    track.session.checkpoint((track.session.plugin, track.session.ready.entry, payload))
            except Exception, SystemExit:
                pass

    def preserve_play(self):
        if self.track and self.widget:
            self._remember_play(self.track)
            self.track.session.keep_play(self._play_state)

    def load(self, track, *, announced=False, live=False):
        if (
            announced
            and track.live
            and self.track is track
            and self.widget is not None
            and not track.error
            and track.session.matches_work(track.entry)
        ):
            # 刚刚自动刷新的同一份内容，提交时沿用页面、焦点和手里的操作。
            track.loaded_signal = track.signal
            track.waiting = track.live = False
            if track.session.ready:
                if self.reviewing:
                    self.cancel_review()
                self._ready()
            self.show()
            return
        reuse = track.loaded_signal == track.signal and not track.failed
        track.live = live or (track.live and reuse)
        pending = reuse and track.waiting and bool(track.session.revisions)
        track.restored = False
        track.deferred = False
        self._remember_play(track)
        cached = track.session.take_play()
        if self._play_state is None:
            self._play_state = cached
        self.reset()
        self.track = track
        track.loaded_signal = track.signal
        track.waiting = pending
        track.failed = False
        self.error = ""
        self._confirm_install = None
        self.retry.setText("重载")
        self.retry.hide()
        self.toolbar.hide()
        self.edit.hide()
        self.notice.hide()
        self.edit.setText("更多调整")
        self.install.setText("安装" if track.session.baseline is None else "更新")
        self.install.setDisabled(True)
        self.like.setDisabled(True)
        self.install.show()
        self.like.hide()
        self.content = QWidget(self)
        slot = QVBoxLayout(self.content)
        slot.setContentsMargins(0, 0, 0, 0)
        self._layout.insertWidget(1, self.content, 1)
        if self.hub.view:
            self.hub.view.hide()
        self.show()
        self._watch.sync()
        try:
            if announced and track.error:
                raise ValueError(track.error)
            attempt = self._attempt

            def paint_error(exc):
                if attempt != self._attempt:
                    return
                self.install.setDisabled(True)
                self.like.setDisabled(True)
                reason = self._diagnostic(exc)
                QTimer.singleShot(0, lambda: self.fail(reason) if attempt == self._attempt else None)

            def mount(problem=None):
                if attempt != self._attempt or self.track is not track or self.content is None:
                    return
                self._probe = None
                try:
                    if problem is not None:
                        raise problem
                    widget = track.session.load(
                        self.content,
                        entry=track.entry,
                        reuse_previous=reuse,
                        live=track.live,
                        on_paint_error=paint_error,
                    )
                    self.widget = widget
                    slot.addWidget(widget)
                    if hasattr(widget, "closed"):
                        widget.closed.connect(self.leave)
                    self.content.show()
                    widget.show()
                    if track.session.ready is None:
                        self._watch_web(widget)
                    else:
                        self._ready()
                except (Exception, SystemExit) as exc:
                    if getattr(exc, "studio_pending", False):
                        self._wait_for_choice(track, str(exc))
                    else:
                        self.fail(self._diagnostic(exc))

            self.title.setText("正在试运行…")
            self._probe = track.session.preflight(self, track.entry, mount)
            if self._probe is None:
                mount()
        except (Exception, SystemExit) as exc:
            self.fail(self._diagnostic(exc))

    def _wait_for_choice(self, track, reason):
        track.failed = False
        track.waiting = True
        track.report(reason)
        track.save()
        self.reset()
        self.track = track
        self._watch.sync()
        self.error = reason
        self.title.setText("正在制作")
        self.install.hide()
        self.like.hide()
        self.toolbar.hide()
        self.edit.show()
        self.retry.show()
        self.edit.setText("让 AI 继续")
        self.retry.setText("刷新")
        self.notice.setText("页面准备好后会自动显示。进度已保留。")
        self.notice.show()
        details = _label("正在连接试选效果\n\n页面和选项还没全部写好。\n你可以继续和 AI 对话，或点下方按钮接着做。")
        details.setToolTip(reason)
        details.setAlignment(Qt.AlignmentFlag.AlignCenter)
        details.setContentsMargins(12, 12, 12, 12)
        self.content = details
        self._layout.insertWidget(1, details, 1)

    def _diagnostic(self, exc):
        frames = []
        for frame in traceback.extract_tb(exc.__traceback__):
            file = Path(frame.filename)
            if self.track and file.is_relative_to(self.track.folder) and "ui" in file.parts:
                relative = "/".join(file.parts[file.parts.index("ui") :])
                frames.append(f"{relative} · 第 {frame.lineno} 行 · {frame.name}\n{frame.line or ''}")
        detail = "".join(traceback.format_exception_only(exc)).strip()
        # 长篇重载签名常会把文件和行号挤出可见区域，先告诉用户出错的位置。
        return "\n\n".join([*reversed(frames), detail])[:4500]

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
        self.track.session.mark_ready(live=self.track.live)
        track = self.track
        revision = track.session.ready
        self._resume_play(track, revision)
        self.feedback.setVisible(not track.session.installed)
        if revision.choice:
            self.render_choices()
        if not revision.choice or track.selection != {
            "question": revision.choice.question,
            "selected": revision.choice.selected,
        }:
            track.selection = None
        track.report()
        track.title = revision.title
        track.placement = PLACEMENTS.get(revision.placement, track.placement)
        self.title.setText("实时预览" if track.live else f"第 {len(track.session.revisions)} 版")
        self.toolbar.show()
        self.adjust.show()
        self.name.set_name(track.alias or track.title)
        self.like.setVisible(not track.session.installed)
        self._favorite_icon()
        self._heading()
        self.show_hint()
        self._sync_update()
        self.like.setEnabled(True)
        if not track.live and track.session.liked == len(track.session.revisions):
            self.like.setDisabled(True)
        if track.session.installed:
            self._show_installed()
        elif self._mark_on_ready:
            self.begin_annotation()
        track.save()

    def render_choices(self):
        if not self.track or not self.track.session.ready or not self.track.session.ready.choice:
            self.choice_panel.hide()
            return
        choice = self.track.session.ready.choice
        self.question.setText(choice.question)
        self.choice_panel.show()
        for i, button in enumerate(self.options):
            button.setVisible(i < len(choice.options))
            if i < len(choice.options):
                text = choice.options[i]
                button.setText(text.replace("&", "&&"))
                button.setChecked(text == choice.selected)
                button.setToolTip(text)

    def choose(self, index):
        track = self.track
        if not track or not track.session.ready or self.reviewing or track.session.installed:
            return
        choice = track.session.ready.choice
        try:
            track.session.choose(self.widget, choice.options[index])
        except (Exception, SystemExit) as exc:
            self.fail(self._diagnostic(exc))
            return
        track.selection = {"question": choice.question, "selected": choice.selected}
        track.save()
        track.report()
        self.render_choices()
        self._sync_update()
        self.show_hint()

    def _sync_update(self):
        changed = self.track.session.has_update()
        self.install.setEnabled(changed)
        self.install.setToolTip("" if changed else "和已安装版本相同，有改动后即可更新")

    def _style_notice(self):
        fg = "#1b2942" if theme_manager.is_light_theme() else "#eff1f6"
        surface = (
            "background:rgba(78,133,250,20);padding:8px 10px;"
            if self.reviewing
            else "background:transparent;padding:2px;"
        )
        self.notice.setStyleSheet(f"color:{fg};border-radius:10px;font-size:13px;{surface}")

    def show_hint(self):
        if self.track is None or self.reviewing:
            return
        texts = [
            self._state_notice,
            self.track.interruption or self.track.progress,
            self.track.changes if self.track.changes and not self.track.live and not self.track.progress else "",
            self.track.hint if self.track.hint and not self.track.live and not self.track.progress else "",
        ]
        self.notice.setText("\n".join(filter(None, texts)))
        self.notice.setVisible(any(texts))

    def fail(self, reason):
        track = self.track
        if track:
            track.failed = True
            track.report(reason)
            track.save()
        self.reset()
        self.track = track
        self._watch.sync()
        self.error = reason
        self.title.setText("加载失败")
        self.like.hide()
        self.install.hide()
        self.toolbar.hide()
        self.edit.show()
        self.retry.show()
        self.edit.setText("让 AI 修复")
        self.notice.setText("正式插件未改变。修复时自动附上错误位置。")
        self.notice.show()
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
        self.track.session.mark_ready()
        self.track.live = False
        self.track.session.liked = len(self.track.session.revisions)
        self.track.save()
        self._favorite_icon()
        self.like.setDisabled(True)
        self.title.setText(f"第 {len(self.track.session.revisions)} 版")

    def send_feedback(self, text, annotation=""):
        if not self.track or self.track is not self.hub._track or self.reviewing:
            return False
        result = self.hub.rpc_create(text, "keep", revising=True, direct=True, annotation=annotation)
        if not result.get("ok"):
            self.notice.setText(result.get("error") or "没有发出，请重试。")
            self.notice.show()
            return False
        if self.error:
            self.notice.setText("已交给 AI，修好后会自动更新。")
            self.notice.show()
        return True

    def revise(self):
        if self.track and self.track.session.installed and self.track.session.ready:
            session = self.track.session
            result = self.hub.annotate_installed(session.plugin, session.ready.entry, session.ready.title)
            if not result["ok"]:
                self.notice.setText(result["error"])
                self.notice.show()
            return
        if self.reviewing:
            self.cancel_review()
            return
        if self.error and self.track:
            self.send_feedback(
                "修复这次预览错误，保留其余功能。" if self.track.failed else "继续完成试选，保留已有内容。"
            )
            return
        self._suppress_leave_signal = True
        try:
            self.leave()
        finally:
            self._suppress_leave_signal = False
        self.hub.run_js("studio.revise()")

    @property
    def reviewing(self) -> bool:
        return self._confirm_install is not None

    def review(self):
        if self.track is None:
            return
        session = self.track.session
        revision = session.ready
        if not revision:
            return
        if session.installed:
            entries = self.hub._api()
            activate = entries.get("activate")
            kind = "window" if revision.placement == "window" else "card"
            if callable(activate) and activate(kind, revision.entry):
                self.hub.rpc_close()
            else:
                self.notice.setText("已安装，请从插件列表打开。")
            return
        if not self.reviewing:
            try:
                self._confirm_install = self.hub.prepare_install(session)
            except Exception as exc:
                self.notice.setText(f"无法确认安装\n{exc}")
                self.notice.show()
                return
            self.feedback.hide()
            self.feedback.toggle(False)
            self.choice_panel.hide()
            action = "更新" if session.baseline is not None else "安装"
            destination = f"{action}到{self.track.placement}"
            if revision.choice:
                destination += f"  ·  {revision.choice.selected}"
            if self.track.alias or self.track.session.baseline is not None:
                destination = f"「{revision.title}」{destination}"
            self.notice.setText(f"{destination}\n{revision.describe_access()}")
            self.notice.setToolTip("\n".join((f"插件标识  {session.plugin}", *revision.capabilities)))
            self._style_notice()
            # 确认和取消都紧邻原安装入口，权限说明放在其下。保留预览与标注草稿。
            self._layout.insertWidget(1, self.notice)
            self.notice.show()
            self.toolbar.hide()
            self.top_row.insertWidget(self.top_row.indexOf(self.install), self.edit)
            self.edit.show()
            self.install.setText("确认" + action)
            self.edit.setText("取消")
            self.like.hide()
            return
        confirm = self._confirm_install
        self.cancel_review()
        try:
            confirm(session)
            self.track.live = False
            self._watch.stop()
            self.track.save()
        except Exception as exc:
            self.notice.setText(f"安装未完成\n{exc}")
            self.notice.show()
            return
        self._show_installed()
        self.notice.setText(f"「{revision.title}」已安装。以后可以从插件列表打开。")
        self.notice.show()
        self.hub.refresh()

    def _show_installed(self):
        self.choice_panel.hide()
        self.feedback.hide()
        self.feedback.clear()
        self.like.hide()
        self.adjust.hide()
        self.title.setText("已安装")
        self.edit.setText("标注修改")
        self.edit.show()
        placement = self.track.session.ready.placement
        can_open = placement in PLACEMENTS or placement == "top"
        self.install.setToolTip("")
        self.install.setText("立即打开" if can_open else "已安装")
        self.install.setEnabled(can_open)

    def cancel_review(self):
        if self.track is None:
            return
        self._confirm_install = None
        if self.track.session.ready and self.track.session.ready.choice:
            self.render_choices()
        self.notice.setToolTip("")
        self._style_notice()
        self._layout.removeWidget(self.notice)
        self._layout.insertWidget(self._layout.indexOf(self.feedback), self.notice)
        self.edit.hide()
        self.controls.addWidget(self.edit, 1)
        self.toolbar.show()
        self.feedback.setVisible(not self.track.session.installed)
        self.show_hint()
        self.edit.setText("更多调整")
        self.install.setText("安装" if self.track.session.baseline is None else "更新")
        self.like.setVisible(not self.track.session.installed)
