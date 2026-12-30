"""注册工作台浏览器、命令和进程内 MCP 工具。"""

from pathlib import Path

from drifox_zero.sdk import caps_for, pool_for

from .browser_window import BrowserWindowCard
from .data import load_recent_web_pages
from .external_open import _get_dispatcher, open_url
from .mcp_handler import MCP_TOOLS, mcp_handle


def register_ui(registry):
    registry.discard_orphaned_cards("browser", BrowserWindowCard)
    for name, description, handler in (
        ("browser", "打开浏览器，可指定网址", BrowserWindowCard.handle_browser_command),
        ("browser-new", "新建浏览器标签页", BrowserWindowCard.handle_browser_new),
        ("browser-devtools", "打开网页开发者工具", BrowserWindowCard.handle_browser_devtools),
        ("browser-passwords", "管理已保存密码", BrowserWindowCard.handle_browser_passwords),
        ("browser-incognito", "打开隐身窗口", BrowserWindowCard.handle_browser_incognito),
    ):
        registry["ui.slots"]("register", slot="command", entry_id=name, description=description, handler=handler)
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="browser",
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
    _get_dispatcher()
    pool_for(surface="ui").inject(["browser.register"], lambda ready: ready["browser.register"](open_url))
    register = caps_for("mcp.register", surface="ui")
    if register:
        register("browser", mcp_handle, tools=MCP_TOOLS)


def unload_ui(registry):
    from .incognito import close_all_incognito_windows

    close_all_incognito_windows()
