"""会话内工具确认栏。决定只来自原生按钮，网页和模型不能代答。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget


class Approval(QWidget):
    def __init__(self, parent, key, request, count):
        super().__init__(parent)
        self.request = request
        self.key = key
        self.c = parent.c
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 4, 12, 10)
        panel = QFrame(self)
        panel.setObjectName("botApproval")
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(6)
        top = QHBoxLayout()
        layout.addLayout(top)
        title = QLabel()
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.setObjectName("approvalTitle")
        self.title = title
        top.addWidget(title, 1)
        self.update_count(count)
        stop = QPushButton("停止任务")
        stop.setObjectName("stopTask")
        stop.clicked.connect(self.stop)
        top.addWidget(stop)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        text = request["detail"]
        if request.get("readScope") and request["name"] in {"list_files", "read_file"}:
            text = f"工作目录  {request['readScope']}\n目标路径  {text.rstrip()}"
        self.detail.setPlainText(text)
        self.detail.setAccessibleName("调用参数")
        self.detail.setTabChangesFocus(True)
        self.detail.setFixedHeight(94 if request.get("readScope") is None else 62)
        layout.addWidget(self.detail)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        layout.addLayout(bottom)
        self.deny = QPushButton("拒绝")
        self.deny.clicked.connect(lambda: self.decide(False))
        bottom.addWidget(self.deny)
        bottom.addStretch()
        self.read = QPushButton("本轮允许只读", panel)
        self.read.setToolTip("仅当前成员本次任务，可列目录、扫描仓库、读取文件和简单匹配。结果会发送给模型。")
        self.read.clicked.connect(lambda: self.decide("read-task"))
        bottom.addWidget(self.read)
        if request.get("readScope") is None:
            self.read.hide()
        self.once = QPushButton("允许一次")
        self.once.setObjectName("allowOnce")
        self.once.clicked.connect(lambda: self.decide(True))
        bottom.addWidget(self.once)
        for button in (self.read, self.deny, self.once, stop):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoDefault(False)
        self.recolor(parent._appearance)

    def update_count(self, count):
        name = self.request.get("label") or self.request["name"]
        suffix = f"  ·  还有 {count - 1} 项" if count > 1 else ""
        self.title.setText(f"{name}   ·   {self.request['bot']}{suffix}")

    def recolor(self, appearance):
        p = appearance[appearance["base"]]
        self.setStyleSheet(f"""
            QFrame#botApproval {{background:{p["card"]}; border:1px solid {p["border"]}; border-radius:15px}}
            QLabel#approvalTitle {{color:{p["text"]}; font-size:14px; font-weight:600; background:transparent}}
            QPlainTextEdit {{background:{p["bg"]}; color:{p["text"]}; font-size:13px;
                border:none; padding:3px 6px; border-radius:7px}}
            QScrollBar:vertical {{background:transparent; width:6px; margin:0}}
            QScrollBar::handle:vertical {{background:{p["border"]}; border-radius:3px; min-height:20px}}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height:0}}
            QPushButton {{background:transparent; color:{p["text"]}; font-size:13px;
                padding:5px 7px; border:1px solid {p["border"]}; border-radius:8px}}
            QPushButton#stopTask {{border:none; padding:3px 5px; font-size:12px}}
            QPushButton:hover, QPushButton:focus {{border:1px solid {p["accent"]}; background:{p["bg"]}}}
            QPushButton#allowOnce {{background:{p["text"]}; color:{p["card"]}; border:1px solid {p["text"]}}}
            QPushButton#allowOnce:hover, QPushButton#allowOnce:focus {{border-color:{p["accent"]}}}
        """)

    def current(self):
        return (
            not self.c.closed
            and not self.c.fault
            and self.c.current["id"] == self.key
            and any(r is self.request for r in self.c.pending.get(self.key, ()))
        )

    def decide(self, value):
        if self.current() and (value != "read-task" or self.request.get("readScope") is not None):
            self.c.answer(self.key, self.request, value)

    def stop(self):
        if self.current():
            self.c.stop(self.key)
