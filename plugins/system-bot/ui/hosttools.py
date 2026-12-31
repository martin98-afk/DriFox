"""Bot 的工具展示和技能授权。"""

from drifox_zero.sdk import use

from . import skills

scoped = use("service.tool_service:scoped")


def available(session):
    return scoped.available(session)


def options(bot, room_id=None):
    enabled = bot.get("hostTools")
    return [
        dict(
            name=name,
            label=entry.display_cn_name,
            group=entry.display_group,
            description=entry.description,
            enabled=enabled is None or name in enabled,
        )
        for name, (_, entry) in available(f"bot-{room_id or bot['id']}-{bot['id']}").items()
    ]
