# -*- coding: utf-8 -*-
"""即时通讯网关的设置卡，展示插件持有的平台和连接状态。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from loguru import logger
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from drifox_zero.sdk import (
    BodyLabel,
    CaptionLabel,
    StrongBodyLabel,
    SwitchButton,
    TransparentToolButton,
)
from drifox_zero.sdk import AppIcon
from drifox_zero.sdk import bind_theme_qss, caps_for

from drifox_zero.sdk import Colors, font_size_css

icons = caps_for("ui.icons", plugin="system-im", surface="ui") or AppIcon

_PLUGIN_NAME = "system-im"
_POLL_MS = 2000

_STATE_TEXT = {
    "online": "在线",
    "setup": "待配置",
    "offline": "未连接",
    "paused": "服务已停止",
    "connecting": "连接中",
    "off": "已关闭",
    "unavailable": "未就绪",
    "error": "错误",
}


def _resolve_service() -> Optional[Any]:
    from types import SimpleNamespace

    control = caps_for("service.system-im:control", surface="ui")
    if control is None:
        return None
    return SimpleNamespace(
        get_status=lambda: control("status"),
        start=lambda: control("start"),
        stop=lambda: control("stop"),
        set_platform_enabled=lambda pid, enabled: control("set_platform_enabled", pid, enabled),
        restart_platform=lambda pid: control("restart_platform", pid),
    )


def _persist_service_enabled(enabled: bool) -> None:
    write = caps_for("plugin.config.write", plugin=_PLUGIN_NAME, surface="ui")
    if not write or not write("service_enabled", enabled):
        logger.warning("[system-im] 服务开关保存失败")


def _hint_style(widget: QWidget) -> None:
    """说明文字：主题次要色 + 小一号（与 PluginConfigForm 的 configHint 同口径）"""
    bind_theme_qss(
        widget,
        lambda colors: f"color: {colors.TEXT_SECONDARY}; background: transparent; {font_size_css(12)}",
    )


class _PlatformRow(QWidget):
    """一个平台一行：名称 + 状态 + 重连按钮 + 启用开关（普通配置行，无边框）。"""

    def __init__(self, platform_id: str, display_name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.platform_id = platform_id
        self._display_name = display_name or platform_id
        self.setObjectName("imPlatformRow")
        self._setup_ui()
        bind_theme_qss(
            self,
            lambda colors: (
                f"""
            QWidget#imPlatformRow {{
                background: transparent;
                border: none;
                border-bottom: 1px solid {colors.DIVIDER_COLOR};
            }}
            """
            ),
        )

    def _setup_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)

        self.name_label = BodyLabel(self._display_name, self)
        self.name_label.setMinimumWidth(120)
        layout.addWidget(self.name_label)

        self.state_label = CaptionLabel(_STATE_TEXT["unavailable"], self)
        # 错误信息可能较长：允许换行，避免单行撑爆布局把右侧按钮顶出可视区
        self.state_label.setTextFormat(Qt.PlainText)
        self.state_label.setWordWrap(True)
        self.state_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout.addWidget(self.state_label, 1)

        self.reconnect_btn = TransparentToolButton(icons.SYNC, self)
        self.reconnect_btn.setToolTip("重新连接")
        self.reconnect_btn.clicked.connect(self._on_reconnect)
        layout.addWidget(self.reconnect_btn)

        self.enable_switch = SwitchButton(self)
        self.enable_switch.setToolTip("启用该平台并在配置就绪时建立连接")
        self.enable_switch.checkedChanged.connect(self._on_toggled)
        layout.addWidget(self.enable_switch)

    def update_state(self, info: Dict[str, Any]) -> None:
        """按 manager.get_status() 的单平台条目刷新显示。"""
        enabled = bool(info.get("enabled"))
        connected = bool(info.get("connected"))
        available = bool(info.get("available"))
        error = info.get("error") or ""

        running = info.get("running", True)
        connecting = info.get("connecting", enabled and not connected and not error)
        if not running:
            state, color = "paused", Colors.TEXT_MUTED
        elif not available:
            state, color = "unavailable", Colors.TEXT_MUTED
        elif enabled and info.get("config_valid") is False:
            state, color = "setup", Colors.WARNING
            error = info.get("config_error") or "请检查平台设置"
        elif error:
            state, color = "error", Colors.ERROR
        elif not enabled:
            state, color = "off", Colors.TEXT_MUTED
        elif connected:
            state, color = "online", Colors.SUCCESS
        elif connecting:
            state, color = "connecting", Colors.WARNING
        else:
            state, color = "offline", Colors.TEXT_MUTED

        text = _STATE_TEXT[state]
        if state in ("setup", "error"):
            text = f"{text}：{str(error)[:40]}"
        if state == "online" and "last_received" in info:
            timestamp = info["last_received"]
            when = datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M:%S") if timestamp else ""
            text += f" · 最近收信 {when}" if when else " · 本次连接尚未收信"
        if state == "connecting" and info.get("connecting_seconds"):
            text += f"（已等待 {info['connecting_seconds']} 秒）"
        self.state_label.setText(text)
        # 完整错误放 tooltip，避免截断后丢信息
        detail = str(error) if state in ("error", "setup") else ""
        if state == "online" and "account_scoped" in info:
            detail = "会话按机器人账号隔离" if info["account_scoped"] else "当前适配器未提供账号标识"
        self.state_label.setToolTip(detail)
        self.state_label.setStyleSheet(f"color: {color};")
        self.reconnect_btn.setEnabled(running and available and enabled and not connecting and state != "setup")

        if self.enable_switch.isChecked() != enabled:
            self.enable_switch.blockSignals(True)
            self.enable_switch.setChecked(enabled)
            self.enable_switch.blockSignals(False)

    def _on_toggled(self, checked: bool) -> None:
        service = _resolve_service()
        if service is None:
            return
        service.set_platform_enabled(self.platform_id, bool(checked))

    def _on_reconnect(self) -> None:
        service = _resolve_service()
        if service is None:
            return
        service.restart_platform(self.platform_id)


class ImGatewaySettingsCard(QWidget):
    """IM 网关设置卡（插件详情页配置面）。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._rows: Dict[str, _PlatformRow] = {}
        self._syncing = False
        self._timer = QTimer(self)
        self._timer.setInterval(_POLL_MS)
        self._timer.timeout.connect(self._refresh)
        self._setup_ui()
        self._refresh()

    # ── UI ──

    def _setup_ui(self) -> None:
        Colors.refresh()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(StrongBodyLabel("IM 服务", self))

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 7, 0, 7)
        header_layout.setSpacing(8)

        title = BodyLabel("启用服务", header)
        title.setObjectName("fieldLabel")
        header_layout.addWidget(title)

        self._service_state = CaptionLabel("未就绪", header)
        header_layout.addWidget(self._service_state)
        header_layout.addStretch(1)

        self._service_switch = SwitchButton(header)
        self._service_switch.setToolTip("总开关：关闭后停止全部平台连接")
        self._service_switch.checkedChanged.connect(self._on_service_toggled)
        header_layout.addWidget(self._service_switch)
        layout.addWidget(header)

        hint = CaptionLabel("开启后按各平台的配置连接，关闭会断开所有平台。", self)
        hint.setWordWrap(True)
        _hint_style(hint)
        layout.addWidget(hint)

        self._platform_box = QWidget(self)
        self._platform_layout = QVBoxLayout(self._platform_box)
        self._platform_layout.setContentsMargins(0, 4, 0, 0)
        self._platform_layout.setSpacing(0)
        layout.addWidget(self._platform_box)

        self._empty_label = CaptionLabel("请先安装并启用对应的即时通讯平台插件，再到该插件的设置中配置账号。", self)
        self._empty_label.setWordWrap(True)
        bind_theme_qss(self._empty_label, lambda colors: f"color: {colors.TEXT_MUTED}; background: transparent;")
        layout.addWidget(self._empty_label)

        footer = QWidget(self)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 8, 0, 0)
        footer_layout.setSpacing(8)

        self._session_label = CaptionLabel("", footer)
        _hint_style(self._session_label)
        footer_layout.addWidget(self._session_label)
        footer_layout.addStretch(1)

        refresh_btn = TransparentToolButton(icons.SYNC, footer)
        refresh_btn.setToolTip("立即刷新状态")
        refresh_btn.clicked.connect(self._refresh)
        footer_layout.addWidget(refresh_btn)
        layout.addWidget(footer)
        self._data_label = CaptionLabel("", self)
        self._data_label.setTextFormat(Qt.PlainText)
        self._data_label.setWordWrap(True)
        self._data_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._data_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        _hint_style(self._data_label)
        layout.addWidget(self._data_label)

    @staticmethod
    def search_items():
        yield {"key": "service_enabled", "path": ["IM 服务", "启用服务"], "keywords": ["网关开关"]}
        for platform in ImGatewaySettingsCard._platform_defs():
            name = platform.display_name or platform.platform_id
            for action, label in (("enable", "启用平台"), ("reconnect", "重新连接")):
                yield {"key": f"{action}:{platform.platform_id}", "path": ["平台", name, label]}

    def reveal_setting(self, key):
        if key == "service_enabled":
            return self._service_switch
        action, _, pid = key.partition(":")
        row = self._rows.get(pid)
        if row is not None:
            return row.enable_switch if action == "enable" else row.reconnect_btn
        return None

    @staticmethod
    def _platform_defs() -> list:
        try:
            from types import SimpleNamespace

            definitions = caps_for("service.system-im:platform_labels", plugin=_PLUGIN_NAME, surface="ui")
            return [SimpleNamespace(platform_id=pid, display_name=title) for pid, title in definitions()] if definitions else []
        except Exception as e:  # noqa: BLE001 - 注册表不可用按无平台展示
            logger.debug(f"[system-im] 平台注册表查询失败: {e}")
            return []

    def _rebuild_platform_rows(self) -> None:
        """按注册表重建平台行（幂等：清单未变时零操作）。"""
        defs = self._platform_defs()
        ids = [d.platform_id for d in defs]
        changed = ids != list(self._rows)
        old = self._rows
        if changed:
            for pid in old.keys() - set(ids):
                row = old[pid]
                self._platform_layout.removeWidget(row)
                row.hide()
                row.deleteLater()
            self._rows = {}
        for index, d in enumerate(defs):
            row = old.get(d.platform_id)
            title = d.display_name or d.platform_id
            if row is None:
                row = _PlatformRow(d.platform_id, title, self._platform_box)
            elif row._display_name != title:
                row._display_name = title
                row.name_label.setText(title)
            if changed:
                self._rows[d.platform_id] = row
                if self._platform_layout.indexOf(row) != index:
                    self._platform_layout.insertWidget(index, row)
        visible = bool(defs)
        self._platform_box.setVisible(visible)
        self._empty_label.setVisible(not visible)

    # ── 状态 ──

    def _refresh(self) -> None:
        # 平台插件可能在详情页可见时热更新。复用已有轮询，不另设刷新信号。
        self._rebuild_platform_rows()
        service = _resolve_service()
        if service is None:
            self._service_state.setText("未就绪")
            self._service_switch.setEnabled(False)
            self._session_label.setText("")
            self._data_label.hide()
            return
        try:
            status = service.get_status() or {}
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[system-im] 状态读取失败: {e}")
            return
        running = bool(status.get("running"))
        platforms: Dict[str, Any] = status.get("platforms") or {}
        online = sum(1 for p in platforms.values() if p.get("connected"))

        self._service_switch.setEnabled(True)
        if self._service_switch.isChecked() != running:
            self._syncing = True
            self._service_switch.setChecked(running)
            self._syncing = False
        state = "运行中" if running else "已停止"
        if running and not self._rows and not platforms:
            state = "已开启，等待接入平台"
        self._service_state.setText(state)
        self._service_state.setStyleSheet(f"color: {Colors.SUCCESS if running and online else Colors.TEXT_MUTED};")
        self._session_label.setText(
            f"{len(platforms)} 个平台 · {online} 在线 · {int(status.get('session_count') or 0)} 个会话"
        )

        directory = status.get("data_dir")
        self._data_label.setVisible(bool(directory))
        if directory:
            label = f"{status.get('environment', '当前环境')} · 网关数据目录  {directory}"
            if label != self._data_label.text():
                self._data_label.setText(label)
                self._data_label.setToolTip(str(directory))
        for pid, row in self._rows.items():
            row.update_state({**(platforms.get(pid) or {}), "running": running})

    # ── 交互 ──

    def _on_service_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        service = _resolve_service()
        if service is None:
            return
        if checked:
            service.start()
        else:
            service.stop()
        _persist_service_enabled(bool(checked))
        QTimer.singleShot(300, self._refresh)

    # ── 生命周期 ──

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def refresh_style(self) -> None:
        """插件详情页主题刷新入口：重放本子树登记的主题 QSS"""
        from drifox_zero.sdk import replay_theme_qss

        replay_theme_qss(self)
