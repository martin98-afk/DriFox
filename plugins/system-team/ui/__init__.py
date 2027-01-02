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

    from drifox_zero.sdk import caps_for
    from .mail_quote import register_team_mail

    # 关闭入口不影响历史来信的渲染和定位。订阅随本代 UI 卸载自动解除。
    slots = registry["ui.slots"]
    available = {row["id"] for row in slots("list")}
    register_team_mail(slots, available)

    def on_config_changed(payload):
        if payload.get("plugin_name") == "system-team" and payload.get("key") == "enabled":
            control = caps_for("plugin.control", plugin="system-team", surface="ui")
            if control:
                control()["reload"]("system-team")

    events = caps_for("ui.events", plugin="system-team", surface="ui")
    if events:
        events()["subscribe"]("plugin.config.changed", on_config_changed)
    read = caps_for("plugin.config.read", plugin="system-team", surface="ui")
    if not read or read("enabled", False) is not True:
        return

    if not {"toolbar:input", "drawer:composer"} <= available:
        return
    icons = Path(__file__).resolve().parents[1]
    slots(
        "register",
        slot="toolbar:input",
        entry_id="team-collaboration",
        icon_path=str(icons / "icon_dark.svg"),
        icon_light_path=str(icons / "icon.svg"),
        tooltip="智能体团队 · 选择团队并进入队长会话",
        metadata={"inline_label": "团队", "recipient_label": "离开团队", "feature_id": "team.members", "frontend": "pyqt5"},
        position="start",
        on_click=_open_team,
    )
    slots("register", slot="drawer:composer", entry_id="system-team", payload=_factory,
          metadata={"feature_id": "team.members", "frontend": "pyqt5"})
