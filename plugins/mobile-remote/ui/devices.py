"""配对设备按标识确认断开，不因列表变化误断开新设备。"""

import time
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from .settings_layout import button, label


def last_seen(device):
    stamp = device.get("last_seen") or device.get("created_at")
    if not stamp:
        return "已配对"
    return "最近访问  " + time.strftime("%m 月 %d 日  %H:%M", time.localtime(stamp))


class DeviceActions:
    def _toggle_devices(self):
        opened = self._devices_box.isHidden()
        self._devices_box.setVisible(opened)
        self._pending_revoke = ()
        self._refresh()
        if opened:
            self.ensureWidgetVisible(self._revoke_btn)

    def _show_devices(self, devices):
        pairs = {d["device_id"]: d for d in devices}
        summary = f"{len(devices)} 台设备  ·  " + last_seen(
            max(devices, key=lambda d: d.get("last_seen", 0), default={})
        )
        self._devices_label.setText(summary if devices else "配对成功后，可在这里管理设备")
        self._manage.setVisible(bool(devices))
        if not devices:
            self._devices_box.hide()
        self._manage.setText("管理  ▾" if self._devices_box.isHidden() else "收起  ▴")
        ids = frozenset(pairs)
        if self._pending_revoke and self._pending_revoke[0] != ids:
            self._pending_revoke = ()
        if self._devices_box.isHidden():
            return
        if self._previous_devices != devices:
            self._previous_devices = [d.copy() for d in devices]
            while self._device_rows.count():
                self._device_rows.takeAt(0).widget().deleteLater()
            for d in devices:
                row = QWidget()
                line = QHBoxLayout(row)
                line.setContentsMargins(0, 4, 0, 4)
                line.addWidget(label(d["name"] + "   ·   " + last_seen(d)), 1)
                line.addWidget(button("断开", lambda _, key=d["device_id"]: self._ask_revoke(key)))
                self._device_rows.addWidget(row)
        pending = bool(self._pending_revoke)
        self._confirm_revoke.setVisible(pending)
        self._revoke_btn.setText("取消" if pending else "全部断开")
        self._revoke_btn.setVisible(pending or len(devices) > 1)
        if pending:
            key = self._pending_revoke[1]
            target = pairs[key]["name"] if key else f"全部 {len(ids)} 台设备"
            self._revoke_hint.setText(f"断开「{target}」后需重新配对。")
        else:
            self._revoke_hint.clear()

    def _ask_revoke(self, key):
        ids = frozenset(d["device_id"] for d in self._service.auth.devices())
        self._pending_revoke = (ids, key) if ids and (not key or key in ids) else ()
        self._refresh()

    def _on_revoke_all(self):
        if self._pending_revoke:
            self._pending_revoke = ()
            self._refresh()
        else:
            self._ask_revoke(None)

    def _commit_revoke(self):
        if not self._pending_revoke or not self._confirm_revoke.isVisible():
            return
        (ids, key), self._pending_revoke = self._pending_revoke, ()
        auth = self._service.auth
        if ids == frozenset(d["device_id"] for d in auth.devices()):
            try:
                if key:
                    auth.revoke(key)
                else:
                    auth.revoke_all()
                self._error = ""
            except OSError:
                self._error = "断开失败，请检查插件数据目录的写入权限。"
        self._refresh()
