"""注册远程对话独立设置页，服务随插件加载和卸载。"""

from __future__ import annotations

import builtins
import logging
import threading

from .core.service import RemoteService, TUNNEL_MODES

logger = logging.getLogger(__name__)
PLUGIN_NAME = "mobile-remote"
_service: RemoteService | None = None


def get_service() -> RemoteService:
    if _service is None:
        raise RuntimeError("远程对话尚未加载")
    return _service


def _stop_previous():
    # 0.6.x 用户版没有卸载回调。热切换到系统版时先归还它占用的端口。
    legacy = vars(builtins).pop("_drifox_mobile_remote_service", None)
    if legacy is not None:
        legacy.stop()


def unload_ui(registry=None):
    global _service
    if _service is not None:
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.disconnect(unload_ui)
        current, _service = _service, None
        current.dispose()


_apply_lock = threading.Lock()


def apply_config():
    with _apply_lock:
        return _apply_config()


def _apply_config(*, startup=False) -> tuple[bool, str]:
    """按当前配置启停服务；仅监听地址或端口变化时重启。"""
    svc = get_service()
    cfg = svc.config()
    if startup:
        if not cfg.get("auto_start") or not cfg["enabled"] or svc.auth.pairing_mode() == "locked":
            return True, "未自动开启"
    if not cfg["enabled"]:
        if svc.running():
            svc.stop()
            svc.auth.revoke_all()
            return True, "服务已停止"
        return True, "未启用"

    mode = cfg.get("connection_mode", "local")
    lan = mode == "lan" if startup else cfg["lan_access"]
    if svc.running():
        same = (svc.port == cfg["port"] or cfg.get("auto_port")) and (svc.host == "0.0.0.0") == lan
        if same:
            svc.poll_ms = max(100, min(3000, cfg["poll_ms"]))
            return True, "服务运行中"
        svc.stop()

    ok, message = svc.start(cfg["port"], lan, cfg["poll_ms"], auto_port=cfg.get("auto_port", False))
    if ok and startup and mode in TUNNEL_MODES and svc.tunnel.installed():
        svc.open_tunnel(mode)
    logger.info(f"[{PLUGIN_NAME}] 启动服务: {message}")
    return ok, message


def register_ui(registry):
    global _service
    from PyQt5.QtWidgets import QApplication
    from drifox_zero.sdk import AppIcon
    from .dispatch import HostDispatcher
    from .settings_page import MobileRemoteSettingsPage

    _stop_previous()
    unload_ui()
    registry["ui.slots"](
        "register",
        slot="settings-tab",
        entry_id="remote",
        title="远程对话",
        widget_class=MobileRemoteSettingsPage,
        icon=AppIcon.CONNECT,
        priority=35,
        metadata={"fill_height": True, "description": "手机与电脑连接、验证方式与配对设备"},
    )
    dispatcher = HostDispatcher()
    app = QApplication.instance()
    dispatcher.moveToThread(app.thread())
    _service = RemoteService(dispatcher.call)
    app.aboutToQuit.connect(unload_ui)
    threading.Thread(target=_boot, name="mobile-remote-boot", daemon=True).start()


def _boot():
    try:
        with _apply_lock:
            _apply_config(startup=True)
    except Exception as exc:
        if _service is not None:
            logger.warning(f"[{PLUGIN_NAME}] 初始化远程连接失败: {exc}")
