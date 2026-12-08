"""更改栏、回复卡差异菜单与卡片事件订阅。"""

from app.plugins.sdk import caps_for

from .card_diff import open_card_diff
from .changes_panel import FileChangesPanel
from .controller import ChangesController

_PLUGIN = "system-file-changes"
_controller = None


def register_ui(registry):
    global _controller
    registry.register_card_inline_panel(
        plugin_name=_PLUGIN, panel_id="file-changes", widget_class=FileChangesPanel, order=30, title="更改", icon="差异对比"
    )
    registry.register_context_menu_action(
        _PLUGIN,
        "view-changes",
        "message_card",
        "查看差异",
        open_card_diff,
        enabled_func=lambda ctx: getattr(ctx.get("card"), "role", None) == "assistant",
    )
    _controller = ChangesController()
    events = caps_for("ui.events", plugin=_PLUGIN, surface="ui")()
    for event in ("assistant_card.restored", "assistant_card.tool_result"):
        events["subscribe"](event, _controller.on_card)
    _controller.restore_open_cards()


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.close()
        _controller = None
