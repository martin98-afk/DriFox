"""按需公开契约成员，保留实例和注册表的所有权。"""


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("rules", "..rules", "bind_checker", "resolve_session", "PermissionResolver", "resolve_denied_tools")
    publish_module(
        "approval_review",
        "..review",
        "APPROVAL_REVIEW_TIMEOUT_SEC",
        "ApprovalReviewTask",
        "classify_permission_source",
        "grade_permission_risk",
        "build_permission_impact",
    )
    publish_module("approval_api", "..review", "SessionApproval")
    publish_module("broker_api", "..interaction.broker", "ApprovalBroker")
    publish_module(
        "session_interaction_api",
        "..interaction.session",
        "SessionInteraction",
        internal_build_deny_message="_build_deny_message",
    )
