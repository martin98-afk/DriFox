"""临时桌面提示。每轮独立显示，窗口不参与鼠标命中或焦点切换。"""

from time import monotonic

from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, QObject, QSize, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QImageReader, QPixmap
from PyQt5.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import isDarkTheme

_ACTION = {
    "list_windows": "查找窗口",
    "list_apps": "查看应用",
    "launch_app": "打开应用",
    "kill_app": "结束应用",
    "get_window_state": "读取窗口",
    "get_desktop_state": "查看桌面",
    "verify_state": "验证结果",
    "click": "点击",
    "double_click": "双击",
    "right_click": "右键点击",
    "type_text": "输入文字",
    "set_value": "填写内容",
    "press_key": "按键",
    "hotkey": "组合键",
    "scroll": "滚动",
    "drag": "拖动",
    "bring_to_front": "切到前台",
    "set_window_frame": "调整窗口",
    "invoke_menu": "操作菜单",
    "clipboard_read": "读取剪贴板",
    "clipboard_write": "写入剪贴板",
    "run_script": "运行脚本",
    "run_steps": "批量操作",
    "get_guide": "查看说明",
}


def _thumbnail(frame):
    buffer = QBuffer()
    buffer.setData(QByteArray.fromBase64(frame.encode("ascii", "ignore")))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 32_000_000:
        return QPixmap()
    reader.setScaledSize(size.scaled(QSize(192, 124), Qt.KeepAspectRatio))
    pixmap = QPixmap.fromImage(reader.read())
    pixmap.setDevicePixelRatio(2)
    return pixmap


class _Notice(QWidget):
    def __init__(self, title):
        flags = (
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus
            | Qt.WindowTransparentForInput
        )
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setWindowTitle("DriFox · 电脑控制")
        self.setFixedSize(352, 104)
        self.started = monotonic()
        self.target = None
        self.app = ""
        self.history = []
        self.phase = ""
        self.steps = []
        self.action = ""
        self.executed = None
        self.title = title
        self.panel = QFrame(self)
        self.panel.setObjectName("panel")
        self.panel.setGeometry(self.rect())
        body = QHBoxLayout(self.panel)
        body.setContentsMargins(15, 10, 15, 10)
        body.setSpacing(12)
        copy = QVBoxLayout()
        copy.setSpacing(4)
        body.addLayout(copy, 1)
        header = QHBoxLayout()
        header.setSpacing(8)
        copy.addLayout(header)
        self.badge = QLabel()
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setFixedSize(84, 22)
        header.addWidget(self.badge)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.PlainText)
        header.addWidget(self.caption, 1)
        self.clock = QLabel()
        self.clock.setFixedWidth(43)
        self.clock.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.clock)
        self.main = QLabel()
        self.detail = QLabel()
        for label in (self.main, self.detail):
            label.setTextFormat(Qt.PlainText)
            copy.addWidget(label)
        self.image = QLabel()
        self.image.setFixedSize(96, 64)
        self.image.setAlignment(Qt.AlignCenter)
        self.image.hide()
        body.addWidget(self.image)
        self.dark = None
        self.tick()

    def tick(self):
        seconds = int(monotonic() - self.started)
        self.clock.setText(f"{seconds // 60:02}:{seconds % 60:02}")
        if self.dark != isDarkTheme():
            self.dark = isDarkTheme()
            bg, border, fg, muted = (
                ("#1c2230", "#414c61", "#f5f7fc", "#b0bdd4")
                if self.dark
                else ("#ffffff", "#cfd9eb", "#182740", "#536582")
            )
            self.panel.setStyleSheet(
                f"#panel {{ background:{bg}; border:1px solid {border}; border-radius:16px; }}"
                f"QLabel {{ border:none; background:transparent; font-size:12px; color:{muted}; }}"
            )
            self.main.setStyleSheet(f"font-size:15px; font-weight:600; color:{fg}")
            self.image.setStyleSheet(f"background:{border}; border-radius:6px")

    def update_status(self, phase, data):
        self.phase = phase
        if phase in ("queued", "running"):
            if self.target != data["target"]:
                self.app = ""
                self.clear_frame()
            self.target = data["target"]
            self.executed = None
            self.action = _ACTION.get(data["action"], "电脑操作")
            self.steps = [_ACTION.get(s, "操作") for s in data["steps"] if isinstance(s, str)]
        elif phase == "waiting":
            if isinstance(data.get("app"), str):
                self.app = data["app"]
            if not data.get("preview"):
                self.clear_frame()
            elif isinstance(data.get("frame"), str):
                pixmap = _thumbnail(data["frame"])
                self.image.setPixmap(pixmap)
                self.image.setVisible(not pixmap.isNull())
            self.executed = data.get("executed")
            self.history = (self.history + [self.action])[-3:]
        elif phase == "closed":
            self.clear_frame()

        status, color = {
            "queued": ("等待桌面", "#995412"),
            "running": ("正在执行", "#315fe4"),
            "waiting": ("等待下一步", "#485875"),
            "closed": ("本轮结束", "#117965"),
        }[phase]
        if data.get("failed"):
            status, color = "执行出错", "#bd3945"
        elif data.get("uncertain"):
            status, color = "待验证", "#995412"
        elif data.get("cancelled"):
            status, color = "已中止", "#485875"
        self.badge.setText(status)
        self.badge.setStyleSheet(f"background:{color}; color:white; font-weight:600; border-radius:11px")
        self.render_copy()

    def clear_frame(self):
        self.image.clear()
        self.image.hide()

    def render_copy(self):
        executed = self.executed
        space = self.width() - 34 - (0 if self.image.isHidden() else 108)
        title = self.action
        if self.steps:
            count = f"{executed}/{len(self.steps)}" if isinstance(executed, int) else str(len(self.steps))
            title += f" · {count} 步"
        if self.app:
            title += "   " + self.app
        trail = "  →  ".join(self.steps or self.history)
        for label, value, width in (
            (self.caption, self.title, space - 146),
            (self.main, title, space),
            (self.detail, trail if self.steps or len(self.history) > 1 else "DriFox  ·  电脑控制", space),
        ):
            label.setText(label.fontMetrics().elidedText(value, Qt.ElideRight, width))


class Progress(QObject):
    updated = pyqtSignal(object, str, object)

    def __init__(self, read_session):
        super().__init__()
        self.read_session = read_session
        self.notices = {}
        self.stopped = False
        self.config = {}
        self.updated.connect(self.receive, Qt.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        QApplication.instance().aboutToQuit.connect(self.stop)

    def configure(self, key, value):
        self.config[key] = value
        if key in ("show_progress", "enabled") and not value:
            self.reset()
        elif key in ("show_preview", "capture_scope"):
            for notice in self.notices.values():
                notice.clear_frame()
                notice.render_copy()

    def _title(self, key):
        window, session, _ = key
        try:
            info = self.read_session(window)
            if info.get("session_id") == session and info.get("name"):
                return " ".join(info["name"].split())
        except Exception:
            pass
        return f"会话 {session[:6]}"

    @pyqtSlot(object, str, object)
    def receive(self, key, phase, data):
        if self.stopped or not self.config.get("enabled", True) or not self.config.get("show_progress", True):
            return
        if phase == "hide":
            self.remove(key)
            return
        notice = self.notices.get(key)
        if notice is None:
            if phase not in ("queued", "running"):
                return
            notice = self.notices[key] = _Notice(self._title(key))
            self.timer.start()
        if notice.phase == "closed":
            return
        if not self.config.get("show_preview", True) or self.config.get("capture_scope", "window") != "window":
            data = dict(data, preview=False, frame=None)
        notice.update_status(phase, data)
        self.arrange()
        if phase == "closed":
            QTimer.singleShot(1600, lambda: self.remove(key))

    def arrange(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        ordered = sorted(self.notices.values(), key=lambda n: ("running", "queued", "waiting", "closed").index(n.phase))
        for i, notice in enumerate(ordered):
            y = area.bottom() - 20 - notice.height() - i * (notice.height() + 8)
            if y < area.top():
                notice.hide()
                continue
            notice.move(area.right() - notice.width() - 20, y)
            if not notice.isVisible():
                notice.show()

    def tick(self):
        for notice in self.notices.values():
            notice.tick()

    def remove(self, key):
        notice = self.notices.pop(key, None)
        if notice:
            notice.clear_frame()
            notice.hide()
            notice.deleteLater()
            if self.notices:
                self.arrange()
            else:
                self.timer.stop()

    def reset(self):
        for key in list(self.notices):
            self.remove(key)

    def stop(self):
        self.stopped = True
        self.reset()
