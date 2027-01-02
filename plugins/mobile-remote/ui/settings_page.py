"""远程对话设置页：手动选择网络，或明确允许启动时恢复。"""

from __future__ import annotations

import logging
import threading
import time

from PyQt5.QtCore import QTimer, Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QApplication, QBoxLayout, QScrollArea
from drifox_zero.sdk import isDarkTheme
from .core.probe import https_origin
from .core.tailscale import DOWNLOAD, login_url

from .appearance import apply_theme
from .connection import render_connection
from .devices import DeviceActions
from .shares import ShareActions
from .settings_layout import build_page

logger = logging.getLogger(__name__)
_LOOKUP_RETRY = 3


class MobileRemoteSettingsPage(QScrollArea, DeviceActions, ShareActions):
    _applied = pyqtSignal(bool, str)
    _found = pyqtSignal(int, int, list)

    def __init__(self, parent=None):
        super().__init__(parent)
        from . import apply_config, get_service

        self._service = get_service()
        self._apply_config = apply_config
        self._error = self._address = self._local_url = ""
        self._applying = self._lookup_failed = False
        self._scan_id = 0
        self._scans = set()
        self._next_lookup = 0
        self._previous_devices, self._pending_revoke = [], ()
        self._qr_key = self._dark = None
        self._local_urls = []
        self._mode = "once"
        self._allow_browser = False
        self._launched = set()
        self._last_route = ""
        self._has_tailscale = self._service.tunnel.installed() is not False
        cfg = self._service.config()
        self._connection_mode = cfg.get("connection_mode")
        self._baseline = cfg["port"], cfg["poll_ms"], cfg["public_url"]
        build_page(self)
        self._auto_start.blockSignals(True)
        self._auto_start.setChecked(cfg.get("auto_start", False))
        self._auto_start.blockSignals(False)
        self._applied.connect(self._on_applied)
        self._found.connect(self._on_found)
        self._discard_changes()
        self._port.valueChanged.connect(self._show_draft)
        self._poll.valueChanged.connect(self._show_draft)
        self._public_url.textChanged.connect(self._show_draft)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()
        self._next_lookup = 0
        self._refresh()

    def hideEvent(self, event):
        self._timer.stop()
        self._clear_lookup()
        self._pending_revoke = ()
        self._stop_box.hide()
        self._confirm_revoke.hide()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "_advanced"):
            return
        width = self.viewport().width()
        self._body.setFixedWidth(min(960, width))
        narrow = width < 595
        self._hero.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)
        pad = 16 if narrow else 26
        self._hero.setContentsMargins(pad, 20, pad, 20)
        self._art.setVisible(self._qr.isHidden() and not narrow)
        for tile in (self._lock_tile, self._phone_tile, self._folder_tile, self._gear_tile):
            tile.setVisible(width >= 460)
        self._layout_actions()

    def _layout_actions(self):
        space = self.viewport().width()
        stack = space < 535 and not self._reset_btn.isHidden()
        self._security_line.setDirection(QBoxLayout.TopToBottom if stack else QBoxLayout.LeftToRight)
        if space >= 595:
            space -= 257
        need = sum(w.sizeHint().width() + 9 for w in self._action_buttons if not w.isHidden())
        self._actions.setDirection(QBoxLayout.TopToBottom if need > space - 64 else QBoxLayout.LeftToRight)

    def _refresh(self):
        if self._dark != isDarkTheme():
            self._dark = isDarkTheme()
            apply_theme(self, self._dark)
        self._auto_start.setText("已开启" if self._auto_start.isChecked() else "已关闭")
        svc = self._service
        running = svc.running()
        opened, url, progress = svc.tunnel.snapshot()
        self._end_btn.setVisible(
            not self._applying and (bool(url) or (not opened and running and svc.host == "0.0.0.0"))
        )
        self._end_btn.setText(("关闭专网" if svc.tunnel.route == "serve" else "关闭公网") if opened else "关闭直连")
        link = svc.tunnel.action_url
        self._action_url = (
            link if isinstance(link, str) and (link == DOWNLOAD or (link and login_url(link) == link)) else ""
        )
        if url and not self._applying:
            self._has_tailscale = True
            self._last_route = ""
        if not (opened and not url) and not self._applying:
            self._allow_browser = False
            self._launched.clear()
        if (
            opened
            and not url
            and self._allow_browser
            and self.isVisible()
            and not self._applying
            and self._action_url
            and self._action_url != DOWNLOAD
            and self._action_url not in self._launched
        ):
            # 仅本页主动发起的连接可打开登录窗口。同一授权地址只打开一次。
            self._launched.add(self._action_url)
            self._install_help()
        self._install.setVisible(bool(self._action_url) and not self._applying)
        self._install.setText(
            "手动安装  ↗"
            if self._action_url == DOWNLOAD
            else "打开登录页  ↗"
            if "/a/" in self._action_url
            else "授权 Tailscale  ↗"
        )
        self._mode = svc.auth.pairing_mode()
        fixed = self._mode != "once"
        self._mode_label.setText(
            {
                "fixed": "远程用固定安全码，同一 Wi-Fi 用一次性码",
                "locked": "验证信息异常，请重设安全码",
            }.get(self._mode, "扫码自动配对，单次有效，5 分钟后失效")
        )
        self._security_btn.setText("重设安全码" if fixed else "设置固定安全码")
        self._reset_btn.setVisible(fixed)
        self._status.setText(self._error)
        self._status.setVisible(bool(self._error))
        devices = svc.auth.devices()
        self._show_devices(devices)
        if running and svc.host == "0.0.0.0" and self._mode != "locked" and not self._applying:
            # 构造时也会刷新，此时不应启动查询。仅可见页面接收网卡变化。
            if self.isVisible():
                self._discover(svc.port)
        else:
            self._clear_lookup()
        render_connection(self, svc, running, opened, url, progress, devices)

    def _clear_lookup(self):
        if self._scan_id in self._scans:
            self._scan_id += 1
        self._local_url, self._local_urls = "", []
        self._lookup_failed = False
        self._next_lookup = 0

    def _discover(self, port):
        now = time.monotonic()
        if now < self._next_lookup:
            return
        if self._scan_id in self._scans or len(self._scans) >= 2:
            self._lookup_failed = True
        # 超时后允许再查一次，限制阻塞的系统调用数。旧查询不得覆盖新地址。
        if len(self._scans) >= 2:
            return
        self._scan_id += 1
        self._scans.add(self._scan_id)
        self._next_lookup = now + _LOOKUP_RETRY
        threading.Thread(target=self._lookup, args=(self._scan_id, port), name="mobile-remote-lan", daemon=True).start()

    def _lookup(self, scan_id, port):
        try:
            urls = [url for url in self._service.urls() if not url.startswith("http://127.")]
        except Exception:
            logger.warning("远程对话获取局域网地址失败，将自动重试", exc_info=True)
            urls = []
        try:
            self._found.emit(scan_id, port, urls)
        except RuntimeError:
            pass  # 设置页已销毁。

    def _on_found(self, scan_id, port, urls):
        self._scans.discard(scan_id)
        if scan_id != self._scan_id:
            return
        if port != self._service.port:
            self._clear_lookup()
        else:
            self._lookup_failed = not urls
            self._next_lookup = time.monotonic() + (15 if urls else _LOOKUP_RETRY)
            self._local_urls = urls
            if self._local_url not in urls:
                self._local_url = next(iter(urls), "")
        self._refresh()

    def _on_lan(self):
        if not self._lookup_failed or self._service.tunnel.snapshot()[0]:
            self._connect("lan")
            return
        self._next_lookup = 0
        self._lookup_failed = False
        self._refresh()

    def _options(self):
        from .route_menu import show_routes

        show_routes(self)

    def _select_local(self, url):
        self._local_url = url
        self._refresh()

    def _toggle_auto_start(self, enabled):
        if not self._service.write_fields({"auto_start": enabled}):
            previous = self._auto_start.blockSignals(True)
            self._auto_start.setChecked(not enabled)
            self._auto_start.blockSignals(previous)
            self._error = "未能保存自动开启设置。"
        else:
            self._error = ""
        self._refresh()

    def _connect(self, route):
        if route != "local" and self._mode == "locked":
            return
        if route == "preferred":
            previous = self._service.config().get("connection_mode")
            if previous in ("auto", "serve", "funnel"):
                route = previous
            elif previous == "lan" and not self._service.running():
                route = "lan"
            else:
                route = "custom" if self._fixed_url else self._last_route or "auto"
        self._has_tailscale = self._service.tunnel.installed() is not False
        self._allow_browser = route in ("auto", "serve", "funnel")
        self._last_route = route if self._allow_browser else ""
        self._launched.clear()
        self._apply({"enabled": True, "lan_access": route == "lan", "connection_mode": route}, route)

    def _end_access(self):
        if self._service.tunnel.snapshot()[0]:
            self._close_tunnel()
        else:
            self._connect("local")

    def _install_help(self):
        if self._action_url and self._service.tunnel.action_url == self._action_url:
            if self._action_url == DOWNLOAD:
                return self._tailscale()
            if not QDesktopServices.openUrl(QUrl(self._action_url)):
                self._error = "无法打开默认浏览器，请检查浏览器设置后重试。"
                self._status.setText(self._error)
                self._status.show()

    def _tailscale(self):
        from drifox_zero.sdk import caps_for

        route = caps_for("ui.url.open", surface="ui")
        if route:
            route(DOWNLOAD)

    def _close_tunnel(self):
        self._allow_browser = False
        self._last_route = ""
        self._apply({"connection_mode": "local"}, "close")

    def _stop_service(self):
        self._apply({"enabled": False, "auto_start": False}, "stop")

    def _apply(self, changes, action):
        if self._applying:
            return
        if changes and not self._service.write_fields(changes):
            self._error = "保存失败，已保留本次编辑。请检查插件配置权限后重试。"
            if action == "save":
                self._draft.setText(self._error)
            self._refresh()
            return
        if "connection_mode" in changes:
            self._connection_mode = changes["connection_mode"]
        if "auto_start" in changes:
            previous = self._auto_start.blockSignals(True)
            self._auto_start.setChecked(changes["auto_start"])
            self._auto_start.blockSignals(previous)
        if action == "save":
            self._baseline = changes["port"], changes["poll_ms"], changes["public_url"]
            self._discard_changes()
        self._error = ""
        self._stop_box.hide()
        self._set_applying(True)
        threading.Thread(target=self._worker, args=(action,), name="mobile-remote-apply", daemon=True).start()

    def _worker(self, action):
        svc = self._service
        try:
            if action == "close":
                svc.tunnel.stop()
                ok, message = True, ""
            else:
                ok, message = self._apply_config()
                if ok and svc.running():
                    if action in ("custom", "lan", "local"):
                        svc.tunnel.stop()
                    if action in ("auto", "serve", "funnel", "custom", "lan") and not svc.auth.current_invite()[0]:
                        svc.auth.pair_code(renew=True, lan=action == "lan")
                    if action in ("auto", "serve", "funnel"):
                        svc.open_tunnel(action)
        except Exception as exc:
            ok, message = False, str(exc)
        try:
            self._applied.emit(ok, message)
        except RuntimeError:
            pass  # 设置页已关闭。

    def _set_applying(self, busy):
        self._applying = busy
        for widget in (self._switch, self._auto_start, self._security_btn, self._reset_btn, self._advanced, self._devices_box):
            widget.setEnabled(not busy)
        self._show_draft()
        self._refresh()

    def _on_applied(self, ok, message):
        if ok and self._service.running() and self._service.config().get("auto_port") is True:
            if self._port.value() == self._baseline[0]:
                self._port.setValue(self._service.port)
            self._baseline = (self._service.port, *self._baseline[1:])
        self._error = "" if ok else message or "应用失败，请重试。"
        self._next_lookup = 0
        self._set_applying(False)
        if ok and self._edited_values() == self._baseline:
            self._draft.setText("设置已应用")

    def _security(self, reset=False):
        from .security import SecurityDialog

        dialog = SecurityDialog(self._service, self, reset=reset)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.accepted.connect(self._refresh)
        dialog.open()

    def _on_new_code(self):
        if self._address and self._service.running():
            self._service.auth.pair_code(renew=True, lan=self._address == self._local_url)
            self._refresh()

    def _copy(self, text):
        QApplication.clipboard().setText(text)
        if text == self._address:
            self._copy_btn.setText("已复制")
        else:
            self._switch.setText("已复制地址")
        QTimer.singleShot(1600, self._reset_copy)

    def _reset_copy(self):
        self._copy_btn.setText("复制地址")
        self._switch.setText("切换线路")

    def _on_copy(self):
        if self._address:
            self._copy(self._address)

    def _toggle_advanced(self):
        opened = self._advanced.isHidden()
        self._advanced.setVisible(opened)
        self._advanced_btn.setText("收起  ▴" if opened else "展开  ▾")
        if opened:
            QTimer.singleShot(0, self._reveal_form)

    def _reveal_form(self):
        self.ensureWidgetVisible(self._save_btn, 5, 16)

    def _edited_values(self):
        return self._port.value(), self._poll.value(), self._public_url.text().strip()

    def _show_draft(self):
        dirty = self._edited_values() != self._baseline
        self._discard.setEnabled(dirty and not self._applying)
        self._advanced_hint.setText("有未应用的修改" if dirty else "端口、固定公网地址和刷新间隔")
        self._draft.setText("尚未应用，扫码仍使用当前地址。" if dirty else "")

    def _discard_changes(self):
        port, poll, public = self._baseline
        self._port.setValue(port)
        self._poll.setValue(poll)
        self._public_url.setText(public)
        self._public_url.setCursorPosition(0)
        try:
            self._fixed_url = https_origin(public)
            self._error = ""
        except ValueError as exc:
            self._fixed_url = ""
            self._error = str(exc)
        self._show_draft()
        self._refresh()

    def _on_save(self):
        try:
            public = https_origin(self._public_url.text())
        except ValueError as exc:
            self._error = str(exc)
            self._draft.setText(self._error)
            self._public_url.setFocus()
            self._public_url.selectAll()
            self._refresh()
            return
        self._apply({"port": self._port.value(), "poll_ms": self._poll.value(), "public_url": public}, "save")
