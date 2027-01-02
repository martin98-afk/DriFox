"""个人信息：与其他配置页共用 Servo，账号凭据仅由桌面端持有。"""

import threading
import time

from PyQt5 import sip
from PyQt5.QtCore import QBuffer, QIODevice, Qt, QTimer, pyqtSignal

from ....dependencies import personal_sync, secret_preferences
from ....dependencies import base_settings
from .web_settings_page import SettingsWebPage


class PersonalInfoPage(SettingsWebPage):
    _progress = pyqtSignal(str)
    _usage_ready = pyqtSignal(object)

    def __init__(self, parent=None):
        self.cfg = base_settings()
        self._cancel = None
        self._message = ""
        self._last_sync = ""
        self.secret_mode_card = None
        self._logins = personal_sync.login_options()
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
        self._progress.connect(self._notify)
        self._usage_ready.connect(self._on_usage_ready)
        self.cfg.secret_mode.valueChanged.connect(self._refresh)
        self.cfg.secret_kdf_salt.valueChanged.connect(self._refresh)
        self.destroyed.connect(personal_sync.subscribe(changed=self._refresh, done=self._show_result))
        for item in (self.cfg.llm_saved_providers,
                     self.cfg.personal_cloud_connected, self.cfg.personal_nickname, self.cfg.personal_cloud_auto):
            item.valueChanged.connect(self._refresh)

    def bind_secret_mode_card(self, card):
        self.secret_mode_card = card
        self._refresh()

    @staticmethod
    def _secret_key_status(profile):
        mode = profile["secretMode"]
        locked = profile["secretsLocked"]
        has_password = profile["hasSecretPassword"]
        local_keys = profile["secretKeyCount"]
        ciphertexts = profile["cipherCount"]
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

    def _values(self):
        profile = personal_sync.profile()
        avatar = profile.pop("avatar")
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

        self._kick_token_usage()
        if profile["providerCount"] is None:
            profile["providerCount"] = "重名，请检查"
        return {"profile": {
            **profile, "logins": self._logins, "avatar": self._avatar_url,
            "encryption": self._secret_key_status(profile),
            "authorizing": self._cancel is not None, "cancelling": bool(self._cancel and self._cancel.is_set()),
            "message": self._message,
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
                    and secret_preferences.claim_unlock_prompt()):
                # 个人页可能是首次启动时唯一的界面，不能依赖创建聊天标签后才弹窗。
                QTimer.singleShot(0, self._prompt_unlock)

    def _prompt_unlock(self):
        if self.cfg.secrets_locked and self.cfg.personal_cloud_connected.value:
            self._on_secret_password()

    def _save_nickname(self, text):
        personal_sync.save_nickname(text)
        self._refresh()  # 昵称在封面直接回显，不覆盖云同步结果。

    def _toggle_auto(self, value):
        personal_sync.set_auto(value == "true")
        self._refresh()

    def _sync(self):
        if not personal_sync.request_sync():
            names = " 或 ".join(name for name, ready in self._logins.items() if ready)
            self._notify(f"请先选择 {names} 登录，授权后会自动开始首次同步。" if names else "当前版本尚未启用浏览器授权。")

    def _abort(self):
        if self._cancel:
            self._cancel.set()
            self._notify("正在取消登录…")

    def _disconnect(self):
        if personal_sync.disconnect():
            self._last_sync = ""
            self._notify("已断开，本地和远端配置均保留。")

    def _login(self, provider):
        if self._cancel or self.cfg.personal_cloud_connected.value:
            return
        self._cancel = cancel = threading.Event()
        self.destroyed.connect(cancel.set)
        self._notify(f"正在准备 {provider} 登录…")

        def finished(message):
            if not sip.isdeleted(self) and self._cancel is cancel:
                self.destroyed.disconnect(cancel.set)
                self._cancel = None
                self._notify(message)

        personal_sync.login(provider, cancel, self._progress.emit, finished)
