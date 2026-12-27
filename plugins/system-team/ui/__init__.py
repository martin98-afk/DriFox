"""团队界面按需挂载，普通会话不预建成员控件。"""


_dialogs = set()


def unload_ui(registry):
    from PyQt5 import sip

    for dialog in tuple(_dialogs):
        _dialogs.discard(dialog)
        if not sip.isdeleted(dialog):
            dialog.reject()


def _factory(host):
    from .drawer import TeamDrawers

    return TeamDrawers(host)


def _open_team(context):
    from .collaboration import open_team

    open_team(context, _dialogs)


def register_ui(registry):
    from pathlib import Path

    from .mail_quote import register_team_mail

    register_team_mail(registry)
    icons = Path(__file__).resolve().parents[1]
    registry.register_input_button(
        plugin_name="system-team",
        button_id="team-collaboration",
        icon_path=str(icons / "icon_dark.svg"),
        icon_light_path=str(icons / "icon.svg"),
        tooltip="智能体团队 · 选择团队并进入队长会话",
        metadata={"inline_label": "团队", "recipient_label": "离开团队"},
        position="start",
        on_click=_open_team,
    )
    registry.register_slot_entry("drawer:composer", "system-team", "system-team", payload=_factory)
