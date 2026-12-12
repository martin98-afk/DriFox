"""个人信息与账户云同步的统一设置入口。"""
import threading

from PyQt5 import sip
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QVBoxLayout, QWidget
from qfluentwidgets import LineEdit, PrimaryPushButton, PushButton

from app.utils.config import Settings
from app.utils.design_tokens import Colors, font_size_css


class PersonalInfoPage(QWidget):
    _connection_done = pyqtSignal(object, str, bool)
    _sync_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from app.core.sync.config_sync import ConfigSyncService
        from app.core.sync.onedrive import default_client_id

        self.cfg = Settings.get_instance()
        self.service = ConfigSyncService.get_instance()
        self._default_id = default_client_id()
        self._cancel = None
        self._preparing = False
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
        sync.addWidget(self._label("OneDrive 个人账户（Microsoft 个人账号）", "heading"))
        sync.addWidget(self._label("仅访问 DriFox 专属文件夹。同步数据在本机加密；不连接也能正常使用。", "hint"))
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
        self.retry.setVisible(connected)
        self.retry.setEnabled(connected and state != "syncing")
        self.action.setEnabled(connected or bool(self._default_id))
        if self._cancel is not None:
            self.action.setText("取消连接" if self._preparing else "取消授权")
            self.status.setText("检查中" if self._preparing else "授权中")
        elif connected:
            labels = {"idle": "已连接", "syncing": "同步中", "error": "同步失败", "disabled": "等待同步"}
            self.status.setText(labels.get(state, "已连接"))
            self.action.setText("断开连接")
        elif self._default_id:
            self.status.setText("未连接")
            self.action.setText("使用 Microsoft 登录")
            self.message.setText("将在系统浏览器中登录 Microsoft 个人账户。")
        else:
            self.status.setText("暂不可用")
            self.action.setText("Microsoft 登录暂未开放")
            self.message.setText("此版本尚未启用 Microsoft 登录。你可以继续使用本地功能。")

    def _show_result(self, _ok, text):
        if self.cfg.personal_cloud_connected.value:
            self.message.setText(text)

    def _on_action(self):
        if self._cancel is not None:
            self._cancel.set()
            self.action.setEnabled(False)
            self.message.setText("正在取消…")
            return
        if self.cfg.personal_cloud_connected.value:
            self.service.disconnect_onedrive()
            return
        if not self._default_id:
            return
        from app.core.sync.onedrive import authorize_account
        from app.utils.secret_store import SecretStore

        if not SecretStore().available:
            self.message.setText("系统凭据库不可用，请先启用系统钥匙串或凭据服务。")
            return
        self._cancel = threading.Event()
        self._run_step(authorize_account, self._default_id)

    def _run_step(self, operation, *args, preparing=False):
        from app.core.sync.onedrive import OneDriveError

        cancel = self._cancel
        self._preparing = preparing
        self._refresh()
        self.message.setText("正在检查 OneDrive 同步目录…" if preparing else "请在浏览器中完成 Microsoft 授权。")

        def worker():
            account, error = None, ""
            try:
                account = operation(*args, cancel)
            except OneDriveError as exc:
                error = str(exc)
            except Exception:
                error = "无法连接 OneDrive，请检查网络后重试。"
            if not sip.isdeleted(self):
                self._connection_done.emit(account, error, preparing)

        threading.Thread(target=worker, name="OneDriveConnect", daemon=True).start()

    def _finish_connect(self, account, error, preparing):
        from app.core.sync.onedrive import prepare_sync

        cancelled = self._cancel is None or self._cancel.is_set()
        if not cancelled and account is not None and not preparing:
            password, ok = QInputDialog.getText(
                self, "同步密码", "设置或输入同步密码（至少 12 个字符）。跨设备使用同一密码，请勿输入 Microsoft 账户密码。",
                QLineEdit.Password,
            )
            if not ok:
                cancelled = True
            elif len(password) < 12:
                error = "同步密码至少需要 12 个字符。未启用云同步。"
            else:
                self._run_step(prepare_sync, account, password, preparing=True)
                return
        self._cancel = None
        self._preparing = False
        if preparing and account is not None and not cancelled and not error:
            if not self.service.connect_onedrive(account):
                error = "无法保存系统凭据或其他窗口正在同步，未启用云同步。"
        self._refresh()
        if cancelled:
            self.message.setText("已取消授权。")
        elif error:
            self.message.setText(error)
        elif self.cfg.personal_cloud_connected.value:
            self.message.setText("已连接 OneDrive，正在准备首次同步。")

    def refresh_style(self):
        self.setStyleSheet(f"""
            QFrame#personalSection {{background: {Colors.CARD_BG_SOLID}; border: 1px solid {Colors.BORDER}; border-radius: 12px;}}
            QLabel[personalRole="heading"] {{color: {Colors.TEXT_PRIMARY}; {font_size_css(15)} font-weight: 600; background: transparent;}}
            QLabel[personalRole="hint"] {{color: {Colors.TEXT_SECONDARY}; {font_size_css(13)} background: transparent;}}
            QLabel[personalRole="badge"] {{color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; border-radius: 8px; padding: 3px 8px; {font_size_css(12)}}}
        """)
