# -*- coding: utf-8 -*-
"""plugin-marketplace UI 组件入口（Web 页面版）"""

import threading
import weakref

from loguru import logger
from PyQt5.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot

# 注册表 / 页面实例引用（由 register_ui / MarketplacePage 注入）
ui_registry = None
_page_ref = None


def _remember_page(page) -> None:
    global _page_ref
    try:
        _page_ref = weakref.ref(page)
    except TypeError:
        _page_ref = None


def sync_sidebar_badge_count(n: int) -> None:
    """把待更新数写进注册表 metadata.sidebar_badge（侧栏行与标题栏 tab 胶囊）

    宿主读该键渲染行尾数字胶囊，title 固定「插件市场」——计数不再拼进文案。
    值未变化时不重注册（避免无谓的侧栏刷新）。
    """
    try:
        reg = ui_registry
        if reg is None:
            return
        info = reg.get_floating_cards().get("plugin-marketplace")
        if info is None:
            return
        badge = str(n) if n > 0 else ""
        metadata = dict(info.metadata or {})
        if str(metadata.get("sidebar_badge") or "") == badge:
            return
        metadata["sidebar_badge"] = badge

        reg.register_floating_card(
            plugin_name="plugin-marketplace",
            card_id="plugin-marketplace",
            widget_class=info.widget_class,
            container="full",
            title="插件市场",
            default_visible=False,
            metadata=metadata,
        )
        reg.refresh_sidebar_launcher()
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[Marketplace] 侧栏计数刷新失败: {e}")


def notify_auto_update_done(updated: int, failed: int, summary: str) -> None:
    """后台更新检查完成的主线程通知：页面可见则刷新；有实质结果才提示

    无待更新/未执行更新不打扰——侧栏计数已表达状态；只有「自动更新了 N 个」
    或「有失败」才值得提示。
    """
    logger.info(f"[Marketplace] 更新检查完成: {summary}")
    if updated <= 0 and failed <= 0:
        return
    page = _page_ref() if _page_ref is not None else None
    if page is None:
        return
    try:
        if page.isVisible() and getattr(page, "_ctl", None) is not None:
            page._ctl.refresh(force=False)
            page._ctl.toast.emit({"text": f"插件自动更新：{summary}", "tone": "ok"})
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[Marketplace] 自动更新通知 UI 失败: {e}")


def _create_page(parent=None):
    from .page import MarketplacePage

    return MarketplacePage(parent=parent)


def register_ui(registry):
    """注册 plugin-marketplace 的 UI 组件"""
    global ui_registry
    ui_registry = registry

    # 注册浮动卡片（自动注册对应命令 /plugin-marketplace）
    # container="full"：完整覆盖对话区（与系统配置卡片一致，走覆盖层）
    registry.register_floating_card(
        plugin_name="plugin-marketplace",
        card_id="plugin-marketplace",
        widget_class=_create_page,
        container="full",
        title="插件市场",
        default_visible=False,
    )
    _ensure_auto_update_timer()
    logger.info("[plugin-marketplace] UI components registered")


# ── 后台更新检查（应用启动后低频执行；侧栏计数依赖本检查） ──
# 语义拆分：检查始终执行（侧栏「插件市场」胶囊计数不依赖打开过市场）；
# 是否自动安装由插件设置卡 auto_update_enabled 开关决定。

_bridge = None


class _AutoUpdateBridge(QObject):
    """worker 线程 → 主线程完成通知（跨线程只能走 signal）"""

    finished = pyqtSignal(int, int, str, int, int)  # (updated, failed, summary, pending, checked)

    def __init__(self):
        super().__init__()
        self.busy = False
        self.finished.connect(self._receive)
        self.first = QTimer(self)
        self.first.setSingleShot(True)
        self.first.timeout.connect(self.tick)
        self.first.start(90 * 1000)
        self.periodic = QTimer(self)
        self.periodic.timeout.connect(self.tick)
        self.periodic.start(30 * 60 * 1000)

    @pyqtSlot()
    def tick(self):
        if self is _bridge:
            _tick_auto_update()

    @pyqtSlot(int, int, str, int, int)
    def _receive(self, updated, failed, summary, pending, checked):
        if self is _bridge:
            self.busy = False
            _on_auto_update_done(updated, failed, summary, pending, checked)


def _ensure_auto_update_timer():
    """两个检查时点都从注册开始算，重载时一起撤销。"""
    global _bridge
    if _bridge is None:
        _bridge = _AutoUpdateBridge()
        logger.debug("[plugin-marketplace] update-check timer armed (first check in 90s)")


def unload_ui(registry=None):
    """卸载时不再发起检查，进行中的下载仍自行收尾，迟到的结果不能更新新页面。"""
    global _bridge, ui_registry, _page_ref
    old, _bridge = _bridge, None
    if old is not None:
        old.first.stop()
        old.periodic.stop()
        old.deleteLater()
    if controller := globals().get("controller"):
        controller.ui_registry = None
    ui_registry = _page_ref = None


def _tick_auto_update():
    """定时 tick：后台检查待更新数（供侧栏计数），开关开启时顺带自动安装"""
    bridge = _bridge
    if bridge is None or bridge.busy:
        return
    bridge.busy = True

    def _work():
        updated, failed, pending, checked, summary = 0, 0, 0, 0, "无待更新插件"
        try:
            from .marketplace_manager import get_auto_update_enabled, run_auto_update_check

            execute = get_auto_update_enabled()
            if bridge is not _bridge:
                return
            logger.debug(f"[plugin-marketplace] update check start (execute={execute})")
            result = run_auto_update_check(execute=execute)
            updated = len(result.get("updated", []))
            failed = len(result.get("failed", []))
            pending = result.get("pending", 0)
            checked = result.get("checked", 0)
            if pending:
                summary = (
                    f"发现 {pending} 个待更新插件"
                    + (f"，已自动更新 {updated} 个" if execute else "，可在插件市场中更新")
                    + (f"，失败 {failed} 个" if failed else "")
                )
            else:
                summary = "无待更新插件"
        except Exception as e:
            summary = f"更新检查失败: {e}"
            logger.warning(f"[plugin-marketplace] update check failed: {e}")
        finally:
            if bridge is _bridge:
                try:
                    bridge.finished.emit(updated, failed, summary, pending, checked)
                except RuntimeError:
                    pass  # Qt 在工作线程结束前已销毁接收方。

    try:
        threading.Thread(target=_work, daemon=True, name="marketplace-update-check").start()
    except RuntimeError as exc:
        bridge.busy = False
        logger.warning(f"[plugin-marketplace] 无法启动更新检查: {exc}")


def _on_auto_update_done(updated: int, failed: int, summary: str, pending: int, checked: int):
    """主线程槽：释放忙标志 + 同步侧栏计数 + 页面可见则刷新并提示

    checked=0 说明拉取失败（全空数据不可信）：不覆盖侧栏计数，保持上次结果。
    """
    try:
        if checked > 0:
            sync_sidebar_badge_count(pending)
        notify_auto_update_done(updated, failed, summary)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[plugin-marketplace] update check notify failed: {e}")
