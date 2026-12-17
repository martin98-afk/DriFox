"""仅在当前会话所属团队中展示任务板。"""

from .board import TeamBoard


def register_ui(registry):
    registry.register_workspace_page(
        plugin_name="team-board",
        page_id="team-board",
        title="团队",
        widget_class=TeamBoard,
        metadata={"primary_entry": "titlebar", "hide_sidebar": True, "team_only": True, "team_drawer": "看板"},
    )
