"""会话内工具确认栏。决定只来自原生按钮，网页和模型不能代答。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget


_AUTO_HINT = "自动处理各自工作目录内的常规读取、新建、编辑和常规终端命令。终端可联网或改写目录外文件。"
_EXTRA_HINT = "删除、整文件覆盖、网页、技能、MCP 和需单独确认的操作仍会询问。"


class ApprovalModes(QFrame):
    """网页只能请求打开选择器，决定和回合身份由原生界面持有。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("botModes")
        self.c = parent.c
        self.target = self.c.current
        self.turn = self.c.active.get(self.target["id"])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 12)
        layout.setSpacing(7)
        header = QHBoxLayout()
        layout.addLayout(header)
        scope = "当前任务" if self.turn else "下一条手动发送的消息"
        who = "全体参与成员" if "members" in self.target else "当前智能体"
        title = QLabel(f"工具授权 · {self.target['name']} · {who}")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.setToolTip(title.text())
        header.addWidget(title, 1)
        close = QPushButton("取消")
        close.clicked.connect(parent.close_modes)
        header.addWidget(close)
        note = QLabel(f"仅对{scope}生效。自动只读仅免确认常规读取。本轮自动可{_AUTO_HINT}{_EXTRA_HINT}")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.buttons = {}
        for mode, caption in (("ask", "逐次确认"), ("read", "自动只读"), ("auto", "本轮自动")):
            button = QPushButton(caption)
            button.setCheckable(True)
            button.setChecked(mode == self.c.approval_mode())
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _, value=mode: self.choose(value))
            self.buttons[mode] = button
            row.addWidget(button)
        p = parent._appearance[parent._appearance["base"]]
        self.setStyleSheet(f"""
            QFrame#botModes {{background:{p["card"]}; border-top:1px solid {p["border"]}}}
            QLabel {{color:{p["text"]}; font-size:12px; background:transparent}}
            QPushButton {{color:{p["text"]}; font-size:13px; padding:6px 8px; border-radius:8px;
                background:transparent; border:1px solid {p["border"]}}}
            QPushButton:hover, QPushButton:focus, QPushButton:checked {{
                color:{p["accent"]}; background:{p["bg"]}; border-color:{p["accent"]}}}
        """)

    def choose(self, mode):
        parent = self.parentWidget()
        if parent.modes is not self or not self.isVisible():
            return
        parent.close_modes()
        self.c.choose_approval(self.target, self.turn, mode)


class Approval(QWidget):
    def __init__(self, parent, key, request, count):
        super().__init__(parent)
        self.request = request
        self.key = key
        self.c = parent.c
        self.turn = self.c.active[key]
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
                else "此命令需要单独确认。本轮停用终端后，当前成员仍可使用其他已启用的工具。"
            )
            hint.setObjectName("terminalHint")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        self.auto = QPushButton("全员本轮自动" if "members" in self.c.current else "本轮自动", panel)
        self.auto.setToolTip(_AUTO_HINT + _EXTRA_HINT)
        self.auto.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto.setAutoDefault(False)
        self.auto.clicked.connect(self.allow_task)
        if request.get("automatic"):
            action = QHBoxLayout()
            hint = QLabel("允许本轮读写和常规终端命令，终端可联网、访问目录外文件。")
            hint.setObjectName("terminalHint")
            hint.setWordWrap(True)
            action.addWidget(hint, 1)
            action.addWidget(self.auto)
            layout.addLayout(action)
        else:
            self.auto.hide()
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        layout.addLayout(bottom)
        self.deny = QPushButton("拒绝")
        self.deny.clicked.connect(lambda: self.decide(False))
        bottom.addWidget(self.deny)
        self.terminal_off = QPushButton("本轮停用终端", panel)
        self.terminal_off.setToolTip("拒绝本次命令，当前成员本轮不再调用终端，其他工具不受影响。")
        self.terminal_off.clicked.connect(lambda: self.decide("terminal-off"))
        bottom.addWidget(self.terminal_off)
        self.terminal_off.setVisible(bool(terminal))
        bottom.addStretch()
        self.terminal = QPushButton("本轮允许终端", panel)
        self.terminal.setToolTip("仅当前成员本次任务。命令可读写文件和联网，结果会发送给模型。")
        self.terminal.clicked.connect(lambda: self.decide("terminal-task"))
        bottom.addWidget(self.terminal)
        self.terminal.setVisible(terminal == "allow")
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
        for button in (self.read, self.deny, self.once, self.terminal, self.terminal_off, self.chat_only, stop):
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
            QLabel#terminalHint {{color:{p["text"]}; font-size:12px; background:transparent}}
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
        if not self.current():
            return
        if value == "read-task" and self.request.get("readScope") is None:
            return
        if value == "terminal-task" and self.request.get("terminal") != "allow":
            return
        if value == "terminal-off" and not self.request.get("terminal"):
            return
        self.c.answer(self.key, self.request, value)

    def allow_task(self):
        if self.current() and self.request.get("automatic"):
            self.c.choose_approval(self.c.current, self.turn, "auto")

    def switch_to_chat(self):
        if self.current():
            self.c.switch_to_chat(self.key)

    def stop(self):
        if self.current():
            self.c.stop(self.key)
