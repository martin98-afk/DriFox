"""会话内悬浮确认卡。决定只来自原生按钮，网页和模型不能代答。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget


class EnableSkip(QFrame):
    """网页只能请求展示。开启免授权需要用户点击原生控件。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("botSkipApproval")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(9)
        title = QLabel("开启 Bot 免授权？")
        title.setObjectName("skipTitle")
        layout.addWidget(title)
        text = QLabel(
            "本机所有私聊和群聊的手动任务都将免授权，待批请求也会继续。"
            "成员可用已启用的工具修改文件、执行命令、联网和调用 MCP。宿主安全规则仍生效。"
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(parent.close_skip)
        actions.addWidget(cancel)
        self.enable = QPushButton("开启免授权")
        self.enable.setObjectName("enableSkip")
        self.enable.clicked.connect(self.accept)
        actions.addWidget(self.enable)
        layout.addLayout(actions)
        self.recolor(parent._appearance)

    def recolor(self, appearance):
        p = appearance[appearance["base"]]
        self.setStyleSheet(f"""
            QFrame#botSkipApproval {{background:{p["card"]}; border:1px solid {p["border"]}; border-radius:16px}}
            QLabel {{color:{p["text"]}; font-size:13px; background:transparent}}
            QLabel#skipTitle {{font-size:15px; font-weight:600}}
            QPushButton {{background:transparent; color:{p["text"]}; padding:6px 12px;
                border:none; border-radius:13px; font-size:13px}}
            QPushButton:hover, QPushButton:focus {{background:{p["bg"]}}}
            QPushButton#enableSkip {{background:{p["text"]}; color:{p["card"]}}}
        """)

    def accept(self):
        pane = self.parentWidget()
        if pane is None or pane.skip_panel is not self or not self.isVisible():
            return
        pane.close_skip()
        try:
            pane.c.set_skip_approval(True)
        except OSError:
            pane.error("无法保存免授权设置，请检查 Bot 数据目录。")


class Approval(QWidget):
    def __init__(self, parent, key, request, count):
        super().__init__(parent)
        self.request = request
        self.key = key
        self.c = parent.c
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 6, 12, 14)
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
        label = "全员转为仅对话" if "members" in self.c.current else "转为仅对话"
        self.chat_only = QPushButton(label)
        self.chat_only.setToolTip("拒绝本轮所有待处理请求，所有成员根据已有结果继续回答。已经开始的操作不会撤销。")
        self.chat_only.clicked.connect(self.switch_to_chat)
        top.addWidget(self.chat_only)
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
        terminal = request.get("terminal")
        if terminal:
            hint = QLabel(
                "仅当前成员本轮。允许终端后，后续命令可直接执行脚本、联网或改写目录外的文件。"
                if terminal == "allow"
                else "此命令需要单独确认。停用终端只影响当前成员。"
            )
            hint.setObjectName("terminalHint")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        layout.addLayout(bottom)
        self.deny = QPushButton("拒绝")
        self.deny.clicked.connect(lambda: self.decide(False))
        bottom.addWidget(self.deny)
        self.terminal_off = QPushButton("停用终端", panel)
        self.terminal_off.setToolTip("拒绝本次命令，当前成员本轮不再调用终端，其他工具不受影响。")
        self.terminal_off.clicked.connect(lambda: self.decide("terminal-off"))
        bottom.addWidget(self.terminal_off)
        self.terminal_off.setVisible(bool(terminal))
        bottom.addStretch()
        self.terminal = QPushButton("本轮终端", panel)
        self.terminal.setToolTip("仅当前成员本次任务。命令可读写文件和联网，结果会发送给模型。")
        self.terminal.clicked.connect(lambda: self.decide("terminal-task"))
        bottom.addWidget(self.terminal)
        self.terminal.setVisible(terminal == "allow")
        self.read = QPushButton("本轮只读", panel)
        self.read.setToolTip("仅当前成员本次任务，可列目录、扫描仓库、读取文件和简单匹配。结果会发送给模型。")
        self.read.clicked.connect(lambda: self.decide("read-task"))
        bottom.addWidget(self.read)
        if request.get("readScope") is None:
            self.read.hide()
        self.once = QPushButton("允许一次")
        self.once.setObjectName("allowOnce")
        self.once.clicked.connect(lambda: self.decide(True))
        bottom.addWidget(self.once)
        for button in (self.read, self.deny, self.once, self.terminal, self.terminal_off, self.chat_only, stop):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoDefault(False)
        self.recolor(parent._appearance)

    def update_count(self, count):
        name = self.request.get("label") or self.request["name"]
        suffix = f"  ·  还有 {count - 1} 项" if count > 1 else ""
        topic = self.request.get("activityTitle", "")
        context = f"  ·  {topic}" if topic else ""
        self.title.setText(f"{name}   ·   {self.request['bot']}{suffix}{context}")
        self.title.setToolTip(topic)

    def recolor(self, appearance):
        p = appearance[appearance["base"]]
        self.setStyleSheet(f"""
            QFrame#botApproval {{background:{p["card"]}; border:1px solid {p["border"]}; border-radius:20px}}
            QLabel#approvalTitle {{color:{p["text"]}; font-size:14px; font-weight:600; background:transparent}}
            QLabel#terminalHint {{color:{p["text"]}; font-size:12px; background:transparent}}
            QPlainTextEdit {{background:{p["bg"]}; color:{p["text"]}; font-size:13px;
                border:none; padding:3px 6px; border-radius:7px}}
            QScrollBar:vertical {{background:transparent; width:6px; margin:0}}
            QScrollBar::handle:vertical {{background:{p["border"]}; border-radius:3px; min-height:20px}}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height:0}}
            QPushButton {{background:transparent; color:{p["text"]}; font-size:13px;
                padding:5px 6px; border:1px solid transparent; border-radius:13px}}
            QPushButton#stopTask {{border:none; padding:3px 5px; font-size:12px}}
            QPushButton:hover, QPushButton:focus {{border:1px solid {p["accent"]}; background:{p["bg"]}}}
            QPushButton#allowOnce {{background:{p["text"]}; color:{p["card"]}; border:1px solid {p["text"]}}}
            QPushButton#allowOnce:hover, QPushButton#allowOnce:focus {{border-color:{p["accent"]}}}
        """)

    def current(self):
        return (
            not self.c.closed
            and not self.c.fault
            and self.key in self.c.running(self.c.current["id"])
            and any(r is self.request for r in self.c.pending.get(self.key, ()))
        )

    def decide(self, value):
        if not self.current():
            return
        if value == "read-task" and self.request.get("readScope") is None:
            return
        if value == "terminal-task" and self.request.get("terminal") != "allow":
            return
        if value == "terminal-off" and not self.request.get("terminal"):
            return
        self.c.answer(self.key, self.request, value)

    def switch_to_chat(self):
        if self.current():
            self.c.switch_to_chat(self.key)

    def stop(self):
        if self.current():
            self.c.stop(self.key)
