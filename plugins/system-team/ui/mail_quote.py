"""成员之间的来信使用前端公共引用组件，跳转复用成员抽屉的会话选择。"""

import json

from loguru import logger

ACTION = "team-open-session"
KIND = "team_mail"


def _review_body(review):
    """只展示工具及本次参数。折叠时保留简短可辨的工具和目标。"""
    arguments = review["arguments"]
    title = f"`{review['tool']}`"
    path = arguments.get("path")
    if isinstance(path, str) and path:
        title += " · " + path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    lines = [title]
    for key, value in arguments.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        lines.append(f"{key}  {text}")
    if review.get("workdir"):
        lines.append(f"工作目录  {review['workdir']}")
    return "\n".join(lines)


def render_team_mail_quote(data, context=None):
    if not isinstance(data, dict) or not data.get("body"):
        return ""
    from drifox_zero.sdk import render_agent_quote

    label = str(data.get("label") or "团队成员")
    body = str(data["body"])
    # 新邮件用完整 ID，历史邮件只在所属团队内尝试唯一匹配其旧标签。
    keys = ("label", "from_window", "from_run_id", "to_window", "to_run_id")
    route = {key: str(data[key]) for key in keys if data.get(key)}
    cross = route.get("from_run_id") and route.get("to_run_id") and route["from_run_id"] != route["to_run_id"]
    external = data.get("from_agent") == "user" or label.startswith("user@")
    if data.get("id"):
        route["mail_id"] = str(data["id"])
    token = json.dumps(route, ensure_ascii=False, separators=(",", ":"))
    review = data.get("review")
    description = "成员来信"
    if review:
        description = "权限申请"
        body = _review_body(review)
    elif external:
        description = "发起会话"
    elif cross:
        description = "跨团队来信"
    elif task := data.get("team_task_id"):
        # 折叠时预览真实任务或结果，编号留在身份行。普通来信不能靠正文冒充任务回执。
        prefix = f"[团队任务 {task}]\n"
        if body.startswith(prefix):
            body = body.removeprefix(prefix).strip() or body
            if data.get("completion_report"):
                description = f"任务汇报 · {task}"
                body = body.removeprefix("任务已完成，进度 100%。\n").strip() or body
            elif data.get("assignment"):
                description = f"任务指派 · {task}"
            else:
                description = f"团队任务 · {task}"
    # 原始发起会话不是团队成员，已有抽屉返回入口。
    link = not external and (route.get("from_window") or "@" in label)
    identity = str(data.get("event_id") or json.dumps([token, body]))
    return render_agent_quote(
        label=label,
        body=body,
        kind="approval" if review else "team",
        description=description,
        collapsed=bool(review),
        identity="team:" + identity,
        action=ACTION,
        token=token if link else "",
        link_label="成员会话",
        standalone=bool(data.get("standalone")),
    )


def handle_open_session(content, ctx=None):
    """按此次点击的窗口解析能力，组件热重载和切会话后不复用旧宿主。"""
    from drifox_zero.sdk import pool_for

    try:
        route = json.loads(content)
    except ValueError, TypeError:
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
        cross = len(runs) > 1
        if (
            navigate
            and (not cross or route.get("mail_id"))
            and navigate(
                sender,
                label="" if sender else route.get("label", ""),
                run_id=route.get("from_run_id") or route.get("to_run_id", ""),
                **({"mail_id": route["mail_id"]} if route.get("mail_id") else {}),
                expected_session_id=route.get("to_window", ""),
            )
        ):
            return
    except Exception:
        logger.exception("[system-team] 无法定位发件人会话")
    if "ui.notify" in pool:
        pool["ui.notify"]("无法打开成员会话", "发件人的会话已不可用，或旧信中的成员标识不唯一。", kind="warning")


def register_team_mail(slots, available):
    if "message:content" in available:
        slots("register", slot="message:content", entry_id=KIND, render_func=render_team_mail_quote, priority=20)
    if "welcome:action" in available:
        slots("register", slot="welcome:action", entry_id=ACTION, handler=handle_open_session)
