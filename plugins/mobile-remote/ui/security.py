"""电脑端设置固定安全码。密码只交给本机校验器，不经过插件配置同步。"""

import threading

from PyQt5.QtCore import QRegularExpression, Qt, pyqtSignal
from PyQt5.QtGui import QRegularExpressionValidator
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout
from drifox_zero.sdk import BodyLabel, CaptionLabel, PrimaryPushButton, PushButton, StrongBodyLabel, isDarkTheme


class SecurityDialog(QDialog):
    finished_save = pyqtSignal(str)

    def __init__(self, service, parent, *, reset=False):
        super().__init__(parent)
        self._service = service
        self._reset = reset
        self._saving = False
        self.setWindowTitle("切换为一次性配对码" if reset else "固定安全码")
        self.setWindowModality(Qt.WindowModal)
        self.setMinimumWidth(420)
        self.setObjectName("remoteSecurity")
        self.setStyleSheet(
            "QDialog#remoteSecurity { background: " + ("#202833" if isDarkTheme() else "#ffffff") + "; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        title = "改用一次性码？" if reset else "设置 6 位数字安全码"
        layout.addWidget(StrongBodyLabel(title, self))
        if not reset:
            self._build_pin(layout)
        action = "固定安全码将被删除。" if reset else ""
        if self._service.auth.devices():
            action += "已配对设备将断开，需要重新配对。"
        elif not reset:
            action = "远程连接时输入一次，同一 Wi-Fi 下可直接扫码。"
        else:
            action += "下次连接时，请扫描电脑上的一次性二维码。"
        warning = CaptionLabel(action, self)
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self.error = BodyLabel("", self)
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.cancel = PushButton("取消", self)
        self.cancel.clicked.connect(self.reject)
        self.save = PrimaryPushButton("确认切换" if reset else "保存并启用", self)
        self.save.clicked.connect(self._submit)
        if not reset:
            self.save.setEnabled(False)
            self.code.textChanged.connect(lambda: self.save.setEnabled(self.code.hasAcceptableInput()))
            self.code.textChanged.connect(self.error.hide)
            self.code.setFocus()
        for button in (self.cancel, self.save):
            button.setAutoDefault(False)
            button.setFixedWidth(120)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.finished_save.connect(self._done)

    def _build_pin(self, layout):
        dark = isDarkTheme()
        ink, edge, accent = ("#ecf2fc", "#536782", "#91bbff") if dark else ("#192b47", "#cdd9e9", "#235fc8")
        self.code = QLineEdit(self)
        self.code.setAccessibleName("6 位数字安全码")
        self.code.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]{6}"), self.code))
        self.code.setEchoMode(QLineEdit.Password)
        self.code.setAlignment(Qt.AlignCenter)
        self.code.setTextMargins(56, 0, 48, 0)
        self.code.setMinimumHeight(52)
        self.code.setStyleSheet(f"""
            QLineEdit {{ border: 1px solid {edge}; border-radius: 10px; color: {ink};
                font-size: 23px; letter-spacing: 8px; background: {"#202833" if dark else "#ffffff"}; }}
            QLineEdit:focus {{ border: 2px solid {accent}; }}
            QPushButton {{ color: {accent}; background: transparent; padding: 6px; border: 0; font-size: 13px; }}
            QPushButton:focus {{ text-decoration: underline; }}
        """)
        reveal = QHBoxLayout(self.code)
        reveal.setContentsMargins(0, 0, 9, 0)
        reveal.addStretch(1)
        self.reveal = QPushButton("显示", self.code)
        self.reveal.setAutoDefault(False)
        self.reveal.setCheckable(True)
        self.reveal.setCursor(Qt.PointingHandCursor)
        self.reveal.toggled.connect(self._reveal)
        reveal.addWidget(self.reveal)
        layout.addWidget(self.code)
        self.code.inputRejected.connect(self._invalid_input)
        self.code.returnPressed.connect(self._submit)

    def _invalid_input(self):
        self.error.setText("请输入 6 位数字，不能包含空格或其他字符。")
        self.error.show()

    def _reveal(self, visible):
        self.code.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password)
        self.reveal.setText("隐藏" if visible else "显示")
        self.code.setFocus()

    def reject(self):
        if not self._saving:
            super().reject()

    def _submit(self):
        if self._saving:
            return
        code = None if self._reset else self.code.text()
        if not self._reset and not self.code.hasAcceptableInput():
            return
        self._saving = True
        self.setEnabled(False)
        self.error.hide()
        threading.Thread(target=self._write, args=(code,), name="mobile-remote-security", daemon=True).start()

    def _write(self, code):
        try:
            self._service.auth.set_fixed_code(code)
            if self._service.running():
                self._service.auth.pair_code(renew=True, lan=self._service.host == "0.0.0.0")
            message = ""
        except ValueError as exc:
            message = str(exc)
        except Exception:
            message = "保存失败，请检查电脑端插件数据目录的写入权限"
        try:
            self.finished_save.emit(message)
        except RuntimeError:
            pass

    def _done(self, message):
        self._saving = False
        self.setEnabled(True)
        if message:
            self.error.setText(message)
            self.error.show()
        else:
            self.accept()
