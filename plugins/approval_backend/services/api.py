"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _approval_review():
    from .. import review as approval

    return exports(
        approval,
        "APPROVAL_REVIEW_TIMEOUT_SEC",
        "ApprovalReviewTask",
        "classify_permission_source",
        "grade_permission_risk",
        "build_permission_impact",
    )


def _approval_api():
    from .. import review

    return exports(review, "SessionApproval")


def _broker_api():
    from ..interaction import broker

    return exports(broker, "ApprovalBroker")


def _session_interaction_api():
    from ..interaction import session

    return exports(
        session,
        "SessionInteraction",
        internal_build_deny_message="_build_deny_message",
    )


def _rules():
    from .. import rules

    return exports(rules, "bind_checker", "resolve_session", "PermissionResolver", "resolve_denied_tools")


def register(services):
    services.interface("rules", _rules)
    services.interface("approval_review", _approval_review)
    services.interface("approval_api", _approval_api)
    services.interface("broker_api", _broker_api)
    services.interface("session_interaction_api", _session_interaction_api)
