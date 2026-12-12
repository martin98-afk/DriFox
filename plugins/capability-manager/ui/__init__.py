"""能力管理入口。"""


def register_ui(registry):
    from .page import CapabilityPage

    registry.register_floating_card(
        plugin_name="capability-manager",
        card_id="capability-manager",
        title="能力管理",
        widget_class=CapabilityPage,
        container="left",
        metadata={"sidebar_group": "system"},
    )
