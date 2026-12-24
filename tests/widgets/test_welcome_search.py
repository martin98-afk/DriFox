"""欢迎页会话搜索的相关性和排序。"""

from types import SimpleNamespace
from unittest.mock import Mock


def test_title_hits_survive_project_matches_in_both_orders():
    from app.main_widget import OpenAIChatToolWindow

    rows = [{"title": str(i), "message_count": 100, "project": "测试项目"} for i in range(12)]
    rows.extend(
        [
            {"title": "预览", "preview": "项目", "message_count": 40},
            {"title": "排查项目", "message_count": 12},
            {"title": "项目里程碑", "message_count": 1},
            {"title": "项目复盘", "message_count": 5},
            {"title": "项目", "message_count": 2},
            {"title": "项目", "team_run_id": "team", "message_count": 200},
        ]
    )
    card = Mock()
    window = SimpleNamespace(_window_id="w", _welcome_card_cache={"w": card}, _welcome_history_list=lambda: rows)
    OpenAIChatToolWindow._search_welcome_sessions(window, " 项目 ")
    recent, active = card.refresh_welcome_data.call_args.args
    assert [row["title"] for row in recent[:5]] == ["项目", "项目里程碑", "项目复盘", "排查项目", "预览"]
    assert [row["title"] for row in active[:5]] == ["项目", "项目复盘", "项目里程碑", "排查项目", "预览"]
    assert len(recent) == len(active) == 7
