# -*- coding: utf-8 -*-
"""history-manager 插件 UI 注册入口

左侧浮动卡通过 HistoryService 向宿主提供刷新、项目筛选和旧卡片代理。
页面通过插件能力读取历史并执行操作，注册后同时获得 /history 命令。
"""

from loguru import logger

_PLUGIN_NAME = "history-manager"


class HistoryService:
    """历史会话服务门面（页面引用 + 刷新入口）

    宿主侧用法（``MainWidget``）::

        svc = UIPluginRegistry.get_instance().get_service("service.history-manager:history")
        svc.page   # HistoryPage（工作台页）
        svc.card   # HistoryPage（兼容旧卡片接口）
    """

    SERVICE_NAME = "history"

    def __init__(self) -> None:
        self._page = None
        self._pages: list = []
        self._page_factory = None

    def bind_page_factory(self, factory) -> None:
        """登记页面工厂：宿主侧栏嵌入时经 create_page 创建同款页面。"""
        self._page_factory = factory

    def create_page(self, parent=None, context=None):
        """创建历史页实例（宿主侧栏嵌入用；与浮动卡共用同一页面类）。"""
        if self._page_factory is None:
            return None
        return self._page_factory(parent, context)

    def bind_page(self, page) -> None:
        # 页面销毁时立即移除缓存引用，不等待用户下次打开侧栏。
        if page not in self._pages and (destroyed := getattr(page, "destroyed", None)) is not None:
            destroyed.connect(self._live_pages)
        self._page = page
        self._pages = [p for p in self._pages if p is not page]
        self._pages.append(page)

    def _live_pages(self) -> list:
        """存活页面列表（侧栏嵌入页 + 浮动卡页可能同时存在）。"""
        live = []
        for page in self._pages:
            try:
                from PyQt5 import sip

                if sip.isdeleted(page):
                    continue
            except Exception:
                pass
            live.append(page)
        self._pages = live
        if self._page not in live:
            self._page = live[0] if live else None
        return live

    @property
    def page(self):
        """主页面：优先首个存活页面（侧栏嵌入页先于浮动卡页创建）。"""
        self._live_pages()
        return self._page

    @staticmethod
    def sidebar_script() -> str:
        """无会话数据的共享树脚本。"""
        from pathlib import Path

        return Path(__file__).with_name("tree.js").read_text(encoding="utf-8")

    def sidebar_data(self) -> dict | None:
        page = self.visible_page() or self.page
        return page.sidebar_data() if page is not None else None

    def pages(self) -> list:
        """全部存活页面（侧栏嵌入页 / 浮动卡页）。"""
        return self._live_pages()

    @property
    def card(self):
        page = self.page
        return page.card if page is not None else None

    def refresh(self) -> None:
        for page in self._live_pages():
            page.refresh()

    def set_opacity(self, opacity: float) -> None:
        for page in self._live_pages():
            page.set_opacity(opacity)

    # ── 项目选择面板代理（宿主标题栏项目 icon / 命令入口驱动） ──

    def visible_page(self):
        """当前可见的历史页面（侧栏嵌入页 / 左侧浮动卡页）；都不可见时返回 None。"""
        for page in self._live_pages():
            try:
                if page.isVisible():
                    return page
            except RuntimeError:
                continue
        return None

    def open_project_selector(self) -> None:
        """展开项目选择面板（并刷新面板数据）

        侧栏嵌入页与左侧浮动卡页可能同时存活：隐藏页的 WebView 仍在跑 JS，
        广播 project-panel 会各弹一份 PickerPopup（隐藏页 host 坐标还是旧布局，
        菜单落在错位处）。只驱动一个页面：优先可见页，都不在可见态时退回主页
        （宿主调用前会先打开历史卡片）。
        """
        page = self.visible_page() or self.page
        if page is not None and hasattr(page, "open_project_selector"):
            page.open_project_selector()

    def collapse_project_selector(self) -> None:
        """收起项目选择面板（切项目 / 归档项目后）"""
        for page in self._live_pages():
            if hasattr(page, "collapse_project_selector"):
                page.collapse_project_selector()

    def refresh_project_selector_data(self) -> None:
        """刷新项目选择面板数据（项目增删 / 导入导出后）"""
        for page in self._live_pages():
            if hasattr(page, "refresh_project_selector_data"):
                page.refresh_project_selector_data()


def register_ui(registry) -> None:
    """历史会话页 ui 组件注册入口（被 UIPluginRegistry.load_plugin 调用）

    Args:
        registry: UIPluginRegistry 单例
    """
    from .history_web_page import HistoryPage

    service = HistoryService()

    class _BoundHistoryPage(HistoryPage):
        """构造即回绑服务的页面（服务→页面引用由插件自身维护）"""

        def __init__(self, parent=None, context=None):
            super().__init__(parent)
            self.context = context or {}
            service.bind_page(self)

    service.bind_page_factory(lambda parent=None, context=None: _BoundHistoryPage(parent, context))

    try:
        registry["ui.slots"](
            "register",
            slot="card:floating",
            entry_id="history-manager",
            widget_class=_BoundHistoryPage,
            container="left",
            title="历史会话",
            default_visible=True,
            metadata={"hide_sidebar": True},
        )
        logger.info("[history-manager] 已注册左侧浮动卡: history-manager（历史会话）")
    except Exception as e:
        logger.warning(f"[history-manager] 注册浮动卡失败（历史列表将缺失）: {e}")

    try:
        from drifox_zero.sdk import pool_for

        registry.publish_service(
            "service.history-manager:history",
            pool_for(surface="ui"),
            service,
            methods=(
                "sidebar_data",
                "sidebar_script",
                "create_page",
                "pages",
                "visible_page",
                "refresh",
                "set_opacity",
                "open_project_selector",
                "collapse_project_selector",
                "refresh_project_selector_data",
            ),
            properties=("page", "card"),
        )
        logger.info("[history-manager] 已注册 HistoryService")
    except Exception as e:
        logger.warning(f"[history-manager] 注册 HistoryService 失败: {e}")
