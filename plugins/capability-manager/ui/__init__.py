"""能力管理入口。"""


def register_ui(registry):
    from .feedback import can_rate, open_feedback
    from .page import CapabilityPage

    registry.register_floating_card(
        plugin_name="capability-manager",
        card_id="capability-manager",
        title="能力管理",
        widget_class=CapabilityPage,
        container="left",
        metadata={"sidebar_group": "system"},
    )

    registry.register_context_menu_action(
        "capability-manager", "result-feedback", "message_card", "评价任务结果…", open_feedback, enabled_func=can_rate
    )
