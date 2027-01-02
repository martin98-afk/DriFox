"""首次使用时的模型、账户与安全设置入口。"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from ..qt.info_bar import InfoBar
from ..qt.controls import PrimaryPushButton, PushButton, ScrollArea, TransparentPushButton

from ..dependencies import base_settings
from ..utils.design_tokens import Colors, font_size_css
from ..dependencies import safe_mode
from ..dependencies import secret_preferences
from ..utils.appearance import get_font_family_css, get_icon


def _label(text, role):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setProperty("role", role)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return label


class FirstRunGuide(ScrollArea):
    addProvider = pyqtSignal()
    chooseModel = pyqtSignal()
    openAccount = pyqtSignal()
    openSecrets = pyqtSignal()
    openSecurity = pyqtSignal()
    finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cfg = base_settings()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        surface = QWidget()
        self.setWidget(surface)
        self.viewport().setAutoFillBackground(False)
        surface.setAutoFillBackground(False)
        outer = QHBoxLayout(surface)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.addStretch(1)
        column = QWidget(surface)
        column.setMaximumWidth(640)
        outer.addWidget(column, 100)
        outer.addStretch(1)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addStretch()

        hero = QFrame()
        hero.setObjectName("guideHero")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(22, 18, 22, 18)
        intro = QVBoxLayout()
        intro.setSpacing(5)
        intro.addWidget(_label("欢迎使用 DriFox", "title"))
        self.model_status = _label("", "hint")
        intro.addWidget(self.model_status)
        intro.addSpacing(7)
        self.primary = PrimaryPushButton(hero)
        self.primary.clicked.connect(self._advance)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.primary)
        self.skip = TransparentPushButton("稍后设置", hero)
        self.skip.setToolTip("先进入首页，之后可在输入框下方选择模型")
        self.skip.clicked.connect(self.finished)
        actions.addWidget(self.skip)
        actions.addStretch()
        intro.addLayout(actions)
        hero_layout.addLayout(intro, 1)
        logo = QLabel(hero)
        logo.setPixmap(QIcon(":/icons/drifox.ico").pixmap(60, 60))
        hero_layout.addWidget(logo, 0, Qt.AlignVCenter)
        layout.addWidget(hero)

        layout.addWidget(_label("账户与安全（可稍后设置）", "heading"))
        panel = QFrame()
        panel.setObjectName("guidePanel")
        rows = QVBoxLayout(panel)
        rows.setContentsMargins(16, 3, 16, 3)
        rows.setSpacing(0)
        self._icons = []
        self.key_status, key_button = self._row(rows, "锁定", "API Key 保存方式", "选择方式")
        key_button.clicked.connect(self.openSecrets)
        self.account_status, self.account_button = self._row(rows, "network", "账户云同步", "配置同步")
        self.account_button.clicked.connect(self.openAccount)
        security_hint, security_button = self._row(rows, "shield-check", "工具安全", "安全中心")
        security_hint.setText("设置读写文件、执行命令前的检查和审批方式。")
        security_button.clicked.connect(self.openSecurity)
        mode_hint, mode_button = self._row(
            rows, "plug", "插件启动模式", "恢复正常模式" if safe_mode.is_safe_mode() else "切换到安全模式"
        )
        mode_hint.setText(
            "安全模式 · 本次仅加载系统插件。"
            if safe_mode.is_safe_mode()
            else "正常模式 · 可重启并临时停用用户插件来排查问题。"
        )
        mode_button.clicked.connect(self._choose_startup_mode)
        layout.addWidget(panel)
        layout.addStretch()

        for item in (self.cfg.secret_mode, self.cfg.personal_cloud_connected):
            item.valueChanged.connect(self._refresh_preferences)
        self._refresh_preferences()
        self.refresh_style()
        self.update_progress(False, "")

    def _row(self, rows, icon_name, title, action):
        if rows.count():
            line = QFrame()
            line.setObjectName("guideDivider")
            line.setFixedHeight(1)
            rows.addWidget(line)
        row = QHBoxLayout()
        row.setContentsMargins(0, 10, 0, 10)
        row.setSpacing(12)
        icon = QLabel()
        icon.setObjectName("guideIcon")
        icon.setAlignment(Qt.AlignCenter)
        icon.setFixedSize(32, 32)
        self._icons.append((icon, icon_name))
        row.addWidget(icon)
        copy = QVBoxLayout()
        copy.setSpacing(3)
        copy.addWidget(_label(title, "heading"))
        hint = _label("", "hint")
        copy.addWidget(hint)
        row.addLayout(copy, 1)
        button = PushButton(action, self)
        button.setAccessibleName(f"{title}，{action}")
        row.addWidget(button)
        rows.addLayout(row)
        return hint, button

    def refresh_style(self):
        Colors.refresh()
        self.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QFrame#guideHero {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 {Colors.CONTENT_BG}, stop:1 {Colors.TAB_ACTIVE_BG});
                border: 1px solid {Colors.BORDER}; border-radius: 14px;
            }}
            QFrame#guidePanel {{
                background: {Colors.CARD_BG_SOLID}; border: 1px solid {Colors.BORDER}; border-radius: 12px;
            }}
            QFrame#guideDivider {{ background: {Colors.BORDER}; }}
            QLabel#guideIcon {{ background: {Colors.HOVER_BG}; border-radius: 8px; }}
            QLabel[role] {{ color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} }}
            QLabel[role="title"] {{ {font_size_css(25)} font-weight: 650; }}
            QLabel[role="heading"] {{ {font_size_css(15)} font-weight: bold; }}
            QLabel[role="hint"] {{ {font_size_css(13)} color: {Colors.TEXT_SECONDARY}; }}
        """)
        for label, name in self._icons:
            label.setPixmap(get_icon(name).pixmap(18, 18))

    def _refresh_preferences(self):
        modes = {
            secret_preferences.MODE_KEYRING: "本机使用系统钥匙串。开启云同步后，密钥以明文上传。",
            secret_preferences.MODE_PASSWORD: "密码加密 · 换设备后可用同一密码解锁密钥。",
            secret_preferences.MODE_NONE: "API Key 以明文保存在本机。开启云同步后，私有仓库也会保存明文密钥。",
        }
        mode = self.cfg.secret_mode.value
        hint = modes.get(mode, "选择供应商密钥的保存方式。")
        if mode == secret_preferences.MODE_KEYRING and not secret_preferences.available():
            hint = "钥匙串不可用，密钥将在本机以明文保存。开启云同步后也会上传明文，可改用密码加密。"
        self.key_status.setText(hint)
        connected = self.cfg.personal_cloud_connected.value
        if connected:
            hint, action = "已连接云账户，可在个人信息中管理同步。", "管理同步"
        else:
            hint, action = "可通过 Gitee 或 GitHub 同步偏好和供应商配置，包括 API Key。", "配置同步"
        self.account_status.setText(hint)
        self.account_button.setText(action)
        self.account_button.setAccessibleName(f"账户云同步，{action}")

    def update_progress(self, has_provider: bool, model: str):
        self.has_provider = has_provider
        self.model = model
        if model:
            hint, action = f"当前聊天模型 · {model}", "开始对话"
        elif has_provider:
            hint, action = "已添加供应商。选择聊天模型后就可以发消息了。", "选择模型"
        else:
            hint, action = "选择模型服务，登录或填写 API Key。已有 API 地址可选「自定义供应商」。", "添加供应商"
        self.model_status.setText(hint)
        self.primary.setText(action)
        self.skip.setVisible(not model)

    def _advance(self):
        if self.model:
            self.finished.emit()
        elif self.has_provider:
            self.chooseModel.emit()
        else:
            self.addProvider.emit()

    def _choose_startup_mode(self):
        from ..utils import app_restart as _restart_service
        from .common_dialogs import ConfirmDialog

        safe = safe_mode.is_safe_mode()
        target = "正常模式" if safe else "安全模式"
        description = (
            "重启后将加载系统插件和已启用的用户插件。"
            if safe
            else "本次重启将只加载系统插件。下次从桌面打开 DriFox 时会恢复正常模式。"
        )
        dialog = ConfirmDialog(f"切换到{target}？", description, confirm_text="立即重启", parent=self.window())

        def restart():
            if safe:
                ok = _restart_service.restart_application(drop_args=[safe_mode.SAFE_MODE_FLAG])
            else:
                ok = _restart_service.restart_application(extra_args=[safe_mode.SAFE_MODE_FLAG])
            if not ok:
                InfoBar.error("重启失败", "无法启动新的 DriFox 进程。", parent=self.window())

        dialog.confirmed.connect(restart)
        dialog.exec_()
