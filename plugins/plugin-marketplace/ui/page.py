# -*- coding: utf-8 -*-
"""插件市场 Web 页面：WebUIPage 壳 + 控制器快照推送 + RPC 转发。"""

from __future__ import annotations

import sys

from loguru import logger
from PyQt5.QtCore import QTimer, pyqtSignal

from .webui import WebUIPage


class MarketplacePage(WebUIPage):
    """插件市场浮动卡（Web 实现）。"""

    closed = pyqtSignal()

    def __init__(self, parent=None):
        # 侧栏注册只需要页面类。真正打开时再装入下载、安装、诊断和审查逻辑。
        from . import controller, ui_registry

        controller.ui_registry = ui_registry
        self._ctl = controller.MarketplaceController()
        super().__init__(parent)
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.timeout.connect(self._push_state)
        self._ctl.changed.connect(self._queue_state)
        self._ctl.progress.connect(self._on_progress)
        self._ctl.toast.connect(self._on_toast)
        self._ctl.proxy_status.connect(self._on_proxy_status)
        self._ctl.detail_changed.connect(self._on_detail_changed)
        self._ctl.install_review.connect(self._on_install_review)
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

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._queue_state()

    def hideEvent(self, event):  # noqa: N802
        self._state_timer.stop()
        self._ctl._kickoff_icons([])
        super().hideEvent(event)

    def _queue_state(self) -> None:
        # 一轮事件里的多个变更只计算一次快照。隐藏时由下次显示补发。
        if self._ready and self.isVisible() and not self._state_timer.isActive():
            self._state_timer.start(0)

    def _push_state(self) -> None:
        if not self._ready or not self.isVisible():
            return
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

    def _on_install_review(self, payload) -> None:
        self.emit("install_review", payload)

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

    def rpc_review_local(self, name: str = "") -> dict:
        return self._ctl.review_local(name)

    def rpc_confirm_install(self, name: str = "", ticket: str | None = None) -> dict:
        if ticket is None:  # 旧版页面仍使用单参数接口
            return self._ctl.confirm_install(name)
        return self._ctl.confirm_install(name, ticket)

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

    def rpc_confirm_update_all(self, ticket: str = "", cancel: bool = False) -> dict:
        return self._ctl.confirm_update_all(ticket, cancel=cancel)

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

    # ── RPC：窗口拖动（网页 title 区） ─────────────────────

    def rpc_drag_window(self) -> dict:
        """Windows 由宿主的网页标题栏统一处理，其余平台保留光标轮询。"""
        if sys.platform == "win32":
            return {"ok": True}
        try:
            win = self.window()
            if win is None or win.isMaximized() or win.isFullScreen():
                return {"ok": True}
            self._start_pointer_window_drag(win)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Marketplace] 窗口拖动失败: {e}")
        return {"ok": True}

    def rpc_drag_window_end(self) -> dict:
        self._stop_pointer_window_drag()
        return {"ok": True}

    def _start_pointer_window_drag(self, win) -> None:
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QCursor
        from PyQt5.QtWidgets import QApplication

        if getattr(self, "_win_drag_timer", None) is not None:
            return
        if not (QApplication.mouseButtons() & Qt.LeftButton):
            return
        start_cursor = QCursor.pos()
        start_pos = win.pos()
        start_hook = getattr(win, "_on_window_drag_start", None)
        end_hook = getattr(win, "_on_window_drag_end", None)
        self._win_drag_end_hook = end_hook
        if callable(start_hook):
            start_hook()

        timer = QTimer(self)
        timer.setInterval(16)

        def _tick() -> None:
            if not (QApplication.mouseButtons() & Qt.LeftButton):
                self._stop_pointer_window_drag()
                return
            win.move(start_pos + (QCursor.pos() - start_cursor))

        timer.timeout.connect(_tick)
        self._win_drag_timer = timer
        timer.start()

    def _stop_pointer_window_drag(self) -> None:
        timer = getattr(self, "_win_drag_timer", None)
        if timer is None:
            return
        self._win_drag_timer = None
        try:
            timer.stop()
            timer.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        end_hook = getattr(self, "_win_drag_end_hook", None)
        self._win_drag_end_hook = None
        if callable(end_hook):
            try:
                end_hook()
            except Exception as e:  # noqa: BLE001
                logger.debug(f"[Marketplace] 窗口拖动收尾失败: {e}")

    # ── RPC：关闭 ───────────────────────────────────────────

    def rpc_close(self) -> dict:
        self.hide()
        self.closed.emit()
        return {"ok": True}
