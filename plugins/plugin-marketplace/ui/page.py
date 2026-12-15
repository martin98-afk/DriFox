# -*- coding: utf-8 -*-
"""插件市场 Web 页面：WebUIPage 壳 + 控制器快照推送 + RPC 转发。"""

from __future__ import annotations

from loguru import logger
from PyQt5.QtCore import pyqtSignal

from .controller import MarketplaceController
from .webui import WebUIPage


class MarketplacePage(WebUIPage):
    """插件市场浮动卡（Web 实现）。"""

    closed = pyqtSignal()

    def __init__(self, parent=None):
        self._ctl = MarketplaceController()
        super().__init__(parent)
        self._ctl.changed.connect(self._push_state)
        self._ctl.progress.connect(self._on_progress)
        self._ctl.toast.connect(self._on_toast)
        self._ctl.proxy_status.connect(self._on_proxy_status)
        self._ctl.detail_changed.connect(self._on_detail_changed)
        try:
            from . import _remember_page

            _remember_page(self)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Marketplace] 页面登记失败（忽略）: {e}")

    # ── 生命周期 ────────────────────────────────────────────

    def build(self) -> None:
        """页面（重新）握手完成：推一份全量快照"""
        self._push_state()

    def show_card(self) -> None:
        """卡片显示入口（CardManager 调用）"""
        self.setVisible(True)
        self._ctl.show()

    def _push_state(self) -> None:
        try:
            self.emit("state", self._ctl.snapshot())
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 推送状态失败: {e}")

    def _on_progress(self, payload) -> None:
        self.emit("progress", payload)

    def _on_toast(self, payload) -> None:
        self.emit("toast", payload)

    def _on_proxy_status(self, payload) -> None:
        self.emit("proxy_status", payload)

    def _on_detail_changed(self, payload) -> None:
        self.emit("detail", payload)

    # ── RPC：视图状态 ───────────────────────────────────────

    def rpc_set_view(self, **kwargs) -> dict:
        self._ctl.set_view(kwargs)
        return {"ok": True}

    def rpc_more(self) -> dict:
        return self._ctl.load_more()

    def rpc_refresh(self, force: bool = True) -> dict:
        self._ctl.refresh(force=bool(force))
        return {"ok": True}

    def rpc_reshuffle(self) -> dict:
        self._ctl.reshuffle_explore()
        return {"ok": True}

    # ── RPC：插件动作 ───────────────────────────────────────

    def rpc_install(self, name: str = "") -> dict:
        return self._ctl.install(name)

    def rpc_update(self, name: str = "") -> dict:
        return self._ctl.update(name)

    def rpc_uninstall(self, name: str = "") -> dict:
        return self._ctl.uninstall(name)

    def rpc_enable(self, name: str = "") -> dict:
        return self._ctl.enable(name)

    def rpc_disable(self, name: str = "") -> dict:
        return self._ctl.disable(name)

    def rpc_cancel(self, name: str = "") -> dict:
        return self._ctl.cancel(name)

    def rpc_update_all(self) -> dict:
        return self._ctl.update_all()

    def rpc_detail(self, name: str = "") -> dict:
        return self._ctl.detail(name)

    def rpc_install_deps(self, name: str = "") -> dict:
        return self._ctl.install_deps(name)

    def rpc_open_dir(self, name: str = "") -> dict:
        return self._ctl.open_plugin_dir(name)

    def rpc_open_url(self, url: str = "") -> dict:
        return self._ctl.open_url(url)

    def rpc_diagnostics(self) -> dict:
        return self._ctl.export_diagnostics()

    # ── RPC：市场源 / 记录 / 代理 ──────────────────────────

    def rpc_check_source(self, name: str = "") -> dict:
        return self._ctl.check_source(name)

    def rpc_add_source(self, text: str = "") -> dict:
        return self._ctl.add_source(text)

    def rpc_remove_source(self, name: str = "") -> dict:
        return self._ctl.remove_source(name)

    def rpc_clear_records(self) -> dict:
        return self._ctl.clear_records()

    def rpc_retry_record(self, index: int = 0) -> dict:
        return self._ctl.retry_record(index)

    def rpc_proxy_toggle(self, checked: bool = False, mode: str = "", address: str = "") -> dict:
        return self._ctl.proxy_toggle(bool(checked), str(mode or ""), str(address or ""))

    def rpc_proxy_save(self, enabled: bool = False, mode: str = "", address: str = "") -> dict:
        return self._ctl.proxy_save(bool(enabled), str(mode or ""), str(address or ""))

    def rpc_proxy_test(self, mode: str = "", address: str = "") -> dict:
        return self._ctl.proxy_test(str(mode or ""), str(address or ""))

    def rpc_proxy_mode(self, mode: str = "") -> dict:
        return self._ctl.proxy_mode(str(mode or ""))

    # ── RPC：关闭 ───────────────────────────────────────────

    def rpc_close(self) -> dict:
        self.hide()
        self.closed.emit()
        return {"ok": True}
