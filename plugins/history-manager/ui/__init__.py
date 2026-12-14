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

        svc = UIPluginRegistry.get_instance().get_service("history")
        svc.page   # HistoryPage（工作台页）
        svc.card   # HistoryPage（兼容旧卡片接口）
    """

    SERVICE_NAME = "history"

    def __init__(self) -> None:
        self._page = None

    def bind_page(self, page) -> None:
        self._page = page

    @property
    def page(self):
        return self._page

    @property
    def card(self):
        return self._page.card if self._page is not None else None

    def refresh(self) -> None:
        if self._page is not None:
            self._page.refresh()

    def set_opacity(self, opacity: float) -> None:
        if self._page is not None:
            self._page.set_opacity(opacity)

    # ── 项目选择面板代理（宿主标题栏项目 icon / 命令入口驱动） ──

    def open_project_selector(self) -> None:
        """展开项目选择面板（并刷新面板数据）"""
        if self._page is not None and hasattr(self._page, "open_project_selector"):
            self._page.open_project_selector()

    def collapse_project_selector(self) -> None:
        """收起项目选择面板（切项目 / 归档项目后）"""
        if self._page is not None and hasattr(self._page, "collapse_project_selector"):
            self._page.collapse_project_selector()

    def refresh_project_selector_data(self) -> None:
        """刷新项目选择面板数据（项目增删 / 导入导出后）"""
        if self._page is not None and hasattr(self._page, "refresh_project_selector_data"):
            self._page.refresh_project_selector_data()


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

    try:
        registry.register_floating_card(
            plugin_name=_PLUGIN_NAME,
            card_id="history-manager",
            widget_class=_BoundHistoryPage,
            container="left",
            title="历史会话",
            default_visible=True,  # 左侧停靠区常驻显示
        )
        logger.info("[history-manager] 已注册左侧浮动卡: history-manager（历史会话）")
    except Exception as e:
        logger.warning(f"[history-manager] 注册浮动卡失败（历史列表将缺失）: {e}")

    try:
        registry.register_service(HistoryService.SERVICE_NAME, service, plugin_name=_PLUGIN_NAME)
        logger.info("[history-manager] 已注册 HistoryService")
    except Exception as e:
        logger.warning(f"[history-manager] 注册 HistoryService 失败: {e}")
