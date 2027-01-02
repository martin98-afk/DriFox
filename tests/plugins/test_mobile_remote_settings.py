"""远程对话独立页。所有连接均在测试服务上进行。"""

import importlib
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("PyQt5")
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLabel, QPushButton

ROOT = Path(__file__).resolve().parents[2] / "plugins"


@pytest.fixture
def ui():
    app = QApplication.instance() or QApplication([])
    yield app
    for widget in app.topLevelWidgets():
        if widget.property("connectionTest"):
            widget.close()
            widget.deleteLater()
    app.processEvents()


def show(page, width=820, height=610):
    page.setProperty("connectionTest", True)
    page.resize(width, height)
    page.show()
    QTest.qWait(20)
    return page


def wait_until(check):
    for _ in range(160):
        QTest.qWait(10)
        if check():
            return
    pytest.fail("控件未在预期时间内完成更新")


def test_mobile_invalid_address_restore_and_batch_apply(ui, monkeypatch):
    package = importlib.import_module("plugins.mobile-remote.ui")
    module = importlib.import_module("plugins.mobile-remote.ui.settings_page")
    service = MagicMock()
    service.config.return_value = dict(port=8766, poll_ms=400, enabled=False, lan_access=False, public_url="")
    service.tunnel.snapshot.return_value = (False, "", "")
    service.running.return_value = False
    service.auth.devices.return_value = []
    service.auth.pairing_mode.return_value = "once"
    service.write_fields.side_effect = [False, True]
    monkeypatch.setattr(package, "get_service", lambda: service)
    gate = threading.Event()
    monkeypatch.setattr(package, "apply_config", lambda: (gate.wait(2), ""))
    card = show(module.MobileRemoteSettingsPage())
    assert card._advanced.isHidden()
    QTest.mouseClick(card._advanced_btn, Qt.LeftButton)
    card._public_url.setText("http://example.test")
    QTest.mouseClick(card._save_btn, Qt.LeftButton)
    service.write_fields.assert_not_called()
    assert "HTTPS" in card._status.text()
    QTest.mouseClick(card._discard, Qt.LeftButton)
    assert not card._public_url.text()
    card._public_url.setText("  https://example.test ")
    QTest.mouseClick(card._save_btn, Qt.LeftButton)
    assert "保存失败" in card._status.text() and card._discard.isEnabled()
    QTest.mouseClick(card._save_btn, Qt.LeftButton)
    try:
        assert not card._save_btn.isEnabled() and not card._switch.isEnabled()
        assert service.write_fields.call_args.args[0]["public_url"] == "https://example.test/"
    finally:
        gate.set()
    wait_until(card._save_btn.isEnabled)
    service.auth.devices.return_value = [{"name": "工作手机", "device_id": "test1"}]
    card._refresh()
    QTest.mouseClick(card._manage, Qt.LeftButton)
    QTest.mouseClick(card._device_rows.itemAt(0).widget().findChild(QPushButton), Qt.LeftButton)
    assert card._confirm_revoke.isVisible()
    QTest.mouseClick(card._revoke_btn, Qt.LeftButton)
    assert not card._confirm_revoke.isVisible()
    QTest.mouseClick(card._device_rows.itemAt(0).widget().findChild(QPushButton), Qt.LeftButton)
    QTest.mouseClick(card._confirm_revoke, Qt.LeftButton)
    service.auth.revoke.assert_called_once_with("test1")
    service.auth.devices.return_value.append({"name": "平板", "device_id": "test3"})
    card._refresh()
    QTest.mouseClick(card._revoke_btn, Qt.LeftButton)
    service.auth.devices.return_value.append({"name": "备用手机", "device_id": "test2"})
    QTest.mouseClick(card._confirm_revoke, Qt.LeftButton)
    service.auth.revoke_all.assert_not_called()
    QTest.mouseClick(card._revoke_btn, Qt.LeftButton)
    QTest.mouseClick(card._confirm_revoke, Qt.LeftButton)
    service.auth.revoke_all.assert_called_once()


def test_mobile_settings_tab_one_click_and_pairing(ui, monkeypatch):
    """实际注册一级页，用受控隧道验证首次启用、扫码、过期和关闭。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    package = importlib.import_module("plugins.mobile-remote.ui")
    manifest = json.loads((ROOT / "mobile-remote/.drifox-plugin/plugin.json").read_text())
    assert "config_schema" not in manifest
    assert set(manifest["config_keys"]) == {
        "enabled", "auto_start", "connection_mode", "port", "lan_access", "public_url", "poll_ms", "file_roots"
    }
    service = MagicMock()
    service.config.return_value = dict(port=8766, poll_ms=200, enabled=False, lan_access=False, public_url="")
    service.running.return_value = False
    service.port = 8766
    service.host = "127.0.0.1"
    service.auth.pairing_mode.return_value = "once"
    service.auth.devices.return_value = []
    service.auth.current_invite.return_value = ("", 0)
    service.tunnel.snapshot.return_value = (False, "", "")
    service.write_fields.side_effect = lambda fields: service.config.return_value.update(fields) or True
    service.urls.return_value = ["http://192.168.1.12:8766/", "http://192.168.2.12:8766/"]
    booted = threading.Event()

    def apply():
        cfg = service.config()
        service.running.return_value = cfg["enabled"]
        service.host = "0.0.0.0" if cfg["lan_access"] else "127.0.0.1"
        if cfg["lan_access"]:
            service.tunnel.snapshot.return_value = (False, "", "")
        booted.set()
        return True, ""

    monkeypatch.setattr(package, "get_service", lambda: service)
    monkeypatch.setattr(package, "_stop_previous", lambda: None)
    monkeypatch.setattr(package, "apply_config", apply)
    monkeypatch.setattr(package, "_boot", booted.set)
    registry = UIPluginRegistry()
    monkeypatch.setattr(package, "RemoteService", lambda *args: service)
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    package.register_ui(UIEntry(registry, "mobile-remote"))
    package.unload_ui(registry)
    service.dispose.assert_called_once()
    assert booted.wait(2)
    (tab,) = registry.get_settings_tabs()
    assert (tab.tab_id, tab.title, tab.metadata["fill_height"]) == ("remote", "远程对话", True)
    assert registry.get_settings_cards() == []
    page = show(tab.widget_class(), width=640)
    assert all(label.text() != tab.title for label in page.findChildren(QLabel))
    assert "未开启" in page._route.text()
    assert page._tunnel_btn.isVisible() and page._lan_btn.isVisible()
    service.open_tunnel.assert_not_called()
    service.write_fields.assert_not_called()
    service.open_tunnel.side_effect = lambda mode: setattr(
        service.tunnel.snapshot, "return_value", (True, "", "正在连接")
    )
    QTest.mouseClick(page._tunnel_btn, Qt.LeftButton)
    wait_until(lambda: not page._applying)
    service.write_fields.assert_called_once_with({"enabled": True, "lan_access": False, "connection_mode": "auto"})
    assert not page._auto_start.isChecked() and page._auto_start.text() == "已关闭"
    assert page._auto_start.parentWidget().parentWidget().objectName() == "remotePanel"
    page._auto_start.click()
    service.write_fields.assert_called_with({"auto_start": True})
    assert page._auto_start.isChecked() and page._auto_start.text() == "已开启"
    service.open_tunnel.assert_called_once_with("auto")
    service.open_tunnel.assert_called_once_with("auto")
    service.tunnel.snapshot.return_value = (True, "", "正在验证公网地址")
    page._refresh()
    assert page._cancel.isVisible() and not page._copy_btn.isVisible()
    opened = []
    monkeypatch.setattr("PyQt5.QtGui.QDesktopServices.openUrl", lambda url: opened.append(url.toString()) or True)
    service.tunnel.action_url = "https://login.tailscale.com/a/test"
    page._refresh()
    assert page._install.isVisible() and "登录" in page._install.text()
    page._refresh()
    assert opened == [service.tunnel.action_url]
    service.tunnel.action_url = "https://login.tailscale.com.example.org/a/test"
    page._refresh()
    assert not page._install.isVisible()
    service.tunnel.action_url = ""
    base = "https://test.example.com/"
    service.tunnel.snapshot.return_value = (True, base, "可以连接")
    service.auth.current_invite.return_value = ("123456", 215)
    page._refresh()
    assert page._qr_key == base + "#pair=123456" and page._address == base
    assert "03:35" in page._expiry.text()
    service.auth.current_invite.return_value = ("", 0)
    page._refresh()
    assert not page._qr_key and page._new_code_btn.isVisible()
    service.auth.pairing_mode.return_value = "fixed"
    page._refresh()
    assert page._qr_key == base and not page._invite.isVisible()
    assert page._lan_btn.isVisible()
    QTest.mouseClick(page._end_btn, Qt.LeftButton)
    wait_until(lambda: not page._applying)
    service.tunnel.stop.assert_called_once()
    service.auth.revoke_all.assert_not_called()
    service.tunnel.snapshot.return_value = (False, "", "")
    page._refresh()
    assert page._lan_btn.isVisible()
    for width in (420, 820):
        page.resize(width, 630)
        QTest.qWait(20)
        assert page._security_btn.geometry().top() == page._reset_btn.geometry().top()
        assert page._security_btn.geometry().right() < page._reset_btn.geometry().left()
        assert page._reset_btn.geometry().right() < page._reset_btn.parentWidget().width()
    service.tunnel.snapshot.return_value = (True, "", "正在验证公网地址")
    page._refresh()
    assert page._lan_btn.isVisible() and page._cancel.isVisible()
    QTest.mouseClick(page._lan_btn, Qt.LeftButton)
    wait_until(lambda: page._address == service.urls.return_value[0])
    assert service.write_fields.call_args.args[0] == {"enabled": True, "lan_access": True, "connection_mode": "lan"}
    service.auth.pair_code.assert_called_with(renew=True, lan=True)
    service.auth.current_invite.return_value = ("123456", 210)
    page._refresh()
    assert page._qr_key == page._address + "#pair=123456" and page._invite.isVisible()
    assert not page._lan_btn.isVisible() and page._mode == "fixed"
    page._new_code_btn.click()
    service.auth.pair_code.assert_called_with(renew=True, lan=True)
    service.auth.revoke_all.assert_not_called()
    service.auth.set_fixed_code.assert_not_called()
    from PyQt5.QtWidgets import QMenu

    def choose(text):
        page._switch.click()
        menu = next(m for m in page.findChildren(QMenu) if m.isVisible())
        next(a for a in menu.actions() if text in a.text()).trigger()
        menu.close()

    choose(service.urls.return_value[1])
    assert page._address == service.urls.return_value[1]
    assert page._auto_btn.isVisible() and "公网" in page._auto_btn.text()
    service.open_tunnel.reset_mock()
    page._auto_btn.click()
    wait_until(lambda: not page._applying)
    service.open_tunnel.assert_called_once_with("auto")
    assert service.write_fields.call_args.args[0] == {"enabled": True, "lan_access": False, "connection_mode": "auto"}
    for route in ("serve", "funnel"):
        choose("Tailscale " + route.title())
        wait_until(lambda: not page._applying)
        service.open_tunnel.assert_called_with(route)
        service.tunnel.route = route
        service.tunnel.snapshot.return_value = (True, base, "")
        page._refresh()
        assert ("专网" if route == "serve" else "公网") in page._route.text()
        assert page._address == base
    service.tunnel.installed.return_value = False
    choose("自动选择")
    wait_until(lambda: not page._applying)
    assert service.write_fields.call_args.args[0] == {"enabled": True, "lan_access": False, "connection_mode": "auto"}
    assert not page._install.isVisible()
    service.open_tunnel.assert_called_with("auto")
    service.tunnel.snapshot.return_value = (True, "", "正在下载 Tailscale · 62%")
    page._refresh()
    assert page._progress.isVisible() and page._progress.value() == 62
    assert page._cancel.isVisible() and page._lan_btn.isVisible()
    page.hide()
    assert not page._timer.isActive()


def test_security_single_pin_field_and_explicit_reset(ui):
    import secrets

    dialog_class = importlib.import_module("plugins.mobile-remote.ui.security").SecurityDialog
    service = MagicMock()
    service.running.return_value = True
    service.host = "0.0.0.0"
    dialog = show(dialog_class(service, None), 420, 240)
    pin = f"0{secrets.randbelow(100000):05d}"
    assert not dialog.save.isEnabled()
    QTest.keyClicks(dialog.code, "a" + pin[:5])
    assert dialog.code.text() == pin[:5] and not dialog.save.isEnabled()
    QTest.keyClick(dialog.code, Qt.Key_Return)
    service.auth.set_fixed_code.assert_not_called()
    QTest.keyClicks(dialog.code, pin[-1])
    assert dialog.save.isEnabled() and dialog.code.displayText() != pin
    dialog.reveal.click()
    assert dialog.code.displayText() == pin
    QTest.keyClick(dialog.code, Qt.Key_Return)
    wait_until(lambda: not dialog.isVisible())
    service.auth.set_fixed_code.assert_called_once_with(pin)
    service.auth.pair_code.assert_called_once_with(renew=True, lan=True)
    reset = show(dialog_class(service, None, reset=True), 420, 230)
    reset.cancel.click()
    service.auth.set_fixed_code.assert_called_once_with(pin)
    reset.show()
    reset.save.click()
    wait_until(lambda: not reset.isVisible())
    service.auth.set_fixed_code.assert_called_with(None)


def test_wifi_address_precedes_virtual_interface_without_internet(monkeypatch):
    from PyQt5.QtNetwork import QHostAddress, QNetworkInterface

    service = importlib.import_module("plugins.mobile-remote.ui.core.service")

    def adapter(kind, host, flags=QNetworkInterface.IsUp | QNetworkInterface.IsRunning):
        interface = MagicMock()
        interface.flags.return_value = flags
        interface.type.return_value = kind
        entry = MagicMock()
        entry.ip.return_value = QHostAddress(host)
        interface.addressEntries.return_value = [entry]
        return interface

    adapters = [
        adapter(QNetworkInterface.Unknown, "10.0.0.1"),
        adapter(QNetworkInterface.Ethernet, "172.20.1.1"),
        adapter(QNetworkInterface.Wifi, "192.168.1.52"),
        adapter(QNetworkInterface.Wifi, "192.168.1.53", QNetworkInterface.IsUp),
        adapter(QNetworkInterface.Loopback, "127.0.0.1"),
        adapter(QNetworkInterface.Wifi, "fe80::1"),
    ]
    monkeypatch.setattr(QNetworkInterface, "allInterfaces", lambda: adapters)
    assert service.lan_ips() == ["192.168.1.52", "172.20.1.1", "10.0.0.1"]


@pytest.fixture
def running_wifi(ui, monkeypatch):
    package = importlib.import_module("plugins.mobile-remote.ui")
    page_class = importlib.import_module("plugins.mobile-remote.ui.settings_page").MobileRemoteSettingsPage
    service = MagicMock()
    service.config.return_value = dict(port=8766, poll_ms=200, enabled=True, lan_access=True, public_url="")
    service.running.return_value = True
    service.host, service.port = "0.0.0.0", 8766
    service.tunnel.snapshot.return_value = (False, "", "")
    service.auth.pairing_mode.return_value = "fixed"
    service.auth.devices.return_value = []
    service.auth.current_invite.return_value = ("123456", 210)
    service.urls.return_value = ["http://192.168.1.12:8766/"]
    monkeypatch.setattr(package, "get_service", lambda: service)
    return page_class, service


def test_wifi_running_before_settings_opened(running_wifi):
    page_class, service = running_wifi
    page = page_class()
    # 构造期间线程可能比信号连接先完成，只有显示页面后才允许发出查询。
    service.urls.assert_not_called()
    show(page)
    wait_until(lambda: page._address == service.urls.return_value[0])
    assert page._qr_key == page._address + "#pair=123456"
    page.hide()
    service.urls.return_value = ["http://192.168.2.34:8766/"]
    service.auth.current_invite.return_value = ("", 0)
    page.show()
    wait_until(lambda: page._address == service.urls.return_value[0])
    assert not page._qr_key and page._new_code_btn.isVisible()
    service.auth.pair_code.assert_not_called()


def test_wifi_discovery_recovers_without_restarting_service(running_wifi):
    page_class, service = running_wifi
    service.urls.side_effect = [RuntimeError("网卡查询失败"), ["http://127.0.0.1:8766/"], service.urls.return_value]
    page = show(page_class())
    wait_until(lambda: page._lan_btn.isVisible())
    assert "正在查找" not in page._headline.text()
    assert not page._address and not page._qr_key
    page._lan_btn.click()
    wait_until(lambda: service.urls.call_count == 2 and page._lan_btn.isVisible())
    assert not page._address and not page._qr_key
    page._next_lookup = 0
    page._refresh()
    wait_until(lambda: page._address == service.urls.return_value[0])
    service.write_fields.assert_not_called()
    service.auth.pair_code.assert_not_called()


def test_wifi_slow_response_cannot_overwrite_newer_address(running_wifi):
    page_class, service = running_wifi
    gate = threading.Event()

    def lookup():
        if service.urls.call_count == 1:
            gate.wait(4)
            return ["http://192.168.1.99:8766/"]
        return service.urls.return_value

    service.urls.side_effect = lookup
    page = show(page_class())
    try:
        wait_until(lambda: service.urls.call_count == 1)
        page._next_lookup = 0
        page._refresh()
        wait_until(lambda: page._address == service.urls.return_value[0])
    finally:
        gate.set()
    wait_until(lambda: not page._scans)
    assert page._address == service.urls.return_value[0]


@pytest.mark.parametrize("dark", [False, True])
def test_route_picker_uses_effective_selection_and_preserves_input(ui, monkeypatch, dark):
    from PyQt5.QtCore import QPoint
    from PyQt5.QtWidgets import QMenu

    package = importlib.import_module("plugins.mobile-remote.ui")
    module = importlib.import_module("plugins.mobile-remote.ui.settings_page")
    service = MagicMock(port=8766, host="127.0.0.1")
    service.config.return_value = dict(port=8766, poll_ms=400, enabled=True, lan_access=False, public_url="")
    service.running.return_value = True
    service.tunnel.snapshot.return_value = (True, "https://example.test/", "")
    service.tunnel.automatic = True
    service.tunnel.route = "serve"
    service.auth.pairing_mode.return_value = "once"
    service.auth.current_invite.return_value = ("", 0)
    service.auth.devices.return_value = []
    monkeypatch.setattr(package, "get_service", lambda: service)
    monkeypatch.setattr(module, "isDarkTheme", lambda: dark)
    page = show(module.MobileRemoteSettingsPage(), width=560, height=510)
    chosen = []
    monkeypatch.setattr(page, "_connect", chosen.append)

    def popup():
        page._switch.click()
        return next(menu for menu in page.findChildren(QMenu) if menu.isVisible())

    menu = popup()
    assert menu.windowType() == Qt.Popup
    assert menu.windowFlags() & Qt.FramelessWindowHint
    assert menu.windowFlags() & Qt.NoDropShadowWindowHint
    assert menu.testAttribute(Qt.WA_TranslucentBackground)
    shape = menu.mask()
    rect = menu.rect()
    assert shape.contains(rect.center()) and shape.contains(QPoint(rect.center().x(), rect.bottom()))
    assert not any(shape.contains(p) for p in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()))
    auto, lan, serve, funnel = menu.actions()[:4]
    assert auto.defaultWidget().current and not serve.defaultWidget().current
    assert "公网" in auto.defaultWidget().accessibleName()
    anchor = page._switch.mapToGlobal(QPoint(page._switch.width(), 0))
    assert menu.x() + menu.width() == anchor.x()
    QTest.keyClick(menu, Qt.Key_Down)
    QTest.keyClick(menu, Qt.Key_Return)
    assert chosen == ["auto"]
    service.tunnel.automatic = False
    menu = popup()
    assert menu.actions()[2].defaultWidget().current
    QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(menu.actions()[1]).center())
    assert chosen == ["auto", "lan"]
    menu = popup()
    QTest.keyClick(menu, Qt.Key_Escape)
    assert not menu.isVisible() and chosen == ["auto", "lan"]
    service.write_fields.assert_not_called()


def test_desktop_folder_sharing_controls(ui, tmp_path, monkeypatch):
    package = importlib.import_module("plugins.mobile-remote.ui")
    module = importlib.import_module("plugins.mobile-remote.ui.settings_page")
    shares = importlib.import_module("plugins.mobile-remote.ui.shares")
    svc = MagicMock()
    config = dict(port=8766, poll_ms=400, public_url="")
    svc.config.return_value = config
    svc.write_fields.side_effect = lambda fields: config.update(fields) or True
    svc.running.return_value = False
    svc.tunnel.snapshot.return_value = (False, "", "")
    svc.auth.pairing_mode.return_value = "once"
    svc.auth.devices.return_value = []
    svc.auth.data_dir.return_value = tmp_path / "data"
    project = tmp_path.resolve() / "project"
    project.mkdir()
    monkeypatch.setattr(package, "get_service", lambda: svc)
    monkeypatch.setattr(shares, "project_folder", lambda: str(project))
    page = show(module.MobileRemoteSettingsPage(), width=480)

    def click(text):
        btn = next(b for b in page.findChildren(QPushButton) if b.text() == text and b.isVisible())
        QTest.mouseClick(btn, Qt.LeftButton)
        ui.processEvents()

    click("选择文件夹")
    click("将当前项目加入额外共享")
    assert config["file_roots"] == [{"path": str(project), "write": False}]
    click("允许编辑")
    assert config["file_roots"][0]["write"]
    click("改为只读")
    assert not config["file_roots"][0]["write"]
    click("移除")
    assert config["file_roots"] == []
