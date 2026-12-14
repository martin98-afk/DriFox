# -*- coding: utf-8 -*-
"""DriFox 工作台的多标签 Servo 浏览器。"""

import os
from typing import List, Optional, Tuple
from urllib.parse import urlparse

from PyQt5.QtCore import QEvent, QPoint, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QIcon
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon

from .browser_view import BrowserView
from .redirect_config import config_summary
from .bookmarks import BookmarkBar
from .data import (
    AsyncDataLoader,
    add_bookmark,
    record_history,
    remove_bookmark,
)
from .tab_widget import ChromeTabBar
from .theme import font_css, theme_colors
from .start_page import build_start_page_html, render_script
from .url_bar import UrlBar, is_blank_page, normalize_url

# 图标资源目录（ui/assets/）
_ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

# 内核 H.264 解码能力（内核级属性，与页面无关 → 只探测一次，缓存结果）
_H264_SUPPORTED: Optional[bool] = None
_NO_H264_HINT = "当前内核不支持 H.264 视频播放，可点右上角用外部浏览器打开"


def _icon_path(name: str, is_dark: bool) -> str:
    """返回 assets 下图标路径：深色主题用 _dark 后缀版本"""
    return os.path.join(_ICON_DIR, f"{name}_dark.svg" if is_dark else f"{name}.svg")


def _tool_btn_style(c: dict) -> str:
    """工具栏按钮 QSS：30×30 布局 + 8px 圆角 + fs 字号 + hover token。"""
    return (
        "QToolButton { border: none; border-radius: 8px;"
        f" {font_css(c['ff'], max(10, c['fs'] - 1))} color: {c['text']};"
        " background: transparent; }"
        f"QToolButton:hover {{ background: {c['hover']}; }}"
        f"QToolButton:pressed {{ background: {c['selected']}; }}"
        f"QToolButton:disabled {{ color: {c['muted']}; background: transparent; }}"
    )


# 模块级单例引用（供 function 命令 handler 访问，热重载时更新）
_CURRENT_CARD: Optional["BrowserWindowCard"] = None


def _get_current_card() -> Optional["BrowserWindowCard"]:
    """获取当前浏览器卡片实例（用于 function 命令 handler）"""
    return _CURRENT_CARD


def reveal_browser():
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    card = _get_current_card()
    if card is None or not card.isVisible():
        UIPluginRegistry.get_instance().reveal_floating_card("browser")
    return _get_current_card()


class BrowserWindowCard(QWidget):
    """浏览器浮动卡片"""

    closed = pyqtSignal()

    # ── 生命周期管理 ──

    def __init__(self, parent=None):
        super().__init__(parent)
        global _CURRENT_CARD
        _CURRENT_CARD = self

        self._context_provider = None
        self._is_dark = True
        self._c = theme_colors(None)  # 主题派生色缓存（apply_theme 前的默认观感）
        self._loader = AsyncDataLoader(self)
        self._design_mode = None
        self._views = []  # [{view, url, title, placeholder}]
        # H2 修复：地址栏补全数据走异步加载，主线程读内存缓存
        self._suggestions_cache: List[Tuple[str, str]] = []
        self._bookmarks_cache: List[dict] = []
        # 起始页站点数据（收藏/历史），数据就绪后推给当前起始页
        self._start_tiles: List[dict] = []
        self._start_recent: List[dict] = []

        self._trace_host_titlebar("browser.card.init.before_ui")
        self._setup_ui()
        self._setup_shortcuts()
        self._new_tab()
        self._trace_host_titlebar("browser.card.init.after_first_tab")
        # 主题实时刷新：主程序 theme_manager reload 时回调 refresh_theme()
        try:
            from app.plugins.sdk import theme_manager

            theme_manager.register_refresh_target(self)
        except Exception:
            pass

    def _trace_host_titlebar(self, stage: str, details: str = "") -> None:
        host = self.window()
        trace = getattr(host, "_trace_mac_titlebar_state", None)
        if callable(trace):
            trace(stage, details)

    def set_context_provider(self, provider):
        self._context_provider = provider

    def show_card(self):
        """浮动卡片显示时调用（registry 拉模型）"""
        self._trace_host_titlebar("browser.show_card.before")
        self.refresh_theme()
        self._refresh_panels()
        self.setVisible(True)
        self._trace_host_titlebar("browser.show_card.after")

    def refresh_theme(self):
        self._apply_theme()

    # ── UI 搭建 ──

    def _setup_ui(self):
        self.setMinimumSize(360, 320)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("BrowserWindowCard { background: transparent; }")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── 标签栏（最上层，与主流浏览器一致；选中标签与页面区连体）──
        tab_row = QFrame(self)
        tab_row.setObjectName("browserTabRow")
        self._tab_row = tab_row
        trly = QHBoxLayout(tab_row)
        trly.setContentsMargins(12, 8, 12, 0)
        trly.setSpacing(2)

        self._tab_bar = ChromeTabBar(tab_row)
        self._tab_bar.currentChanged.connect(self._on_tab_changed)
        self._tab_bar.tabCloseRequested.connect(self._close_tab)
        self._tab_bar.new_tab_requested.connect(self._new_tab)
        self._tab_bar.close_others_requested.connect(self._close_others)
        self._tab_bar.tabMoved.connect(self._on_tab_moved)
        trly.addWidget(self._tab_bar, 0, Qt.AlignBottom)

        self._btn_new_tab = self._make_tool_btn(FluentIcon.ADD, "新建标签")
        self._btn_new_tab.setFixedSize(26, 26)
        self._btn_new_tab.clicked.connect(self._new_tab)
        trly.addWidget(self._btn_new_tab, 0, Qt.AlignBottom)
        trly.addStretch(1)

        # 隐身标识（默认隐藏）
        self._incognito_badge = QLabel("隐身", tab_row)
        self._incognito_badge.setVisible(False)
        self._incognito_badge.setStyleSheet(
            f"{font_css(self._c['ff'], max(10, self._c['fs'] - 2))}"
            f" color: {self._c['tag_purple']}; padding: 0 8px;"
        )
        trly.addWidget(self._incognito_badge, 0, Qt.AlignBottom)

        root.addWidget(tab_row)

        # ── 工具栏 ──
        toolbar = QWidget(self)
        toolbar.setObjectName("browserToolbar")
        self._toolbar = toolbar
        tly = QHBoxLayout(toolbar)
        tly.setContentsMargins(12, 6, 12, 6)
        tly.setSpacing(2)

        # 左侧导航组：← → ↻（刷新与停止共用同一位置，加载中互换）
        self._btn_back = self._make_tool_btn(FluentIcon.LEFT_ARROW, "后退")
        self._btn_forward = self._make_tool_btn(FluentIcon.RIGHT_ARROW, "前进")
        self._btn_reload = self._make_tool_btn(FluentIcon.SYNC, "刷新")
        self._btn_stop = self._make_tool_btn(FluentIcon.CANCEL, "停止")
        self._btn_stop.setVisible(False)
        tly.addWidget(self._btn_back)
        tly.addWidget(self._btn_forward)
        tly.addWidget(self._btn_reload)
        tly.addWidget(self._btn_stop)

        self._btn_back.clicked.connect(self._go_back)
        self._btn_forward.clicked.connect(self._go_forward)
        self._btn_reload.clicked.connect(self._reload)
        self._btn_stop.clicked.connect(self._stop)

        tly.addSpacing(8)

        # 地址栏
        self._url_bar = UrlBar(toolbar)
        self._url_bar.navigate_requested.connect(self._navigate_to_url)
        self._url_bar.set_completer_source(self._get_suggestions)
        tly.addWidget(self._url_bar, 1)

        tly.addSpacing(8)

        # 右侧动作组：外部打开 / 菜单（收藏星标已内嵌地址栏，次要操作收进菜单）
        self._btn_external = self._make_tool_btn(
            QIcon(_icon_path("external_open", self._is_dark)), "在外部浏览器打开"
        )
        self._btn_external.clicked.connect(self._open_in_system_browser)
        tly.addWidget(self._btn_external)

        self._btn_menu = self._make_tool_btn(FluentIcon.MENU, "菜单")
        self._btn_menu.clicked.connect(self._toggle_menu)
        tly.addWidget(self._btn_menu)

        self._url_bar.bookmark_toggled.connect(self._toggle_current_bookmark)

        root.addWidget(toolbar)

        # ── 收藏栏（有收藏时显示）──
        self._bookmark_bar = BookmarkBar(self, self)
        self._bookmark_bar.open_url.connect(self._navigate_to_url)
        root.addWidget(self._bookmark_bar)

        # ── 页面区（QStackedWidget）──
        self._stack = QStackedWidget(self)
        self._stack.setStyleSheet(
            f"QStackedWidget {{ background: {self._c['surface']}; border: none; }}"
        )
        root.addWidget(self._stack, 1)

        # ── 状态提示（底部浮出 toast）──
        # 原实现把状态栏 plot 进布局并永久 setVisible(False)，
        # 导致 8 处 _set_status() 的提示（H.264 不支持、收藏失败…）全写进看不见的控件。
        # 改成浮层：只在有消息时短暂出现，不占布局高度。
        self._status_lb = QLabel("", self)
        self._status_lb.setObjectName("browserToast")
        self._status_lb.setAlignment(Qt.AlignCenter)
        self._status_lb.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._status_lb.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(2600)
        self._toast_timer.timeout.connect(self._status_lb.hide)

        self._menu_panel = self._build_menu_panel(self)
        self._menu_panel.setVisible(False)

        for panel in self._popup_panels():
            panel.installEventFilter(self)
        self._install_popup_autohide()

    def _make_tool_btn(self, icon, tip: str) -> QToolButton:
        """工具栏按钮：支持 FluentIcon/qicon、QIcon 或文本（★/☆ 收藏星标）。"""
        btn = QToolButton(self)
        if isinstance(icon, str):
            btn.setText(icon)
        else:
            if hasattr(icon, "qicon"):
                icon = icon.qicon()
            btn.setIcon(icon)
            btn.setIconSize(QSize(16, 16))
        btn.setToolTip(tip)
        btn.setFixedSize(30, 30)
        btn.setStyleSheet(_tool_btn_style(self._c))
        return btn

    # ── 标签管理 ──

    def _new_tab(self, url: str = ""):
        """新建标签（懒创建：先占位，激活时才创建 Servo 视图）"""
        # 懒渲染：占位 widget 直到真正显示
        placeholder = QWidget(self._stack)
        placeholder.setStyleSheet(f"background: {self._c['surface']};")

        idx = len(self._views)
        self._stack.addWidget(placeholder)
        self._views.append(
            {
                "view": None,
                "url": url or "",
                "title": "新标签页",
                "placeholder": placeholder,
            }
        )

        self._tab_bar.addTab("新标签页")
        self._tab_bar.setCurrentIndex(idx)
        self._stack.setCurrentWidget(self._ensure_view(idx))
        self._update_tab_buttons()
        return idx

    def _ensure_view(self, idx: int):
        """确保指定标签的 Servo 视图 已创建（懒加载）"""
        entry = self._views[idx]
        if entry["view"] is not None:
            return entry["view"]

        self._trace_host_titlebar("browser.view_create.before")
        view = BrowserView(self._stack)
        view_details = (
            f"view_is_window={view.isWindow()} "
            f"view_native={view.testAttribute(Qt.WA_NativeWindow)} "
            f"view_uses_host_window={view.window() is self.window()}"
        )
        self._trace_host_titlebar("browser.view_create.after", view_details)
        view.openLinkRequested.connect(self._new_tab)
        view.saveLinkRequested.connect(self._save_link)
        view.startPageRequested.connect(self._on_start_page_requested)
        entry["view"] = view

        # 替换占位
        self._stack.removeWidget(entry["placeholder"])
        entry["placeholder"].deleteLater()
        entry["placeholder"] = None
        self._stack.insertWidget(idx, view)
        self._stack.setCurrentWidget(view)

        # 信号连接
        view.urlChanged.connect(lambda u, v=view: self._on_url_changed(v, v.display_url(u)))
        view.titleChanged.connect(lambda t, v=view: self._on_title_changed(v, t))
        view.loadStarted.connect(lambda v=view: self._on_load_started(v))
        view.loadFinished.connect(lambda ok, v=view: self._on_load_finished(v, ok))

        # 历史记录（M2）：加载完成后记录，避免重复
        view.loadFinished.connect(lambda ok, v=view: self._on_page_loaded(v, ok))

        target = entry["url"]
        if target:
            entry["url"] = ""
            view.setUrl(_to_qurl(target))
        else:
            view.show_start_page(build_start_page_html(theme_colors(self)))
            view.loadFinished.connect(lambda ok, v=view: self._push_start_data(v))
            self._push_start_data(view)
            view.loadFinished.connect(lambda ok, v=view, i=idx: self._diag_dump_start_page(v, i))
        return view

    def _diag_dump_start_page(self, view, idx):
        """[TEMP-DIAG] 抓同名页面的计算样式与尺寸，定位真实环境差异。"""
        from loguru import logger as _lg

        js = (
            "(() => {"
            "const cs = getComputedStyle(document.documentElement);"
            "const bs = getComputedStyle(document.body);"
            "const t = document.querySelector('.tile');"
            "return JSON.stringify({"
            "surface: cs.getPropertyValue('--surface').trim(),"
            "raised: cs.getPropertyValue('--raised').trim(),"
            "border: cs.getPropertyValue('--border').trim(),"
            "bodyBg: bs.backgroundColor,"
            "rootBg: getComputedStyle(document.documentElement).backgroundColor,"
            "tileBg: t ? getComputedStyle(t).backgroundColor : '-',"
            "tileBorder: t ? getComputedStyle(t).borderTopColor : '-',"
            "w: innerWidth, h: innerHeight,"
            "bodyW: document.body.scrollWidth, bodyH: document.body.scrollHeight,"
            "tiles: document.querySelectorAll('.tile').length,"
            "rows: document.querySelectorAll('.row').length,"
            "dpr: devicePixelRatio,"
            "css: cs.getPropertyValue('--accent').trim()"
            "});"
            "})()"
        )

        def report(value):
            _lg.warning(f"[START-DIAG] idx={idx} viewW={view.width()} viewH={view.height()} -> {value}")

        try:
            view.page().runJavaScript(js, report)
        except Exception as exc:
            _lg.warning(f"[START-DIAG] idx={idx} runJavaScript 失败: {exc}")

    def _save_link(self, url):
        from .downloads import save_link

        save_link(self, url)

    def _close_tab(self, idx: int):
        if idx < 0 or idx >= len(self._views):
            return
        entry = self._views.pop(idx)
        self._tab_bar.removeTab(idx)
        # 记录关闭栈（Ctrl+Shift+T 恢复）
        closed_url = entry.get("url") or ""
        if closed_url and not is_blank_page(closed_url):
            if not hasattr(self, "_closed_stack"):
                self._closed_stack = []
            self._closed_stack.append(closed_url)
            if len(self._closed_stack) > 10:
                self._closed_stack.pop(0)
        view = entry.get("view")
        if view is not None:
            self._stack.removeWidget(view)
            view.deleteLater()
        if not self._views:
            # 全部关闭 → 新建一个空白标签（Chrome 行为）
            self._new_tab()
        self._update_tab_buttons()

    def _close_others(self, keep_idx: int):
        for i in range(len(self._views) - 1, -1, -1):
            if i != keep_idx:
                self._close_tab(i)

    def _on_tab_moved(self, from_idx: int, to_idx: int):
        if from_idx == to_idx or not (0 <= from_idx < len(self._views)):
            return
        entry = self._views.pop(from_idx)
        self._views.insert(to_idx, entry)
        widget = entry.get("view") or entry.get("placeholder")
        if widget is not None:
            self._on_tab_changed(self._tab_bar.currentIndex())
        self._sync_url_bar(self._tab_bar.currentIndex())
        self._update_bookmark_state()
        self._update_tab_buttons()

    def _on_tab_changed(self, idx: int):
        self._exit_design_mode()
        if 0 <= idx < len(self._views):
            entry = self._views[idx]
            if entry["view"] is None:
                self._ensure_view(idx)
            else:
                self._stack.setCurrentWidget(entry["view"])
                self._sync_url_bar(idx)
            self._update_bookmark_state()
            self._update_tab_buttons()
            self._clip_video_popups()

    def _index_for_view(self, view) -> int:
        for idx, entry in enumerate(self._views):
            if entry.get("view") is view:
                return idx
        return -1

    def _on_url_changed(self, view, url):
        idx = self._index_for_view(view)
        if idx < 0 or idx >= len(self._views):
            return
        self._views[idx]["url"] = url.toString()
        if idx == self._tab_bar.currentIndex():
            self._sync_url_bar(idx)
            self._update_bookmark_state()
            self._update_tab_buttons()
            self._clip_video_popups()

    def _on_title_changed(self, view, title: str):
        idx = self._index_for_view(view)
        if idx < 0 or idx >= len(self._views):
            return
        if not title:
            title = self._views[idx].get("url") or "新标签页"
        self._views[idx]["title"] = title
        if idx == self._tab_bar.currentIndex():
            self._update_bookmark_state()
        loading = self._views[idx].get("loading", False)
        display = f"● {title}" if loading else title
        self._tab_bar.setTabText(idx, display)
        self._tab_bar.setTabToolTip(idx, self._views[idx].get("url", ""))
        # favicon 槽：内核提供站点 icon 时装到标签上，没有就留空
        icon = getattr(view, "icon", None)
        if callable(icon):
            try:
                qicon = icon()
            except Exception:
                qicon = None
            if qicon is not None and not qicon.isNull():
                self._tab_bar.setTabIcon(idx, qicon)

    def _sync_url_bar(self, idx: int):
        if 0 <= idx < len(self._views):
            self._url_bar.set_url(self._views[idx].get("url", ""))

    # ── 加载状态（80ms 合并）──

    def _on_load_started(self, view):
        self._exit_design_mode()
        idx = self._index_for_view(view)
        if idx < 0 or idx >= len(self._views):
            return
        self._views[idx]["loading"] = True
        self._set_status("加载中…")
        self._tab_bar.setTabText(idx, f"● {self._views[idx].get('title', '')}")
        if idx == self._tab_bar.currentIndex():
            self._btn_reload.setVisible(False)
            self._btn_stop.setVisible(True)
            self._url_bar.set_loading(True, 5)
            self._update_tab_buttons()

    def _on_load_finished(self, view, ok: bool):
        idx = self._index_for_view(view)
        if idx < 0 or idx >= len(self._views):
            return
        self._views[idx]["loading"] = False
        if idx == self._tab_bar.currentIndex():
            self._btn_reload.setVisible(True)
            self._btn_stop.setVisible(False)
            self._url_bar.set_loading(False, 100 if ok else 0)
            self._update_tab_buttons()
        self._set_status("完成" if ok else "加载失败")
        # 刷新标题（去掉 ● 前缀）
        title = self._views[idx].get("title", "")
        self._tab_bar.setTabText(idx, title)
        if ok:
            self._maybe_check_h264(view)

    # ── 视频解码能力探测（H.264 缺失提示）──

    def _maybe_check_h264(self, view):
        """页面加载成功后探测内核 H.264 解码能力（仅首次探测）

        内核能力是全局属性，与具体页面无关 → 探测一次并缓存结果，
        避免每个页面反复 runJavaScript 的开销与状态栏刷屏。
        探测失败按"支持"处理（不打扰用户，仅失去提示机会）。
        """
        global _H264_SUPPORTED
        if _H264_SUPPORTED is not None:
            return
        try:
            page = view.page()
            page.runJavaScript(
                "document.createElement('video').canPlayType('video/mp4; codecs=\"avc1.42E01E\"')",
                self._on_h264_probe,
            )
        except RuntimeError:
            _H264_SUPPORTED = True  # view 已销毁，按支持处理避免反复探测

    def _on_h264_probe(self, result):
        """canPlayType 探测回调：空串 = 无 H.264 解码器 → 状态栏提示外部浏览器"""
        global _H264_SUPPORTED
        _H264_SUPPORTED = bool(result and result != "")
        if not _H264_SUPPORTED:
            try:
                self._set_status(_NO_H264_HINT)
            except RuntimeError:
                pass  # 窗口已销毁

    # ── 导航 ──

    def _navigate_to_url(self, url: str):
        """地址栏导航入口"""
        idx = self._tab_bar.currentIndex()
        if idx < 0:
            return
        view = self._ensure_view(idx)
        view.setUrl(_to_qurl(url))
        view.setFocus()

    def _go_back(self):
        view = self._current_view()
        if view:
            view.back()
            view.setFocus()

    def _go_forward(self):
        view = self._current_view()
        if view:
            view.forward()
            view.setFocus()

    def _reload(self):
        view = self._current_view()
        if view:
            view.reload()

    def _stop(self):
        view = self._current_view()
        if view:
            view.page().runJavaScript("window.stop()")

    def _current_view(self):
        idx = self._tab_bar.currentIndex()
        if 0 <= idx < len(self._views):
            return self._views[idx].get("view")
        return None

    # ── Design Mode ──

    def _toggle_design_mode(self):
        from .design_mode import DesignMode

        self._menu_panel.setVisible(False)
        if self._design_mode is None:
            self._design_mode = DesignMode(self)
        self._design_mode.toggle()

    def _exit_design_mode(self):
        """切标签、导航、关卡片时调用，幂等。"""
        mode = getattr(self, "_design_mode", None)
        if mode is not None:
            mode.stop()

    def _focus_input(self):
        """退出拾取后把焦点交还输入框。

        input.write 没有纯聚焦接口，且 append=True 的实现是
        ``existing + "\n" + text``，写空串会凭空多一个换行。
        改为读回原文再用覆盖模式原样写回：文本不变，光标落到末尾。
        """
        try:
            from app.plugins.sdk import caps_for

            read = caps_for("input.read", plugin="system-browser", surface="ui")
            write = caps_for("input.write", plugin="system-browser", surface="ui")
            if read is None or write is None:
                return
            text = (read() or {}).get("text", "") or ""
            write(text, append=False, focus=True)
        except Exception:
            pass

    def _update_tab_buttons(self):
        view = self._current_view()
        can_back, can_forward = False, False
        if view is not None:
            try:
                can_back = view.history().canGoBack()
                can_forward = view.history().canGoForward()
            except Exception:
                # 历史状态未知时允许点击，由 back()/forward() 自行处理
                can_back = can_forward = True
        self._btn_back.setEnabled(can_back)
        self._btn_forward.setEnabled(can_forward)

    # ── 性能：后台标签冻结 ──

    def _apply_theme(self):
        """拉取最新主题派生色并应用到全部控件（无 ctx 时跟随 FluentWidgets 主题）。"""
        c = theme_colors(self)
        self._c = c
        self._is_dark = c["is_dark"]

        font = QFont(c["ff"])
        font.setPixelSize(c["fs"])
        self.setFont(font)

        self._stack.setStyleSheet(
            f"QStackedWidget {{ background: {c['surface']}; border: none; }}"
        )
        self._status_lb.setStyleSheet(
            f"QLabel#browserToast {{ background: {c['card']}; color: {c['text']};"
            f" border: 1px solid {c['border']}; border-radius: 10px;"
            f" padding: 6px 14px; {font_css(c['ff'], max(10, c['fs'] - 1))} }}"
        )
        self._incognito_badge.setStyleSheet(
            f"{font_css(c['ff'], max(10, c['fs'] - 2))} color: {c['tag_purple']}; padding: 0 8px;"
        )

        button_style = _tool_btn_style(c)
        for button in (
            self._btn_back,
            self._btn_forward,
            self._btn_reload,
            self._btn_stop,
            self._btn_new_tab,
            self._btn_menu,
            self._btn_external,
        ):
            button.setStyleSheet(button_style)
        # 层次：标签行凹陷（header_bg），工具栏跟页面同色（surface），
        # 选中标签用 surface 浮起时自然与工具栏连体，不需要画分隔线。
        chrome_bg = c["header_bg"]
        self._tab_row.setStyleSheet(
            f"#browserTabRow {{ background: {chrome_bg}; }}"
        )
        self._toolbar.setStyleSheet(
            f"#browserToolbar {{ background: {c['surface']}; }}"
        )

        # 外部打开按钮图标随主题切换（深色主题用浅色线条版本）
        self._btn_external.setIcon(QIcon(_icon_path("external_open", c["is_dark"])))
        self._menu_pick_btn.setIcon(QIcon(_icon_path("picker", c["is_dark"])))
        # 拦截摘要（原底部状态栏被永久隐藏，改挂在菜单项 tooltip 上）
        self._menu_intercept_btn.setToolTip(config_summary())

        self._menu_panel.setStyleSheet(
            f"QFrame {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; }}"
            f"QLabel {{ color: {c['text']}; {font_css(c['ff'], max(10, c['fs'] - 1))} padding: 4px 8px; }}"
            f"QToolButton {{ border: none; color: {c['text']}; {font_css(c['ff'], max(10, c['fs'] - 1))}"
            " padding: 7px 10px; border-radius: 6px; text-align: left; }"
            f"QToolButton:hover {{ background: {c['hover']}; }}"
        )
        self._url_bar.apply_theme(c)
        self._tab_bar.apply_theme(c)
        self._bookmark_bar.apply_theme()
        from .panel_base import apply_panel_theme

        for attr in self._POPUP_PANEL_ATTRS:
            panel = getattr(self, attr, None)
            if panel is not None and panel.isVisible():
                apply_panel_theme(panel, self)
                if attr == "_downloads_panel" and panel._results.currentWidget() is panel._list:
                    panel._render_items()
        for entry in self._views:
            placeholder = entry.get("placeholder")
            if placeholder is not None:
                placeholder.setStyleSheet(f"background: {c['surface']};")

    # ── 菜单面板（收藏/历史/下载 管理）──

    def _build_menu_panel(self, parent) -> QWidget:
        panel = QFrame(parent)
        panel.setFixedWidth(200)
        ply = QVBoxLayout(panel)
        ply.setContentsMargins(6, 6, 6, 6)
        ply.setSpacing(2)

        for icon, text, slot in (
            (FluentIcon.BOOK_SHELF, "收藏夹", self._toggle_bookmarks),
            (FluentIcon.HISTORY, "历史记录", self._toggle_history),
            (FluentIcon.SAVE, "另存当前网址", lambda: self._save_link(self._current_bookmark_url())),
            (FluentIcon.CODE, "网页开发者工具", self.open_devtools),
            (FluentIcon.DOWNLOAD, "下载管理", self._toggle_downloads),
        ):
            btn = QToolButton(panel)
            btn.setIcon(icon.qicon())
            btn.setIconSize(QSize(16, 16))
            btn.setText(text)
            btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            btn.clicked.connect(slot)
            ply.addWidget(btn)

        # 工具组（分离线）：拾取页面元素 / 拦截设置
        sep = QFrame(panel)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: rgba(128,128,128,0.15);")
        ply.addWidget(sep)

        btn = QToolButton(panel)
        btn.setIcon(QIcon(_icon_path("picker", self._is_dark)))
        btn.setIconSize(QSize(16, 16))
        btn.setText("拾取页面元素")
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setToolTip("Ctrl+Shift+C")
        btn.clicked.connect(self._toggle_design_mode)
        self._menu_pick_btn = btn
        ply.addWidget(btn)

        btn = QToolButton(panel)
        btn.setIcon(FluentIcon.SETTING.qicon())
        btn.setIconSize(QSize(16, 16))
        btn.setText("拦截设置")
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setToolTip(config_summary())
        btn.clicked.connect(self._open_redirect_settings)
        self._menu_intercept_btn = btn
        ply.addWidget(btn)

        # 末项：关闭窗口（工具栏不再常驻关闭按钮）
        sep = QFrame(panel)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: rgba(128,128,128,0.15);")
        ply.addWidget(sep)

        btn = QToolButton(panel)
        btn.setIcon(FluentIcon.CLOSE.qicon())
        btn.setIconSize(QSize(16, 16))
        btn.setText("关闭浏览器")
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.clicked.connect(self._close_card)
        ply.addWidget(btn)
        return panel

    def _clip_video_popups(self):
        current = self._current_view()
        clip = getattr(getattr(current, "_view", None), "clip_popups", None)
        if clip:
            clip(self._popup_panels())

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Hide, QEvent.Move, QEvent.Resize):
            self._clip_video_popups()
        return super().eventFilter(obj, event)

    def _position_popup(self, panel):
        panel.installEventFilter(self)
        anchor = self._btn_menu.mapTo(
            self, QPoint(self._btn_menu.width(), self._btn_menu.height())
        )
        y = anchor.y() + 4
        if hasattr(panel, "preferred_size"):
            width, height = panel.preferred_size
            panel.resize(min(width, max(1, self.width() - 16)), min(height, max(1, self.height() - y - 8)))
        else:
            panel.adjustSize()
        x = max(8, min(anchor.x(), self.width() - 8) - panel.width())
        panel.move(x, y)
        panel.raise_()
        self._clip_video_popups()

    def _position_menu(self):
        self._position_popup(self._menu_panel)

    # 卡片内嵌悬浮面板（历史/收藏/下载统一弹窗格式）的属性名清单：
    # 菜单打开时互斥隐藏、resize 时统一重定位、失焦时自动收起
    _POPUP_PANEL_ATTRS = ("_history_panel", "_bookmarks_panel", "_downloads_panel")

    def _popup_panels(self):
        """全部卡片内嵌悬浮弹层（含菜单与收藏栏溢出）"""
        panels = [self._menu_panel]
        for attr in self._POPUP_PANEL_ATTRS:
            panel = getattr(self, attr, None)
            if panel is not None:
                panels.append(panel)
        overflow = getattr(self._bookmark_bar, "_overflow", None)
        if overflow is not None:
            panels.append(overflow)
        return panels

    def _hide_all_popups(self):
        for panel in self._popup_panels():
            panel.hide()

    def _install_popup_autohide(self):
        """弹层失焦自动收起：点页面/地址栏/切窗口时关闭，而不是一直悬着"""
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            self._focus_app = app
            app.focusChanged.connect(self._on_app_focus_changed)

    def _on_app_focus_changed(self, _old, _new):
        if not any(panel.isVisible() for panel in self._popup_panels()):
            return
        # 合并同一轮连续焦点变化，避开点击触发按钮瞬间误关
        QTimer.singleShot(0, self._hide_popups_outside_focus)

    def _hide_popups_outside_focus(self):
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        focus = app.focusWidget() if app is not None else None
        triggers = {self._btn_menu, getattr(self._bookmark_bar, "_more_btn", None)}
        triggers.discard(None)
        for panel in self._popup_panels():
            if not panel.isVisible():
                continue
            if focus is not None and (panel is focus or panel.isAncestorOf(focus)):
                continue
            # 焦点落在触发按钮上时不关，交给 clicked 的 toggle 处理
            if any(t is focus or t.isAncestorOf(focus) for t in triggers):
                continue
            panel.hide()

    def mousePressEvent(self, event):
        self._hide_all_popups()
        super().mousePressEvent(event)

    def _hide_popup_panels(self):
        """隐藏全部卡片内嵌悬浮面板（互斥显示，同一时刻只留一个）"""
        for attr in self._POPUP_PANEL_ATTRS:
            panel = getattr(self, attr, None)
            if panel is not None:
                panel.hide()

    def _reposition_popup_panels(self):
        """resize 时重定位所有可见悬浮面板（越界会被卡片裁切）"""
        for attr in self._POPUP_PANEL_ATTRS:
            panel = getattr(self, attr, None)
            if panel is not None and panel.isVisible():
                self._position_popup(panel)

    def _toggle_menu(self):
        visible = not self._menu_panel.isVisible()
        if visible:
            self._hide_popup_panels()
            self._position_menu()
        self._menu_panel.setVisible(visible)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_menu_panel") and self._menu_panel.isVisible():
            self._position_menu()
        self._reposition_popup_panels()
        if getattr(self, "_status_lb", None) is not None and self._status_lb.isVisible():
            self._position_toast()

    def _toggle_bookmarks(self):
        from .bookmarks import show_bookmarks_panel

        self._menu_panel.setVisible(False)
        self._hide_popup_panels()  # 互斥：同一时刻只显示一个悬浮面板
        show_bookmarks_panel(self)

    def _toggle_history(self):
        from .history import show_history_panel

        self._menu_panel.setVisible(False)
        self._hide_popup_panels()
        show_history_panel(self)

    def _toggle_downloads(self):
        from .downloads import show_downloads_panel

        self._menu_panel.setVisible(False)
        self._hide_popup_panels()
        show_downloads_panel(self)

    def _open_redirect_settings(self):
        """打开拦截设置弹窗（菜单 → 拦截设置）"""
        from .redirect_settings import show_redirect_settings

        self._menu_panel.setVisible(False)
        show_redirect_settings(self, owner=self)

    def open_devtools(self):
        from .devtools import open_devtools_for

        open_devtools_for(self)

    def open_incognito(self):
        from .incognito import open_incognito_window

        open_incognito_window(self)

    # ── 数据接口 ──

    def _current_bookmark_url(self) -> str:
        view = self._current_view()
        return view.url().toString() if view is not None else ""

    def _update_bookmark_state(self):
        url = self._current_bookmark_url()
        valid = bool(url and not is_blank_page(url))
        saved = valid and any(item.get("url") == url for item in self._bookmarks_cache)
        self._url_bar.set_bookmark_state(saved, valid)
        self._btn_external.setEnabled(valid)

    def _toggle_current_bookmark(self):
        url = self._current_bookmark_url()
        if not url or is_blank_page(url):
            return
        existing = next(
            (item for item in self._bookmarks_cache if item.get("url") == url), None
        )
        if existing is not None:
            if not remove_bookmark(url):
                self._set_status("取消收藏失败")
                return
        else:
            idx = self._tab_bar.currentIndex()
            title = (
                self._views[idx].get("title", "") if 0 <= idx < len(self._views) else ""
            )
            if not title or title == "新标签页":
                title = urlparse(url).hostname or url
            if not add_bookmark(url, title):
                self._set_status("收藏失败")
                return
        self._refresh_bookmarks()
        self._async_refresh_suggestions()

    def _refresh_bookmarks(self):
        self._loader.load("bookmarks", self._on_bookmarks_ready, limit=500)

    def _on_bookmarks_ready(self, items):
        self._bookmarks_cache = list(items)
        self._bookmark_bar.set_items(self._bookmarks_cache)
        self._update_bookmark_state()

    def _open_in_system_browser(self):
        """在系统默认浏览器中打开当前标签页 URL（绕过内置浏览器重定向）"""
        url = self._current_bookmark_url()
        if not url or is_blank_page(url):
            return
        if open_in_system_browser(url):
            self._set_status("已在系统默认浏览器打开")
        else:
            self._set_status("打开系统浏览器失败")

    def _close_card(self):
        self._menu_panel.hide()
        self._bookmark_bar._overflow.hide()
        self.hide()
        self.closed.emit()

    def _on_page_loaded(self, view, ok: bool):
        """页面加载完成后记录历史（url + 标题）"""
        idx = self._index_for_view(view)
        if not ok:
            return
        if idx < 0 or idx >= len(self._views):
            return
        view = self._views[idx].get("view")
        if view is None:
            return
        url_str = view.url().toString()
        if url_str and not is_blank_page(url_str):
            title = self._views[idx].get("title", "")
            record_history(url_str, title)
            # H2 修复：异步刷新地址栏补全（主线程不阻塞）
            self._async_refresh_suggestions()
            # 历史变了，其他标签里的起始页要同步（下次打开卡片或切回时推）
            self._refresh_start_data()

    def _refresh_download_panel(self):
        """刷新下载面板（下载完成时调用）"""
        panel = getattr(self, "_downloads_panel", None)
        if panel is not None and panel.isVisible():
            panel._reload()

    def _get_suggestions(self):
        """url_bar.completer_source 同步兜底 — 返回内存缓存

        H2 修复：地址栏输入时频繁触发，不会阻塞主线程。
        数据由 _async_refresh_suggestions() 在后台加载完成后回填。
        """
        return list(self._suggestions_cache)

    def _async_refresh_suggestions(self):
        """H2 修复：后台异步加载地址栏补全数据"""
        self._loader.load(
            "suggestions",
            self._on_suggestions_ready,
            limit=50,
        )

    def _on_suggestions_ready(self, items: List[Tuple[str, str]]):
        """suggestions 异步回调 — 更新内存缓存 + 重建 QCompleter"""
        self._suggestions_cache = list(items)
        self._url_bar.update_completer()

    def _refresh_panels(self):
        """show_card 时异步刷新补全与收藏数据。"""
        self._async_refresh_suggestions()
        self._refresh_bookmarks()
        self._refresh_start_data()

    # ── 起始页工作台 ──

    def _refresh_start_data(self):
        """异步拉取起始页数据（收藏 + 历史），就绪后推给所有起始页视图。"""
        self._loader.load("bookmarks", self._on_start_data_ready, limit=200)
        self._loader.load("history", self._on_start_history_ready, limit=40)

    def _on_start_data_ready(self, items):
        self._start_tiles = list(items)
        self._push_start_data_to_all()

    def _on_start_history_ready(self, items):
        self._start_recent = list(items)
        self._push_start_data_to_all()

    def _push_start_data_to_all(self):
        for entry in self._views:
            view = entry.get("view")
            if view is not None:
                self._push_start_data(view)

    def _push_start_data(self, view):
        """把当前缓存推给指定视图；非起始页/页面未就绪时自动忽略。"""
        push = getattr(view, "send_start_data", None)
        if push is None:
            return
        push(render_script(self._start_tiles, self._start_recent))

    def _on_start_page_requested(self, text: str):
        """起始页发起的跳转：规范化后走与地址栏相同的导航路径。"""
        text = (text or "").strip()
        if not text:
            return
        url = normalize_url(text)
        if not url:
            from .url_bar import _search_url

            url = _search_url(text)
        self._navigate_to_url(url)

    def _set_status(self, text: str):
        self._show_toast(text)

    def _show_toast(self, text: str):
        """底部浮出短提示：不占布局高度，2.6s 后自动消失。"""
        if not text:
            return
        self._status_lb.setText(text)
        self._status_lb.adjustSize()
        self._position_toast()
        self._status_lb.show()
        self._status_lb.raise_()
        self._toast_timer.start()

    def _position_toast(self):
        label = self._status_lb
        width = min(label.width(), max(1, self.width() - 32))
        label.resize(width, label.height())
        label.move((self.width() - width) // 2, self.height() - label.height() - 16)

    def _setup_shortcuts(self):
        from .shortcuts import install_shortcuts

        install_shortcuts(self)

    # ── 关闭 ──

    def deleteLater(self):
        global _CURRENT_CARD
        if _CURRENT_CARD is self:
            _CURRENT_CARD = None
        # 主题刷新目标注销（weakref 注册，显式移除避免脏引用）
        try:
            from app.plugins.sdk import theme_manager

            theme_manager.unregister_refresh_target(self)
        except Exception:
            pass
        # 关闭所有隐身窗口，释放它们持有的 OTR profile
        try:
            from .incognito import close_all_incognito_windows

            close_all_incognito_windows()
        except Exception:
            pass
        self._loader.cleanup()
        app = getattr(self, "_focus_app", None)
        if app is not None:
            try:
                app.focusChanged.disconnect(self._on_app_focus_changed)
            except (TypeError, RuntimeError):
                pass
            self._focus_app = None
        for entry in self._views:
            view = entry.get("view")
            if view is not None:
                try:
                    view.deleteLater()
                except RuntimeError:
                    pass
        super().deleteLater()

    # ══════════════════════════════════════════════════════
    # function 命令 handlers（类级静态方法，供 FunctionCommandHandlers）
    # ══════════════════════════════════════════════════════

    @staticmethod
    def handle_browser_command(args: str):
        """/browser [url] — 打开/聚焦浏览器，可选导航到 URL"""
        card = reveal_browser()
        if card is None:
            return
        args = (args or "").strip()
        if args:
            url = normalize_url(args)
            if url:
                card._navigate_to_url(url)
            else:
                card._navigate_to_url(_search_url(args))

    @staticmethod
    def handle_browser_new(args: str):
        """/browser-new — 新建标签页"""
        card = reveal_browser()
        if card is not None:
            card._new_tab()

    @staticmethod
    def handle_browser_devtools(args: str):
        """/browser-devtools — 打开 DevTools"""
        card = reveal_browser()
        if card is not None:
            card.open_devtools()

    @staticmethod
    def handle_browser_incognito(args: str):
        """/browser-incognito — 打开隐身窗口"""
        card = reveal_browser()
        if card is not None:
            card.open_incognito()


# ══════════════════════════════════════════════════════════
# 工具函数（延迟导入避免循环依赖）
# ══════════════════════════════════════════════════════════

# N2 修复：_create_page 已抽到 ui/_page_factory.py，统一供 browser_window + incognito 使用
# N5 修复：_incognito 模块级标志已删除（主卡片永远非隐身，隐身走独立 IncognitoWindow）


def _to_qurl(url: str):
    from PyQt5.QtCore import QUrl

    return QUrl(url)


def open_in_system_browser(url: str) -> bool:
    """在系统默认浏览器中打开 URL

    ⚠️ 不能直接用 webbrowser.open / QDesktopServices.openUrl / os.startfile：
    它们已被 external_open 重定向到内置浏览器，会形成回环
    （v1.4.0 修复：os.startfile 也被 patch，「外部打开」按钮曾再次被拦回）。
    统一走 external_open.open_url_external —— 通过代理属性取回原始入口。
    """
    if not url:
        return False
    try:
        from .external_open import open_url_external

        return open_url_external(url)
    except Exception:
        return False


def _search_url(query: str) -> str:
    from urllib.parse import quote

    return f"https://www.bing.com/search?q={quote(query)}"
