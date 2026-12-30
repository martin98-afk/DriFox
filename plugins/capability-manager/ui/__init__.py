"""能力管理入口。"""


def _create_page(parent=None):
    from .page import CapabilityPage

    return CapabilityPage(parent=parent)


def register_ui(registry):
    registry.register_floating_card(
        plugin_name="capability-manager",
        card_id="capability-manager",
        title="能力管理",
        widget_class=_create_page,
        container="left",
        metadata={"sidebar_group": "system"},
    )
