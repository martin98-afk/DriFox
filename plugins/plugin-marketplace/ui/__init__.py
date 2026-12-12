# -*- coding: utf-8 -*-
"""plugin-marketplace UI 组件入口"""

import threading

from loguru import logger
from PyQt5.QtCore import QObject, QTimer, pyqtSignal


def register_ui(registry):
    """注册 plugin-marketplace 的 UI 组件"""
    from . import cards

    cards.ui_registry = registry

    # 注册浮动卡片（自动注册对应命令 /plugin-marketplace）
    # container="full"：完整覆盖对话区（与系统配置卡片一致，走覆盖层）
    registry.register_floating_card(
        plugin_name="plugin-marketplace",
        card_id="plugin-marketplace",
        widget_class=cards.MarketplaceCard,
        container="full",
        title="插件市场",
        default_visible=False,
    )
    _ensure_auto_update_timer()
    _warm_icon_network()
    logger.info("[plugin-marketplace] UI components registered")


def _warm_icon_network() -> None:
    """启动空闲期调度图标/卡片预热（见 `_warm_plugin_ui_do`）。"""
    QTimer.singleShot(1500, _warm_plugin_ui_do)


def _warm_plugin_ui_do() -> None:
    """启动空闲期预建图标渲染与卡片一次性成本。

    这些首次性成本实测各占几十 ms，正好叠在「打开插件市场」的最长阻塞上：
    - QNetworkAccessManager 首次创建 ~55ms（`_get_icon_nam`）
    - QtSvg/Qt 图像后端首次渲染 ~55ms
    - 首张 _ExploreCard/_PluginRow 的 QSS 解析 + 文档布局
    失败静默：预热只是性能优化，绝不能影响功能。
    """
    try:
        from pathlib import Path

        from ._squircle_avatar import _get_icon_nam, _scaled_icon_pixmap

        _get_icon_nam()
        icon = Path(__file__).resolve().parent.parent / "icon.svg"
        if icon.is_file():
            _scaled_icon_pixmap(icon, 32, 1.0)
        from .cards import _ExploreCard, _ExploreGridSection, _PluginRow, _filter_chip_qss

        meta = {
            "name": "warmup",
            "display_name": "预热",
            "description": "预热卡片",
            "version": "0.0.0",
            "downloads": 0,
            "categories": [],
        }
        warm_card = _ExploreCard(meta, False, font_size=13)
        warm_row = _PluginRow(meta, False, font_size=13)
        # 行还有已安装/有更新/搜索高亮三种渲染分支，一次性都走一遍
        warm_rows = [
            warm_row,
            _PluginRow(meta, True, status="enabled", font_size=13),
            _PluginRow(
                meta, True, has_update=True, local_version="9.9.9", status="enabled", font_size=13
            ),
            _PluginRow(meta, False, font_size=13, search_query="预"),
        ]
        # 分组标题栏（StrongBodyLabel/BodyLabel 首次构造 + overload 类型注册，实测 ~51ms）
        warm_section = _ExploreGridSection("预热", "0 个")
        # 来源筛选栏首个 chip（qfluentwidgets 按钮 + 筛选 QSS 首次解析，实测 ~50ms）
        from qfluentwidgets import TransparentPushButton

        warm_chip = TransparentPushButton("预热", None)
        warm_chip.setCheckable(True)
        warm_chip.setStyleSheet(_filter_chip_qss("#888888"))
        # qfluentwidgets 的 StyleSheetManager 在 polish 时才读 QSS 资源
        # （首次 getStyleSheetFromFile 实测 53ms），预热控件不 polish 等于没热；
        # ensurePolished 不递归，子控件（按钮/进度条/标签）要逐个触发。
        from PyQt5.QtWidgets import QWidget as _QW

        for _w in (warm_card, warm_section, warm_chip, *warm_rows):
            try:
                _w.ensurePolished()
                for _c in _w.findChildren(_QW):
                    _c.ensurePolished()
            except Exception:  # noqa: BLE001
                pass
        # 首次绘制（字体栅格化/QSS 绘制路径）也要预热：ensurePolished 只做样式，
        # 不跑 paintEvent。离屏 render 一次即可，不显示不闪烁。
        try:
            from PyQt5.QtGui import QPixmap as _QPix

            for _w in (warm_card, warm_section, *warm_rows):
                _w.resize(420, 180)
                _w.render(_QPix(_w.size()))
        except Exception:  # noqa: BLE001
            pass
        warm_card.deleteLater()
        for _r in warm_rows:
            _r.deleteLater()
        warm_section.deleteLater()
        warm_chip.deleteLater()
    except Exception:  # noqa: BLE001 — 预热失败不影响打开市场
        logger.debug("[plugin-marketplace] UI 预热失败", exc_info=True)


# ── 后台更新检查（应用启动后低频执行；侧栏计数依赖本检查） ──
# 语义拆分：检查始终执行（侧栏「插件市场」胶囊计数不依赖打开过市场）；
# 是否自动安装由插件设置卡 auto_update_enabled 开关决定。

_timer = None
_bridge = None
_auto_busy = False


class _AutoUpdateBridge(QObject):
    """worker 线程 → 主线程完成通知（跨线程只能走 signal）"""

    finished = pyqtSignal(int, int, str, int, int)  # (updated, failed, summary, pending, checked)


def _ensure_auto_update_timer():
    """模块级单例定时器：启动后 90s 首检，此后每 30 分钟一次（热重载幂等）"""
    global _timer, _bridge
    if _timer is not None:
        return
    _bridge = _AutoUpdateBridge()
    _bridge.finished.connect(_on_auto_update_done)
    _timer = QTimer()
    _timer.setInterval(30 * 60 * 1000)
    _timer.timeout.connect(_tick_auto_update)
    _timer.start()
    QTimer.singleShot(90 * 1000, _tick_auto_update)
    logger.debug("[plugin-marketplace] update-check timer armed (first check in 90s)")


def _tick_auto_update():
    """定时 tick：后台检查待更新数（供侧栏计数），开关开启时顺带自动安装"""
    global _auto_busy
    if _auto_busy:
        return
    from .marketplace_manager import get_auto_update_enabled

    execute = get_auto_update_enabled()
    _auto_busy = True
    logger.debug(f"[plugin-marketplace] update check start (execute={execute})")

    def _work():
        updated, failed, pending, checked, summary = 0, 0, 0, 0, "无待更新插件"
        try:
            from .marketplace_manager import run_auto_update_check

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
            _bridge.finished.emit(updated, failed, summary, pending, checked)

    threading.Thread(target=_work, daemon=True, name="marketplace-update-check").start()


def _on_auto_update_done(updated: int, failed: int, summary: str, pending: int, checked: int):
    """主线程槽：释放忙标志 + 同步侧栏计数 + 卡片可见则刷新并弹 InfoBar

    checked=0 说明拉取失败（全空数据不可信）：不覆盖侧栏计数，保持上次结果。
    """
    global _auto_busy
    _auto_busy = False
    try:
        from .cards import _sync_sidebar_badge_count, notify_auto_update_done

        if checked > 0:
            _sync_sidebar_badge_count(pending)
        notify_auto_update_done(updated, failed, summary)
    except Exception as e:
        logger.debug(f"[plugin-marketplace] update check notify failed: {e}")
