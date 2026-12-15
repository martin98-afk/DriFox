"""具有独立系统设置页的电脑控制插件。"""

from __future__ import annotations
import importlib.util
import os
import sys
from pathlib import Path
from PyQt5.QtCore import QThread, Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices, QFont
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import SwitchButton, isDarkTheme
from app.plugins.sdk import caps_for

_NAME = "system-computer-use"
_progress = None


class _Probe(QThread):
    result_ready = pyqtSignal(bool, str)

    def run(self):
        module = next(
            (
                loaded
                for name, loaded in tuple(sys.modules.items())
                if name.startswith("_plugin_tool_system-computer-use_")
                and callable(getattr(loaded, "check_runtime", None))
            ),
            None,
        )
        if module is not None:
            ok, text = module.check_runtime()
            self.result_ready.emit(ok, text)
            return
        path = Path(__file__).resolve().parents[1] / "tools" / "computer_use.py"
        spec = importlib.util.spec_from_file_location("_drifox_computer_use_probe", path)
        if spec is None or spec.loader is None:
            self.result_ready.emit(False, "电脑控制工具文件不可用。")
            return
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            ok, text = module.check_runtime()
        except Exception as exc:  # noqa: BLE001
            ok, text = False, f"驱动检查失败：{str(exc)[:240]}"
        self.result_ready.emit(ok, text)


class _SettingsPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.read = caps_for("plugin.config.read", plugin=_NAME, surface="ui")
        self.write = caps_for("plugin.config.write", plugin=_NAME, surface="ui")
        self.probe = None
        self._build()
        self._load()

    def _get(self, key, default):
        try:
            value = self.read(key, default) if self.read else default
            return default if value is None else value
        except Exception:  # noqa: BLE001
            return default

    def _save(self, key, value):
        if self.write:
            self.write(key, value)
        if _progress and key in {"show_progress", "enabled", "show_preview", "capture_scope"}:
            _progress.configure(key, value)

    def _build(self):
        dark = isDarkTheme()
        bg, border = ("#20242D", "#353C49") if dark else ("#FFFFFF", "#E4E9F2")
        fg, muted = ("#F3F6FC", "#AAB4C5") if dark else ("#1C2638", "#65738A")
        accent = "#80A7FF" if dark else "#356AF5"
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 26, 30, 30)
        root.setSpacing(16)
        hero = QFrame(self)
        hero.setObjectName("computerHero")
        hero.setStyleSheet(
            "QFrame#computerHero { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, "
            + f"stop:0 {'#19294A' if dark else '#EAF1FF'}, stop:1 {'#252846' if dark else '#F2EEFF'}); "
            + f"border:1px solid {'#38466B' if dark else '#DCE5FA'}; border-radius:18px; }}"
        )
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(22, 18, 22, 20)
        overline = QLabel("DRIFOX  ·  CUA DRIVER", hero)
        overline.setStyleSheet(f"color:{accent}; font-size:11px; font-weight:700; background:transparent;")
        title = QLabel("电脑控制", hero)
        title.setStyleSheet(f"color:{fg}; font-size:25px; font-weight:700; background:transparent;")
        desc = QLabel("看懂应用界面，执行操作，并在关键步骤后检查结果。", hero)
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color:{muted}; font-size:13px; background:transparent;")
        for widget in (overline, title, desc):
            hl.addWidget(widget)
        root.addWidget(hero)

        grid = QGridLayout()
        grid.setSpacing(10)
        for col, (index, title, desc) in enumerate(
            (
                ("01", "识别界面", "窗口元素与截图"),
                ("02", "精确操作", "点击、输入和快捷键"),
                ("03", "检查结果", "批量执行与状态校验"),
            )
        ):
            tile = QFrame(self)
            tile.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid {border}; border-radius:12px; }}")
            layout = QVBoxLayout(tile)
            layout.setContentsMargins(13, 10, 10, 11)
            for text, color, style in (
                (index, accent, "font-size:11px; font-weight:700"),
                (title, fg, "font-size:13px; font-weight:650"),
                (desc, muted, "font-size:11px"),
            ):
                label = QLabel(text, tile)
                label.setStyleSheet(f"color:{color}; {style}; border:none; background:transparent;")
                layout.addWidget(label)
            grid.addWidget(tile, 0, col)
        root.addLayout(grid)

        access = self._section("访问设置", bg, border, fg)
        self.enabled = SwitchButton("关闭", access)
        self.enabled.setTextColor("#263852", "#E7EEFC")
        self.enabled.checkedChanged.connect(self._enabled_changed)
        self.scope = QComboBox(access)
        self.scope.addItem("指定应用窗口", "window")
        self.scope.addItem("整个桌面", "desktop")
        self.scope.currentIndexChanged.connect(lambda: self._save("capture_scope", self.scope.currentData()))
        self.steps = QSpinBox(access)
        self.steps.setRange(1, 30)
        self.steps.setSuffix(" 步")
        self.steps.valueChanged.connect(lambda value: self._save("max_steps", value))
        self._row(access, "电脑控制", "关闭后工具不会读取屏幕或执行输入。", self.enabled)
        self._row(access, "访问范围", "整个桌面会允许读取桌面上的其他应用和通知。", self.scope)
        self._row(access, "批量操作上限", "限制一次执行中的连续动作数量。", self.steps)
        root.addWidget(access)

        feedback = self._section("操作反馈", bg, border, fg)
        self.feedback = {}
        for key, title, detail in (
            ("show_progress", "操作小窗", "每个会话独立显示。多个标签同时请求时，按次排队使用桌面。"),
            ("show_preview", "显示最近截图", "仅复用指定应用窗口的截图，可能显示敏感信息。"),
            ("show_cursor", "AI 光标", "驱动支持时，在下次操作时显示光标和会话标记。"),
        ):
            switch = SwitchButton(feedback)
            switch.setOnText("开启")
            switch.setOffText("关闭")
            switch.setTextColor("#263852", "#E7EEFC")
            self.feedback[key] = switch
            switch.checkedChanged.connect(lambda checked, k=key: self._save(k, bool(checked)))
            self._row(feedback, title, detail, switch)
        self.feedback["show_progress"].checkedChanged.connect(self._sync_preview)
        self.scope.currentIndexChanged.connect(self._sync_preview)
        root.addWidget(feedback)

        system = self._section("系统权限与驱动", bg, border, fg)
        info = QLabel(self._permission_text(), system)
        info.setWordWrap(True)
        info.setStyleSheet(f"color:{muted}; font-size:12px; border:none; background:transparent;")
        buttons = QHBoxLayout()
        self.permission = QPushButton(self._permission_button_text(), system)
        self.permission.clicked.connect(self._open_permissions)
        self.check = QPushButton("检查驱动", system)
        self.check.clicked.connect(self._check_driver)
        self.status = QLabel("尚未检查", system)
        self.status.setStyleSheet(f"color:{muted}; font-size:11px; border:none; background:transparent;")
        for button in (self.permission, self.check):
            button.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(button)
        buttons.addWidget(self.status, 1)
        system.layout().addWidget(info)
        system.layout().addLayout(buttons)
        root.addWidget(system)

        caution = QLabel(
            "电脑控制是高权限工具。启用后，还需在「插件 → 权限」中允许电脑控制。CUA Driver 会校验受保护的操作。", self
        )
        caution.setWordWrap(True)
        caution.setStyleSheet(f"color:{muted}; font-size:11px; padding:3px 2px; background:transparent;")
        root.addWidget(caution)
        root.addStretch(1)
        self.setStyleSheet(
            f"QLabel {{ color:{fg}; }} QComboBox,QSpinBox,QPushButton {{ min-height:30px; border:1px solid {border}; border-radius:7px; padding:3px 9px; color:{fg}; background:{bg}; }} QPushButton:hover {{ border-color:{accent}; color:{accent}; }}"
        )

    def _section(self, title, bg, border, fg):
        frame = QFrame(self)
        frame.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid {border}; border-radius:13px; }}")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 13, 16, 14)
        layout.setSpacing(10)
        label = QLabel(title, frame)
        font = QFont(label.font())
        font.setPointSize(13)
        font.setBold(True)
        label.setFont(font)
        label.setStyleSheet(f"color:{fg}; border:none; background:transparent;")
        layout.addWidget(label)
        return frame

    def _row(self, frame, title, detail, control):
        row, copy = QHBoxLayout(), QVBoxLayout()
        copy.setSpacing(2)
        muted = "#AAB4C5" if isDarkTheme() else "#65738A"
        for text, style in ((title, "font-weight:600; font-size:13px"), (detail, f"color:{muted}; font-size:12px")):
            label = QLabel(text, frame)
            label.setWordWrap(True)
            label.setStyleSheet(f"{style}; border:none; background:transparent;")
            copy.addWidget(label)
        row.addLayout(copy, 1)
        row.addWidget(control, 0, Qt.AlignVCenter)
        frame.layout().addLayout(row)

    def _load(self):
        enabled = bool(self._get("enabled", False))
        self.enabled.blockSignals(True)
        self.enabled.setChecked(enabled)
        self.enabled.setText("已启用" if enabled else "关闭")
        self.enabled.blockSignals(False)
        self.scope.blockSignals(True)
        self.scope.setCurrentIndex(max(0, self.scope.findData(self._get("capture_scope", "window"))))
        self.scope.blockSignals(False)
        try:
            value = max(1, min(30, int(self._get("max_steps", 12))))
        except ValueError, TypeError:
            value = 12
        self.steps.blockSignals(True)
        self.steps.setValue(value)
        self.steps.blockSignals(False)
        for key, switch in self.feedback.items():
            switch.blockSignals(True)
            switch.setChecked(bool(self._get(key, key != "show_preview")))
            switch.blockSignals(False)
        self._sync_preview()

    def _sync_preview(self):
        self.feedback["show_preview"].setEnabled(
            self.feedback["show_progress"].isChecked() and self.scope.currentData() == "window"
        )

    def _enabled_changed(self, value):
        self.enabled.setText("已启用" if value else "关闭")
        self._save("enabled", bool(value))

    def _permission_button_text(self):
        if sys.platform == "darwin":
            return "打开系统隐私设置"
        return "查看屏幕环境" if sys.platform.startswith("linux") else "查看系统权限说明"

    def _permission_text(self):
        if sys.platform == "darwin":
            return "macOS：为 DriFox 授权「辅助功能」和「屏幕录制」。修改授权后请重新启动 DriFox。"
        if sys.platform.startswith("linux"):
            return "Linux：需要 X11 会话和桌面辅助功能服务。Wayland 会话下桌面输入不可用。"
        return "Windows：首次使用时请允许 DriFox 访问桌面。部分受系统策略保护的窗口无法自动化。"

    def _open_permissions(self):
        if sys.platform == "darwin":
            QDesktopServices.openUrl(
                QUrl("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")
            )
        elif sys.platform.startswith("linux"):
            session = os.environ.get("XDG_SESSION_TYPE") or "未知"
            self.status.setText(f"当前会话：{session}")
        else:
            self.status.setText("请检查系统隐私设置和 DriFox 的应用权限。")

    def _check_driver(self):
        if self.probe and self.probe.isRunning():
            return
        self.check.setEnabled(False)
        self.status.setText("正在检查…")
        self.probe = _Probe(self)
        self.probe.result_ready.connect(self._probe_finished)
        self.probe.start()

    def _probe_finished(self, ok, text):
        self.check.setEnabled(True)
        self.status.setText(text)
        self.status.setStyleSheet(f"color:{'#3A9A68' if ok else '#D57B32'}; font-size:11px; background:transparent;")


def register_ui(registry):
    global _progress
    registry.register_settings_tab(
        _NAME,
        "computer_use",
        "电脑控制",
        _SettingsPage,
        priority=40,
        metadata={"description": "桌面访问范围、批量动作上限和驱动状态"},
    )
    if isinstance(QApplication.instance(), QApplication) and hasattr(registry, "register_service"):
        from .progress import Progress

        _progress = Progress(caps_for("session.read", plugin=_NAME, surface="ui"))
        registry.register_service(_NAME + ".progress", _progress, plugin_name=_NAME)


def unload_ui(registry):
    global _progress
    if _progress:
        _progress.stop()
        _progress.deleteLater()
        _progress = None
