"""桌面数据契约。大图和完整历史使用更高的单帧上限。"""

from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path

from drifox_zero.duplex import DuplexChannel

from .dependencies import dispatch, results


def Channel(sock, handler, disconnected):
    return DuplexChannel(sock, handler, disconnected, post=dispatch.post, default=_encode, limit=128 * 1024 * 1024)


_RESULT_FIELDS = (
    "success", "content", "error", "diff", "anchors", "echarts", "image_data", "todos", "data", "artifacts", "end_turn"
)


def tool_result(value):
    """原生工具和旧插件可能返回不同类型的回执。只提取公开展示字段。"""
    if isinstance(value, dict):
        return value
    if hasattr(value, "success"):
        return {key: getattr(value, key) for key in _RESULT_FIELDS if hasattr(value, key)}
    return {"success": True, "content": value}


def _encode(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set | frozenset):
        return list(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, results.ToolResult):
        return value.to_dict()
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"不支持传输 {type(value).__name__}")


MODEL_SETTINGS = (
    "llm_model_overrides", "llm_saved_providers", "llm_selected_model", "llm_subagent_default_model",
    "llm_enabled_skills", "llm_primary_agent", "llm_agent_runtime", "llm_visual_preference",
    "llm_desktop_automation_enabled",
)


TEAM_OPERATIONS = frozenset(['pending_permission_count', 'mailbox_path', 'advance_run', 'find_member', 'flush_pending_saves', 'generate_window_id', 'get_leader_window_id', 'get_mailbox_mails', 'get_member_agent_name', 'get_member_busy_status', 'get_member_by_agent', 'get_member_capability', 'get_member_run_id', 'get_member_runtime_status', 'get_member_task_summary', 'get_members', 'get_pending_tasks', 'get_project_for_run_id', 'get_running_tasks', 'get_task_board_snapshot', 'get_team_label', 'get_team_label_by_run', 'get_team_member_snapshot', 'get_team_progress', 'get_team_project', 'get_team_run_id', 'get_team_run_ids', 'get_team_tasks', 'get_team_title_for_run_id', 'get_team_workdir', 'get_template', 'get_template_for_run_id', 'is_team_member', 'join_team', 'leave_team', 'link_origin', 'mark_mail_done', 'mark_mail_pending', 'mark_mail_running', 'origin_runs', 'origin_session', 'read_board_mail_page', 'read_team_mail', 'rebuild_team_members_snapshot', 'resolve_run_id_for_project', 'retry_assignment_notifications', 'send_task', 'set_active_window_ids', 'set_leader_window_id', 'set_member_runtime_status', 'set_project_for_run_id', 'set_team_project', 'set_team_title_for_run_id', 'set_team_workdir', 'set_template_for_run_id', 'start_team_run', 'update_member_team'])
