"""试运行的回归样本。使用真实 SDK，在临时桌面收发消息。"""

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QVBoxLayout, QWidget, QLabel, QPushButton, QPlainTextEdit
from drifox_zero.sdk import pool_for, register_chat_frontend


class View(QWidget):
    def __init__(self, parent, api):
        super().__init__(parent)
        self.api = api
        self.sid = api.current or api.command("open")["session_id"]
        area = QVBoxLayout(self)
        self.body = QLabel(self)
        self.answer = QLabel(self)
        self.answer.setWordWrap(True)
        self.editor = QPlainTextEdit(self)
        self.editor.setObjectName("prompt")
        for child in (self.body, self.answer, self.editor):
            area.addWidget(child)
        self.editor.setPlainText(api.state(self.sid).get("draft", ""))
        for title, fn in [("发送", self.send), ("新建", self.new), ("停止", self.stop), ("退出", api.exit)]:
            control = QPushButton(title, self)
            control.clicked.connect(fn)
            area.addWidget(control)
        self.off = api.events(self.sid, self.refresh)

    def send(self):
        message = self.editor.toPlainText()
        receipt = self.api.command("send", session_id=self.sid, text=message)
        if receipt.get("accepted") or receipt.get("request_id"):
            self.editor.clear()
            self.body.setText(message)

    def stop(self):
        self.api.command("stop", session_id=self.sid, request_id=self.api.state(self.sid)["request_id"])

    def new(self):
        self.off()
        self.sid = self.api.command("open")["session_id"]
        self.off = self.api.events(self.sid, self.refresh)
        self.body.clear()
        self.answer.clear()

    def refresh(self, event):
        QTimer.singleShot(0, self.show_replies)

    def show_replies(self):
        snap = self.api.state(self.sid)
        for m in snap["messages"]:
            if m["role"] == "assistant":
                self.answer.setText(m["content"])

    def frontend_healthy(self):
        return True


def register_ui(registry):
    pool = pool_for(surface="ui")
    assert pool.describe("session.command")["status"] == "available"
    assert pool.example("session.command", "send")
    assert pool.search("session.state")[0]["id"] == "session.state"
    register_chat_frontend(registry, pool, "demo-view", "demo", View, attach=True)
