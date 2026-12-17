"""将 WebKitGTK 子进程的 XEmbed 窗口挂到视频标签。"""

import json
import sys
from pathlib import Path

from PyQt5.QtCore import QCoreApplication, QProcess, QProcessEnvironment
from PyQt5.QtGui import QGuiApplication

from .native_player import NativePlayerView


class _GtkController:
    def __init__(self, view):
        self.process = QProcess(QCoreApplication.instance())
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.finished.connect(self._finished)
        self.drain = view._drain
        self.ptr = False
        self.pending = []
        self.history = {"can_back": False, "can_forward": False}

    def open(self, hwnd, message):
        if QGuiApplication.platformName() != "xcb":
            raise RuntimeError("WebKitGTK 内嵌播放器需要 X11 或 XWayland。可用 QT_QPA_PLATFORM=xcb 启动 DriFox。")
        if not Path("/usr/bin/python3").is_file():
            raise RuntimeError("缺少系统 Python 3，WebKitGTK 播放器无法启动。")
        env = QProcessEnvironment.systemEnvironment()
        for key in ("PYTHONHOME", "PYTHONPATH", "GI_TYPELIB_PATH"):
            env.remove(key)
        if hasattr(sys, "_MEIPASS"):
            if env.contains("LD_LIBRARY_PATH_ORIG"):
                env.insert("LD_LIBRARY_PATH", env.value("LD_LIBRARY_PATH_ORIG"))
            else:
                env.remove("LD_LIBRARY_PATH")
        env.insert("GDK_BACKEND", "x11")
        self.process.setProcessEnvironment(env)
        helper = Path(__file__).with_name("gtk_video_host.py")
        self.process.start("/usr/bin/python3", ["-I", "-u", str(helper), str(hwnd)])
        if not self.process.waitForStarted(1500):
            raise RuntimeError(self.process.errorString())
        self.ptr = True

    def command(self, op, **args):
        if op in self.history:
            return self.history[op]
        if not self.ptr:
            return False
        payload = json.dumps({"op": op, **args}).encode("utf-8") + b"\n"
        return self.process.write(payload) == len(payload)

    def _read(self):
        while self.process.canReadLine():
            try:
                event = json.loads(bytes(self.process.readLine()))
            except (ValueError, UnicodeError):
                continue
            if event.get("event") == "history":
                self.history.update(can_back=event["can_back"], can_forward=event["can_forward"])
            else:
                self.pending.append(event)
        if self.drain:
            self.drain()

    def events(self):
        events, self.pending = self.pending, []
        return events

    def _finished(self, code, status):
        if self.ptr and self.drain:
            self.ptr = False
            detail = bytes(self.process.readAllStandardError()).decode(errors="replace").strip().splitlines()
            message = detail[-1][:500] if detail else f"WebKitGTK 进程退出（{code}）"
            self.pending.append({"event": "error", "value": message})
            self.drain()

    def close(self):
        self.drain = None
        self.ptr = False
        if self.process.state() != QProcess.NotRunning:
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(300):
                self.process.kill()
                self.process.waitForFinished(500)
        self.process.deleteLater()


class LinuxPlayerView(NativePlayerView):
    def create_controller(self):
        return _GtkController(self)
