"""成员之间的来信使用前端公共引用组件，跳转复用成员抽屉的会话选择。"""

import json

from loguru import logger

ACTION = "team-open-session"
KIND = "team_mail"


def render_team_mail_quote(data, context=None):
    if not isinstance(data, dict) or not data.get("body"):
        return ""
    from drifox_zero.sdk import render_agent_quote

    label = str(data.get("label") or "团队成员")
    body = str(data["body"])
    # 新邮件用完整 ID，历史邮件只在所属团队内尝试唯一匹配其旧标签。
    keys = ("label", "from_window", "from_run_id", "to_window", "to_run_id")
    route = {key: str(data[key]) for key in keys if data.get(key)}
    token = json.dumps(route, ensure_ascii=False, separators=(",", ":"))
    identity = str(data.get("event_id") or json.dumps([token, body]))
    return render_agent_quote(
        label=label,
        body=body,
        kind="team",
        description="成员来信",
        identity="team:" + identity,
        action=ACTION,
        token=token if route.get("from_window") or "@" in label else "",
        link_label="成员会话",
        standalone=bool(data.get("standalone")),
    )


def handle_open_session(content, ctx=None):
    """按此次点击的窗口解析能力，组件热重载和切会话后不复用旧宿主。"""
    from drifox_zero.sdk import pool_for

    try:
        route = json.loads(content)
    except (ValueError, TypeError):
        return
    if not isinstance(route, dict) or not all(isinstance(value, str) for value in route.values()):
        return
    view = (ctx or {}).get("main_widget")
    if view is None:
        return
    pool = pool_for("system-team", surface="ui", host=view)
    if pool is None:
        return
    sender = route.get("from_window", "")
    runs = {route[key] for key in ("from_run_id", "to_run_id") if route.get(key)}
    try:
        navigate = pool["team.member.open"] if "team.member.open" in pool else None
        if navigate and len(runs) <= 1 and navigate(
            sender,
            label="" if sender else route.get("label", ""),
            run_id=next(iter(runs), ""),
            expected_session_id=route.get("to_window", ""),
        ):
            return
    except Exception:
        logger.exception("[system-team] 无法定位发件人会话")
    if "ui.notify" in pool:
        pool["ui.notify"]("无法打开成员会话", "发件人的会话已不可用，或旧信中的成员标识不唯一。", kind="warning")


def register_team_mail(registry):
    registry.register_content_renderer(
        plugin_name="system-team", type_name=KIND, render_func=render_team_mail_quote, priority=20
    )
    registry.register_welcome_action(plugin_name="system-team", action=ACTION, handler=handle_open_session)
