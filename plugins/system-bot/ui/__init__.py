"""Bot 占用同一页签下的两个网页视图。"""

from .controller import Controller

NAME = "system-bot"
_controller = None


def controller():
    global _controller
    if _controller is None:
        _controller = Controller()
    return _controller


def register_ui(registry):
    from .webview import Chat, Sidebar

    registry.register_floating_card(NAME, NAME, Chat, "full", title="Bot", metadata={"hide_sidebar": True})
    registry.register_titlebar_list(
        NAME, NAME, "Bot", Sidebar, card_id=NAME, priority=30, metadata={"hide_plugin_bar": True}
    )


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.shutdown()
        _controller.deleteLater()
        _controller = None
