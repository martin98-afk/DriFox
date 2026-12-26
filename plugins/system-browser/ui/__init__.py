"""注册工作台浏览器、命令和进程内 MCP 工具。"""

from pathlib import Path

from app.plugins.sdk import caps_for

from .browser_window import BrowserWindowCard
from .data import load_recent_web_pages
from .external_open import install_redirect, uninstall_redirect
from .mcp_handler import MCP_TOOLS, mcp_handle


def _release_legacy_cards(registry):
    """清除从 1.9 升级时已挂到工作台、但在 setPage 阶段初始化失败的控件。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QWidget

    panel = registry._workbench_panel()
    if panel is None:
        return
    for widget in panel.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
        cls = type(widget)
        if (cls.__module__, cls.__name__) != (BrowserWindowCard.__module__, BrowserWindowCard.__name__):
            continue
        if not hasattr(cls, "_apply_tab_limits") or any(
            widget is instances.get("browser") for instances in registry._card_widget_instances.values()
        ):
            continue
        widget.hide()
        widget.setParent(None)
        QWidget.deleteLater(widget)


def register_ui(registry):
    _release_legacy_cards(registry)
    for name, description, handler in (
        ("browser", "打开浏览器，可指定网址", BrowserWindowCard.handle_browser_command),
        ("browser-new", "新建浏览器标签页", BrowserWindowCard.handle_browser_new),
        ("browser-devtools", "打开网页开发者工具", BrowserWindowCard.handle_browser_devtools),
        ("browser-passwords", "管理已保存密码", BrowserWindowCard.handle_browser_passwords),
        ("browser-incognito", "打开隐身窗口", BrowserWindowCard.handle_browser_incognito),
    ):
        registry.register_ui_command(name, description, handler, owner="system-browser")
    registry.register_floating_card(
        plugin_name="system-browser",
        card_id="browser",
        widget_class=BrowserWindowCard,
        container="right",
        title="浏览器",
        default_visible=False,
        metadata={
            "primary_entry": {"kind": "sidebar", "icon_path": str(Path(__file__).parents[1] / "icon.svg")},
            # 入口（开始页网格 / 侧栏）不是常驻主卡片：每次点击都开一个独立浏览器页签
            "launcher_command": "browser",
            "recent_web_pages": load_recent_web_pages,
        },
    )
    install_redirect()
    register = caps_for("mcp.register", surface="ui")
    if register:
        register("browser", mcp_handle, tools=MCP_TOOLS)


def unload_ui(registry):
    from .incognito import close_all_incognito_windows

    uninstall_redirect()
    close_all_incognito_windows()
