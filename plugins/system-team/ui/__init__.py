"""团队界面按需挂载，普通会话不预建成员控件。"""


def _factory(host):
    from .drawer import TeamDrawers

    return TeamDrawers(host)


def register_ui(registry):
    registry.register_slot_entry("drawer:composer", "system-team", "system-team", payload=_factory)
