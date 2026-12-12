"""个人信息：与其他配置页共用 Servo，账号凭据仅由桌面端持有。"""

import threading

from PyQt5 import sip
from PyQt5.QtCore import QBuffer, QIODevice, Qt, pyqtSignal

from app.core.sync.config_sync import ConfigSyncService
from app.core.sync.repository import login_available
from app.utils.config import Settings
from app.widgets.cards.settings.secret_mode_card import SecretModeSettingCard
from app.widgets.cards.settings.web_settings_page import SettingsWebPage


class PersonalInfoPage(SettingsWebPage):
    _connection_done = pyqtSignal(object, str)
    _progress = pyqtSignal(str)

    def __init__(self, parent=None):
        self.cfg = Settings.get_instance()
        self.service = ConfigSyncService.get_instance()
        self._cancel = None
        self._message = ""
        self.secret_mode_card = None
        self._logins = {name: login_available(name) for name in ("Gitee", "GitHub")}
        self._avatar_key = None
        self._avatar_url = ""
        super().__init__(
            {"sections": [{"rows": [{"type": "personal", "key": "profile"}]}]},
            values_provider=self._values,
            writers={"nickname": self._save_nickname, "auto": self._toggle_auto},
            actions={"gitee": lambda: self._login("Gitee"), "github": lambda: self._login("GitHub"),
                     "disconnect": self._disconnect, "sync": self._sync, "cancel": self._abort,
                     "secretMode": lambda: self._on_secret_mode("password"), "secretKeyring": lambda: self._on_secret_mode("keyring"),
                     "secretPasswordMode": lambda: self._on_secret_mode("password"), "secretToggle": self._on_secret_toggle,
                     "secretPassword": self._on_secret_password, "secretForget": self._on_forget_secret_password},
            parent=parent,
        )
        self._connection_done.connect(self._finish_connect)
        self._progress.connect(self._notify)
        self.cfg.secret_mode.valueChanged.connect(self._refresh)
        self.cfg.secret_kdf_salt.valueChanged.connect(self._refresh)
        if self.cfg.secrets_locked:
            from PyQt5.QtCore import QTimer
            QTimer.singleShot(0, self._unlock_secret_key)
        if self.cfg.secrets_locked:
            from PyQt5.QtCore import QTimer
            QTimer.singleShot(0, self._prompt_unlock)
        self.cfg.llm_saved_providers.valueChanged.connect(self._refresh)
        if bool(getattr(self.cfg, "secrets_locked", False)):
            QTimer.singleShot(0, self._prompt_unlock)
        self.service.stateChanged.connect(self._refresh)
        self.service.profileChanged.connect(self._refresh)
        self.service.syncDone.connect(self._show_result)
        for item in (self.cfg.llm_saved_providers,
                     self.cfg.personal_cloud_connected, self.cfg.personal_nickname, self.cfg.personal_cloud_auto):
            item.valueChanged.connect(self._refresh)

    def bind_secret_mode_card(self, card):
        self.secret_mode_card = card
        self._refresh()

    def _secret_key_status(self):
        mode = str(self.cfg.secret_mode.value or "keyring")
        locked = bool(self.cfg.secrets_locked)
        has_password = bool(self.cfg._secret_password or self.cfg._cipher_backup)
        local_keys = self._provider_key_count()
        ciphertexts = len(getattr(self.cfg, "_cipher_backup", {}))
        status = "受设备保护，不同步密钥" if mode == "keyring" else "尚未启用加密" if mode == "none" else (
            "密钥已同步，输入同步密码解锁" if locked else "等待首次同步" if self.cfg.personal_cloud_connected.value else "等待云同步")
        return {"mode": mode, "locked": locked, "hasPassword": has_password,
                "keyCount": local_keys, "cipherCount": ciphertexts, "status": status}

    def _unlock_secret_key(self):
        card = self.secret_mode_card
        if card is None and self.parentWidget() is not None:
            card = self.parentWidget().findChild(SecretModeSettingCard, "personalCloudEncryptionCard")
        if card is not None and self.cfg.secrets_locked:
            card._ensure_unlocked()
            self._refresh()

    def _on_secret_mode(self, mode):
        card = self.secret_mode_card
        if card is not None:
            card._on_row_selected(mode)
            self._refresh()

    def _on_secret_toggle(self, enabled):
        card = self.secret_mode_card
        if card is not None:
            card._on_switch_changed(enabled)
            self._refresh()

    def _on_secret_password(self):
        card = self.secret_mode_card
        if card is not None:
            card._on_set_password()
            self._refresh()

    def _on_forget_secret_password(self):
        card = self.secret_mode_card
        if card is not None:
            card._on_forget_remembered()
            self._refresh()

    def _provider_key_count(self):
        try:
            return sum(bool(info.get("API_KEY")) for info in self.cfg.llm_saved_providers.value.values()
                       if isinstance(info, dict))
        except Exception:
            return 0

    def _values(self):
        connected = bool(self.cfg.personal_cloud_connected.value)
        account = self.service.profile if connected else None
        pixmap = self.service.avatar if account else None
        key = pixmap.cacheKey() if pixmap and not pixmap.isNull() else None
        if key != self._avatar_key:
            self._avatar_key = key
            self._avatar_url = ""
            if key:
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                thumb = pixmap.scaled(192, 192, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                if thumb.save(buf, "PNG"):
                    self._avatar_url = "data:image/png;base64," + bytes(buf.data().toBase64()).decode("ascii")
        from app.core.sync.repository import portable_providers, SyncError

        try:
            count = len(portable_providers(self.cfg.llm_saved_providers.value))
        except SyncError:
            count = "重名，请检查"

        return {"profile": {
            "logins": self._logins,
            "secretMode": self.cfg.secret_mode.value,
            "secretsLocked": bool(self.cfg.secrets_locked),
            "hasSecretPassword": bool(self.cfg._secret_password or self.cfg._cipher_backup),
            "secretKeyCount": self._provider_key_count(),
            "providerCount": count,
            "encryption": self._secret_key_status(),
            "nickname": str(self.cfg.personal_nickname.value or ""), "avatar": self._avatar_url,
            "login": account.login if account else "", "provider": account.provider if account else "",
            "connected": connected, "auto": bool(self.cfg.personal_cloud_auto.value),
            "authorizing": self._cancel is not None, "cancelling": bool(self._cancel and self._cancel.is_set()),
            "status": self.service._state, "message": self._message,
            "secretMode": self.cfg.secret_mode.value,
            "secretsLocked": bool(self.cfg.secrets_locked),
            "hasSecretPassword": bool(self.cfg._secret_password or self.cfg._cipher_backup),
            "secretKeyCount": self._provider_key_count(),
        }}

    def _refresh(self, _value=None):
        self.call_js("updatePersonal", self._values()["profile"])

    def _notify(self, message):
        self._message = message
        self._refresh()

    def _show_result(self, ok, message):
        if self.cfg.personal_cloud_connected.value:
            self._notify(message)

    def _save_nickname(self, text):
        self.cfg.set(self.cfg.personal_nickname, text.strip()[:40], save=True)
        self._notify("本机昵称已保存。")

    def _toggle_auto(self, value):
        enabled = value == "true"
        self.cfg.set(self.cfg.personal_cloud_auto, enabled, save=True)
        self.service.set_auto(enabled)
        self._refresh()

    def _sync(self):
        if self.cfg.personal_cloud_connected.value:
            self.service.request_sync()
        else:
            names = " 或 ".join(name for name, ready in self._logins.items() if ready)
            self._notify(f"请先选择 {names} 登录，再点击立即同步。" if names else "当前版本尚未启用浏览器授权。")

    def _abort(self):
        if self._cancel:
            self._cancel.set()
            self._notify("正在取消登录…")

    def _disconnect(self):
        if self.cfg.personal_cloud_connected.value:
            self.service.disconnect_account()
            if not self.cfg.personal_cloud_connected.value:
                self._notify("已断开，本地和远端配置均保留。")

    def _login(self, provider):
        from app.core.sync.repository import SyncError, authorize
        from app.utils.secret_store import SecretStore

        if self._cancel or self.cfg.personal_cloud_connected.value:
            return
        if not self._logins.get(provider):
            self._notify(f"当前版本尚未启用 {provider} 浏览器授权。")
            return
        if not SecretStore().available:
            self._notify("系统凭据库不可用，未开始授权。")
            return
        self._cancel = cancel = threading.Event()
        self._notify(f"正在准备 {provider} 登录…")

        def work():
            account, error = None, ""
            try:
                account = authorize(provider, cancel, self._progress.emit)
            except SyncError as exc:
                error = str(exc)
            except Exception:
                error = f"{provider} 授权未完成，请检查网络和仓库权限。"
            if not sip.isdeleted(self):
                self._connection_done.emit(account, error)

        threading.Thread(target=work, name="AccountOAuth", daemon=True).start()

    def _finish_connect(self, account, error):
        cancelled = not self._cancel or self._cancel.is_set()
        self._cancel = None
        if cancelled:
            error = "已取消登录。"
        elif account and not self.service.connect_account(account):
            error = "无法保存凭据或其他窗口正在同步。"
        self._notify(error or "已登录。")
