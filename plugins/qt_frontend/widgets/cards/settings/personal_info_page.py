"""个人信息：与其他配置页共用 Servo，账号凭据仅由桌面端持有。"""

import threading
import time

from PyQt5 import sip
from PyQt5.QtCore import QBuffer, QIODevice, Qt, QTimer, pyqtSignal

from ....dependencies import sync
from ....dependencies import repository
from ....dependencies import base_settings
from .web_settings_page import SettingsWebPage


class PersonalInfoPage(SettingsWebPage):
    _connection_done = pyqtSignal(object, str)
    _progress = pyqtSignal(str)
    _usage_ready = pyqtSignal(object)

    def __init__(self, parent=None):
        self.cfg = base_settings()
        self.service = sync()
        self._cancel = None
        self._message = ""
        self._last_sync = ""
        self.secret_mode_card = None
        self._logins = {name: repository.login_available(name) for name in ("Gitee", "GitHub")}
        self._avatar_key = None
        self._avatar_url = ""
        self._token_usage = None
        self._usage_started = False
        self._usage_loading = False
        super().__init__(
            {"sections": [{"rows": [{"type": "personal", "key": "profile"}]}]},
            values_provider=self._values,
            writers={"nickname": self._save_nickname, "auto": self._toggle_auto,
                     "secretToggle": self._on_secret_toggle},
            actions={"gitee": lambda: self._login("Gitee"), "github": lambda: self._login("GitHub"),
                     "disconnect": self._disconnect, "sync": self._sync, "cancel": self._abort,
                     "retryUsage": self._retry_usage,
                     "secretKeyring": lambda: self._on_secret_mode("keyring"),
                     "secretPasswordMode": lambda: self._on_secret_mode("password"),
                     "secretPassword": self._on_secret_password, "secretForget": self._on_forget_secret_password},
            parent=parent,
        )
        self._connection_done.connect(self._finish_connect)
        self._progress.connect(self._notify)
        self._usage_ready.connect(self._on_usage_ready)
        self.cfg.secret_mode.valueChanged.connect(self._refresh)
        self.cfg.secret_kdf_salt.valueChanged.connect(self._refresh)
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
        if locked:
            status = "密钥已锁定，请输入密码解锁"
        elif mode == "none":
            status = "不加密，API Key 明文保存在配置和私有云仓库"
        elif mode == "keyring":
            status = "本机保存在系统凭据库，云端私有仓库同步明文"
        elif has_password:
            status = "密码已设置，密钥可加密同步"
        else:
            status = "请先设置加密密码"
        return {"mode": mode, "locked": locked, "hasPassword": has_password,
                "keyCount": local_keys, "cipherCount": ciphertexts, "status": status}

    def _on_secret_mode(self, mode):
        card = self.secret_mode_card
        if card is not None:
            card._on_row_selected(mode)
            self._refresh()

    def _on_secret_toggle(self, value: str):
        # setValue 传字符串。取消弹窗不会触发 valueChanged，仍要回显实际状态。
        if self.secret_mode_card is not None and value in ("true", "false"):
            self.secret_mode_card._on_switch_changed(value == "true")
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
        avatar = self.service.avatar if account else None
        key = avatar if isinstance(avatar, bytes) else avatar.cacheKey() if avatar else None
        if key != self._avatar_key:
            self._avatar_key = key
            self._avatar_url = ""
            from .avatar import avatar_pixmap

            if key and (pixmap := avatar_pixmap(avatar)) is not None:
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                thumb = pixmap.scaled(192, 192, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                if thumb.save(buf, "PNG"):
                    self._avatar_url = "data:image/png;base64," + bytes(buf.data().toBase64()).decode("ascii")

        try:
            count = len(repository.sync_providers(self.cfg.llm_saved_providers.value))
        except repository.SyncError:
            count = "重名，请检查"

        self._kick_token_usage()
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
            "lastSync": self._last_sync,
            "tokenUsage": self._token_usage, "usageLoading": self._usage_loading,
        }}

    def _refresh(self, _value=None):
        self.call_js("updatePersonal", self._values()["profile"])

    def showEvent(self, event):
        super().showEvent(event)
        if not self._usage_loading:
            self._usage_started = False
        self._kick_token_usage()

    def _kick_token_usage(self):
        """后台聚合近一年 token 用量，重新进入页面时补齐新增会话。"""
        if self._usage_started:
            return
        self._usage_started = True
        self._usage_loading = True
        threading.Thread(target=self._load_token_usage, name="TokenUsageStats", daemon=True).start()

    def _retry_usage(self):
        if self._usage_loading or not (self._token_usage or {}).get("stale"):
            return
        self._usage_started = False
        self._refresh()  # 构造快照时启动统计，保留原图表与展开状态。

    def _load_token_usage(self):
        data = None
        try:
            from ....dependencies import token_usage_stats

            data = token_usage_stats.load_daily_usage()
        except Exception:
            data = None
        try:
            if not sip.isdeleted(self):
                self._usage_ready.emit(data)
        except RuntimeError:
            pass

    def _on_usage_ready(self, data):
        self._usage_loading = False
        if data is None:
            data = dict(self._token_usage or {}, stale=True)
        self._token_usage = data
        self._refresh()

    def _notify(self, message):
        self._message = message
        self._refresh()

    def _show_result(self, ok, message):
        if self.cfg.personal_cloud_connected.value:
            if ok:
                self._last_sync = time.strftime("%H:%M")
            self._notify(message)
            if (ok and self.cfg.secrets_locked and self.isVisible() and self.secret_mode_card is not None
                    and not self.cfg._unlock_prompt_claimed):
                # 个人页可能是首次启动时唯一的界面，不能依赖创建聊天标签后才弹窗。
                self.cfg._unlock_prompt_claimed = True
                QTimer.singleShot(0, self._prompt_unlock)

    def _prompt_unlock(self):
        if self.cfg.secrets_locked and self.cfg.personal_cloud_connected.value:
            self._on_secret_password()

    def _save_nickname(self, text):
        self.cfg.set(self.cfg.personal_nickname, text.strip()[:40], save=True)
        self._refresh()  # 昵称在封面直接回显，不覆盖云同步结果。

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
            self._notify(f"请先选择 {names} 登录，授权后会自动开始首次同步。" if names else "当前版本尚未启用浏览器授权。")

    def _abort(self):
        if self._cancel:
            self._cancel.set()
            self._notify("正在取消登录…")

    def _disconnect(self):
        if self.cfg.personal_cloud_connected.value:
            self.service.disconnect_account()
            if not self.cfg.personal_cloud_connected.value:
                self._last_sync = ""
                self._notify("已断开，本地和远端配置均保留。")

    def _login(self, provider):
        from ....dependencies import secret_store

        if self._cancel or self.cfg.personal_cloud_connected.value:
            return
        if not self._logins.get(provider):
            self._notify(f"当前版本尚未启用 {provider} 浏览器授权。")
            return
        if not secret_store.SecretStore().available:
            self._notify("系统凭据库不可用，未开始授权。")
            return
        self._cancel = cancel = threading.Event()
        self._notify(f"正在准备 {provider} 登录…")

        def work():
            account, error = None, ""
            try:
                account = repository.authorize(provider, cancel, self._progress.emit)
            except repository.SyncError as exc:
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
