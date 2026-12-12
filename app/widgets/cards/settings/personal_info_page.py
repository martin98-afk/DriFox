"""个人信息与账户云同步的统一设置入口。"""
import threading

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QVBoxLayout, QWidget
from qfluentwidgets import LineEdit, PrimaryPushButton, PushButton

from app.utils.config import Settings
from app.utils.design_tokens import Colors, font_size_css


class PersonalInfoPage(QWidget):
    _connection_done = pyqtSignal(object, str)
    _sync_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from app.core.sync.config_sync import ConfigSyncService
        from app.core.sync.onedrive import default_client_id

        self.cfg = Settings.get_instance()
        self.service = ConfigSyncService.get_instance()
        self._default_id = default_client_id()
        self._cancel = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        profile = self._section(layout)
        profile.addWidget(self._label("本机昵称", "heading"))
        profile.addWidget(self._label("独立于云账户，只用于本机显示。", "hint"))
        name_row = QHBoxLayout()
        self.nickname = LineEdit(self)
        self.nickname.setAccessibleName("本机昵称")
        self.nickname.setMaxLength(40)
        self.nickname.setPlaceholderText("DriFox 用户")
        self.nickname.setText(str(self.cfg.personal_nickname.value or ""))
        self.nickname.returnPressed.connect(self._save_nickname)
        name_row.addWidget(self.nickname, 1)
        save = PushButton("保存昵称", self)
        save.clicked.connect(self._save_nickname)
        name_row.addWidget(save)
        profile.addLayout(name_row)
        sync = self._section(layout)
        heading = QHBoxLayout()
        heading.addWidget(self._label("账户云同步", "heading"), 1)
        self.status = self._label("", "badge")
        heading.addWidget(self.status)
        sync.addLayout(heading)
        sync.addWidget(self._label("Microsoft OneDrive", "heading"))
        sync.addWidget(self._label("仅访问 DriFox 专属文件夹。同步数据在本机加密；不连接也能正常使用。", "hint"))
        self.client_id = LineEdit(self)
        self.client_id.setPlaceholderText("Microsoft 应用的客户端 ID")
        self.client_id.setAccessibleName("Microsoft 应用的客户端 ID")
        self.client_id.setMaxLength(36)
        self.client_id.setVisible(not self._default_id)
        self.client_id.textChanged.connect(self._refresh)
        sync.addWidget(self.client_id)
        self.message = self._label("", "hint")
        sync.addWidget(self.message)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.retry = PushButton("立即同步", self)
        self.retry.clicked.connect(self._sync_requested)
        buttons.addWidget(self.retry)
        self.action = PrimaryPushButton(self)
        self.action.clicked.connect(self._on_action)
        buttons.addWidget(self.action)
        sync.addLayout(buttons)
        self._connection_done.connect(self._finish_connect)
        self._sync_requested.connect(self.service.request_sync)
        self.service.stateChanged.connect(self._refresh)
        self.service.syncDone.connect(self._show_result)
        self.cfg.personal_cloud_connected.valueChanged.connect(self._refresh)
        self._refresh()
        self.refresh_style()

    def _section(self, outer):
        frame = QFrame(self)
        frame.setObjectName("personalSection")
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        return layout

    def _label(self, text, role):
        label = QLabel(text, self)
        label.setProperty("personalRole", role)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(role == "hint")
        return label

    def _save_nickname(self):
        self.cfg.set(self.cfg.personal_nickname, self.nickname.text().strip(), save=True)

    def _refresh(self, _value=None):
        connected = bool(self.cfg.personal_cloud_connected.value)
        state = self.service._state
        name = {"idle": "已连接", "syncing": "同步中", "error": "同步失败", "disabled": "等待同步"}
        status = "授权中" if self._cancel else name.get(state, "已连接") if connected else "未连接"
        self.status.setText(status)
        if self._cancel is not None:
            self.action.setText("取消授权")
        elif connected:
            self.action.setText("断开连接")
        else:
            client_id = self._default_id or self.client_id.text().strip()
            try:
                validate_client_id(client_id)
                valid_id = True
            except ValueError:
                valid_id = False
            self.action.setText("使用 Microsoft 登录" if valid_id else "填写客户端 ID")
        self.client_id.setVisible(not self._default_id and not connected)
        self.client_id.setEnabled(self._cancel is None)
        self.retry.setVisible(connected)
        self.retry.setEnabled(connected and state != "syncing")
        if not connected and not self._cancel:
            self.message.setText(
                "会打开系统浏览器。" if self._default_id else
                "请先在 Microsoft Entra 注册桌面应用并填写客户端 ID；不填也可以跳过同步。"
            )

    def _show_result(self, _ok, text):
        if self.cfg.personal_cloud_connected.value:
            self.message.setText(text)

    def _on_action(self):
        from app.core.sync.onedrive import connect_account, validate_client_id

        if self._cancel is not None:
            self._cancel.set()
            self.message.setText("正在取消授权…")
            return
        if not self.cfg.personal_cloud_connected.value:
            from app.core.sync.onedrive import validate_client_id

            client_id = self._default_id or self.client_id.text().strip()
            try:
                validate_client_id(client_id)
            except ValueError:
                self.client_id.setFocus(Qt.OtherFocusReason)
                self.message.setText("请先填写 Microsoft 应用客户端 ID，再开始 OAuth 登录。")
                return
        self._begin_login()

    def _begin_login(self):
        from app.core.sync.onedrive import connect_account, validate_client_id

        if self.cfg.personal_cloud_connected.value:
            self.service.disconnect_onedrive()
            return
        try:
            client_id = validate_client_id(self._default_id or self.client_id.text().strip())
        except ValueError as exc:
            self.client_id.setFocus(Qt.OtherFocusReason)
            self.message.setText(str(exc))
            return
        password, ok = QInputDialog.getText(
            self, "同步密码", "输入至少 12 个字符。其他设备连接时请使用同一密码。", QLineEdit.Password
        )
        if not ok:
            return
        if len(password) < 12:
            self.message.setText("同步密码至少需要 12 个字符。")
            return
        cancel = self._cancel = threading.Event()
        done = self._connection_done
        self._refresh()
        self.message.setText("请在浏览器中授权。授权后会检查网盘是否支持安全的多设备同步。")

        def connect():
            try:
                account = connect_account(client_id, password, cancel)
                done.emit(account, "")
            except Exception as exc:
                from app.core.sync.onedrive import OneDriveError

                done.emit(None, str(exc) if isinstance(exc, OneDriveError) else "无法连接 OneDrive，请检查网络后重试。")

        threading.Thread(target=connect, name="OneDriveConnect", daemon=True).start()

    def _finish_connect(self, account, error):
        cancelled = self._cancel is not None and self._cancel.is_set()
        self._cancel = None
        if account is not None and not cancelled and not self.service.connect_onedrive(account):
            error = "无法保存系统凭据，未启用云同步。"
        self._refresh()
        if error or cancelled:
            self.message.setText("已取消授权。" if cancelled else error)

    def refresh_style(self):
        self.setStyleSheet(f"""
            QFrame#personalSection {{background: {Colors.CARD_BG_SOLID}; border: 1px solid {Colors.BORDER}; border-radius: 12px;}}
            QLabel[personalRole="heading"] {{color: {Colors.TEXT_PRIMARY}; {font_size_css(15)} font-weight: 600; background: transparent;}}
            QLabel[personalRole="hint"] {{color: {Colors.TEXT_SECONDARY}; {font_size_css(13)} background: transparent;}}
            QLabel[personalRole="badge"] {{color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; border-radius: 8px; padding: 3px 8px; {font_size_css(12)}}}
        """)
