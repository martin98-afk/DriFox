"""Bot 占用同一页签下的两个网页视图。"""

from .controller import Controller

NAME = "system-bot"
_controller = None


def __getattr__(name):
    # 兼容直接访问 ui.api 的调用方。首次导入后由 Python 缓存在本代包上。
    if name == "api":
        from importlib import import_module

        return import_module(".api", __name__)
    raise AttributeError(name)


def controller():
    global _controller
    if _controller is None:
        _controller = Controller()
    return _controller


def register_ui(registry):
    from .webview import Chat, Sidebar

    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id=NAME,
        widget_class=Chat,
        container="full",
        title="Bot",
        metadata={"hide_sidebar": True},
    )
    registry["ui.slots"](
        "register",
        slot="titlebar:list",
        entry_id=NAME,
        label="Bot",
        widget_factory=Sidebar,
        card_id=NAME,
        priority=30,
        metadata={"hide_plugin_bar": True},
    )


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.shutdown()
        _controller.deleteLater()
        _controller = None
