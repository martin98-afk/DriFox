"""IM 命令只负责选择宿主会话并展示结果，不修改桌面当前窗口。"""

from __future__ import annotations

from datetime import datetime

from .attachments import split_reply
from .receipts import digest

EXCLUDED_TOOLS = ("subagent_para", "subagent_list", "subagent", "subagent_create", "subagent_thread",
                  "subagent_status", "todowrite")

HELP = """🤖 **DriFox 网关命令**
- /model 查看供应商，/model 1 查看第一家，/model 1 2 切换到它的第二个模型，也可输入名称
- /project 查看项目，/project 名称或编号 在该项目开启新会话
- /agent 查看角色，/agent 名称或编号 切换
- /new 或 /reset 新建会话，/clear 清空当前会话
- /session 查看本聊天的会话，/session #2 或 /session ID 切回历史会话
- /status 查看模型、项目、上下文用量与投递情况
- 私聊发送 /last 查看最近的完整回答，/pending 查看待确认正文，/resend 编号 补发正文
- /stop 停止当前会话及其排队消息
- /help 查看帮助"""

GUIDANCE = """你正在通过即时通讯平台回复。请简洁作答。需要确认时使用 question，每次最多两题。
不要使用子智能体或待办工具。交付真实存在的本地文件时，用 Markdown 绝对路径链接，
例如 ![图片](/path/image.png) 或 [报告](/path/report.pdf)，平台会转为附件。"""


def _number(text, items):
    """拒绝越界和过长编号，避免负数索引或超长整数转换。"""
    if text.isdecimal() and len(text) <= 8 and 1 <= int(text) <= len(items):
        return items[int(text) - 1]
    return None


def _model(pool, configure, info, args):
    providers = [p for p in pool["provider.list"]() if p["capability_type"] == "chat"]
    if not providers:
        return "请先在桌面端添加对话模型供应商。"
    if not args:
        lines = ["📋 **可用模型**", "当前模型 " + (info["model_name"] or "未配置")]
        for index, p in enumerate(providers, 1):
            current = " ◀ 当前供应商" if p["id"] == info["config_id"] else ""
            lines.append(f"{index}. `{p['display_name']}` ({p['id']}){current}")
        lines.append("发送 /model 1 查看第一家供应商的模型。")
        return "\n".join(lines)

    # 配置显示名可能含空格，优先使用完整名称最长匹配。
    matches = []
    for p in providers:
        for name in {p["id"], p["display_name"], p["provider_name"]}:
            if name and (args.lower() + " ").startswith(name.lower() + " "):
                matches.append((len(name), p, args[len(name):].strip()))
    if not matches:
        key, *rest = args.split(maxsplit=1)
        model = rest[0] if rest else ""
        if key.isdecimal():
            provider = _number(key, providers)
            if provider:
                matches = [(0, provider, model)]
        else:
            matches = [
                (0, p, model) for p in providers
                if any(key.lower() in p[k].lower() for k in ("id", "display_name", "provider_name"))
            ]
    if not matches:
        return "❌ 未找到供应商，请发送 /model 查看列表。"
    best = max(item[0] for item in matches)
    choices = [(p, m) for size, p, m in matches if size == best]
    if len(choices) != 1:
        return "匹配到多个供应商，请使用配置 ID。"
    provider, name = choices[0]
    cid = provider["id"]
    models = [m["name"] for m in pool["model.enumerate"](cid)]
    if name not in models and name.isdecimal():
        if not models:
            return "暂无模型列表，请输入完整模型名称。"
        name = _number(name, models) or name
    if not name or (models and name not in models):
        hint = "❌ 未找到该模型。\n" if name else ""
        if not models:
            return f"暂无模型列表，请发送 /model {cid} 模型名称。"
        lines = [hint + f"📋 **{provider['display_name']}** 可选模型"]
        lines.extend(f"{i}. `{m}`" for i, m in enumerate(models, 1))
        lines.append(f"发送 /model {providers.index(provider) + 1} 1 切换到第一个模型。")
        return "\n".join(lines)
    configure(model={"config_id": cid, "model_name": name, "provider_name": provider["provider_name"]})
    return f"✅ 已切换到 **{provider['display_name']}** 的模型: `{name}`"


def _agent(pool, configure, info, args):
    agents = list(pool["agent.read"].list_primary_agents())
    if not args:
        return "\n".join(["📋 **可用 Agent** · 发送 /agent 编号切换", *[
            f"{i}. **{a.name}**{' ◀ 当前' if a.name == info['agent'] else ''} {a.description}" for i, a in enumerate(agents, 1)
        ]])
    names = [a.name for a in agents]
    if args not in names:
        args = _number(args, names)
    if not args:
        return "❌ 未找到该 Agent，请发送 /agent 查看列表。"
    configure(agent=args)
    return f"✅ 当前会话已切换到 Agent `{args}`"


def _delivery_status(store, route_id, sid, busy):
    latest = store.latest(route_id, sid)
    if not latest:
        return []
    status = {
        "processing": "处理中" if busy else "执行中断或结果未知，请核对桌面记录后再操作",
        "timeout": "模型请求超时，未生成最终回复",
        "execution_failed": "会话执行失败，未生成最终回复",
        "stopped": "已停止",
        "attachments": "只生成了附件",
        "empty": "未生成有效正文",
        "sending": "正文投递中或回执未知",
        "failed": "正文投递失败",
        "sent": "正文已提交平台",
        "question": "等待回答",
        "interrupted": "执行中断，请先核对桌面记录",
        "unknown": "平台未确认，可能已收到，请先核对再补发",
    }
    when = datetime.fromtimestamp(latest["created"]).strftime("%m-%d %H:%M")
    lines = [f"- 最近请求 {when} · {status.get(latest['state'], '结果未知')}"]
    if latest["detail"] == "partial":
        lines.append("- 部分正文已提交，补发会重复已收到的部分。")
    if latest["attachments"]:
        lines.append(f"- 附件已确认 {latest['attachments']}。")
    pending = store.pending(route_id, sid)
    if pending:
        lines.append(f"- {len(pending)} 条正文待确认，发送 /pending 查看。")
    return lines


def _recover(manager, route, api, cmd, args, receipt):
    if route.chat_type != "dm":
        return "为保护历史消息，请在私聊中使用此功能。"
    if not api:
        return "暂无当前会话，请用 /session 选择。"
    if "final_text" not in api:
        return "请重启 DriFox 以启用历史回复查询。"
    sid = route.metadata["chat_session_id"]
    target = None
    if cmd != "/last":
        rows = manager.receipts.pending(route.session_id, sid)
        if not rows:
            return "当前会话没有待确认的正文。"
        if cmd == "/pending":
            lines = [f"近 7 天有 {len(rows)} 条正文待确认，按时间倒序最多显示 10 条。"]
            for row in rows[:10]:
                when = datetime.fromtimestamp(row["created"]).strftime("%m-%d %H:%M")
                state = "投递失败" if row["state"] == "failed" else "投递中或回执未知"
                if row["state"] == "unknown":
                    state = "平台未确认，可能已收到"
                if row["detail"] == "partial":
                    state = "部分已提交，补发会重复已收到的部分"
                lines.append(f"{when} {state} · /resend {row['id'][:10]}")
            lines.append("请先核对是否已收到。补发只发送文字，不会重新执行任务。")
            return "\n".join(lines)
        matches = [r for r in rows if not args or r["id"][:10] == args]
        if len(matches) != 1 or receipt is None:
            return "请用 /pending 查看编号，再发送 /resend 编号。"
        target = matches[0]
    original = api["final_text"](target["original"] if target else "")
    if not original:
        return "原文已不可用，无法补发。" if target else "当前会话暂无完整回答。"
    text, _, _ = split_reply(original)
    if not text:
        return "这条回复只有附件，请在桌面会话查看。"
    if target:
        if digest(text) != target["body"]:
            return "正文或附件已变化，请在桌面会话核对。"
        if not receipt.claim(route.session_id, sid, target["id"]):
            return "这条回复正在投递或已提交。若仍未收到，请在两分钟后使用 /pending 核对。"
    return text


def resolve(pool, manager, route, text, *, receipt=None):
    """返回 (会话操作, 命令响应)。命令响应为空时交给宿主发送。"""
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower() if parts else ""
    args = parts[1] if len(parts) > 1 else ""
    if cmd == "/help":
        return None, HELP

    open_session = pool["session.background"]
    sid = route.metadata.get("chat_session_id", "")
    saved = route.metadata.get("sessions", {})

    def create(project="默认项目", agent="plan", model=None, *, initial_receipt=None):
        title = f"[{route.platform}] {route.user_name or route.user_id[:8]}"
        api = open_session(route.session_id, title=title, project=project, agent=agent, model=model)
        manager.bind(route, api["info"]()["session_id"], project, receipt=initial_receipt)
        return api

    headers = {}
    if cmd == "/session" and saved:
        headers = open_session(route.session_id, inspect_ids=list(saved))
        manager.reconcile(route, headers)
        sid = route.metadata.get("chat_session_id", "")
    if cmd == "/session" and not args:
        lines = ["📋 **本聊天的会话** · 发送 /session #编号 切换"]
        for i, key in enumerate(reversed(saved), 1):
            if key not in headers:
                continue
            title = " ".join(headers[key]["title"].split())[:48]
            project = headers[key]["project"]
            lines.append(f"#{i} `{key[:12]}` {project} · {title}" + (" ◀ 当前" if key == sid else ""))
        if len(headers) < len(saved):
            lines.append("已隐藏归档或不可用的会话。可用 /new 新建，或在桌面恢复后再切换。")
        return None, "\n".join(lines) if saved else "暂无会话。"
    if cmd == "/stop" and not sid:
        return None, "当前没有正在进行的回复。"
    api = None
    if sid:
        try:
            api = open_session(route.session_id, sid)
        except KeyError, PermissionError:
            manager.reconcile(route, {})
            sid = ""
    if not sid and saved and cmd not in ("/new", "/reset", "/project", "/session", "/agent", "/model"):
        return None, "当前会话已归档或不可用，请使用 /new 新建或 /session 切换。"
    if cmd in ("/last", "/pending", "/resend"):
        return None, _recover(manager, route, api, cmd, args, receipt)
    if cmd == "/stop":
        return None, "🛑 已停止当前会话" if api["stop"]() else "当前没有正在进行的回复。"
    if cmd not in {"/session", "/project", "/new", "/reset", "/model", "/agent", "/clear", "/status"}:
        return api or create(initial_receipt=receipt), None
    info = api["info"](usage=cmd == "/status") if api else {}
    if cmd in ("/session", "/new", "/reset", "/project") and (info.get("running") or info.get("queued")):
        if cmd != "/project" or args:
            return None, "当前会话正在生成，请等回复结束或先发送 /stop。"
    if cmd == "/session":
        if args.startswith("#"):
            target = _number(args[1:], list(reversed(saved)))
            matches = [target] if target in headers else []
        else:
            matches = [s for s in headers if s.startswith(args)]
        if len(matches) != 1:
            return None, "❌ 请使用 /session 列表中的 #编号 或唯一会话 ID。"
        target = matches[0]
        try:
            target_info = open_session(route.session_id, target)["info"]()
        except KeyError, PermissionError:
            return None, "❌ 该历史会话已不存在。"
        manager.bind(route, target, target_info["project"])
        return None, f"✅ 已切换到 {target_info['project']} 会话 `{target[:12]}`"

    project = info.get("project", "默认项目")
    if cmd == "/project":
        projects = list(dict.fromkeys(["默认项目", *pool["project.read"]["list"]()]))
        if not args:
            return None, "\n".join(["📁 **可用项目**", *[
                f"{i}. {p}" + (" ◀ 当前" if p == project else "") for i, p in enumerate(projects, 1)
            ]])
        if args not in projects:
            args = _number(args, projects) or args
        if args not in projects:
            return None, "❌ 项目不存在，请发送 /project 查看列表。"
        if args == project and api:
            return None, f"当前项目为 {project}。"
        project = args
    if cmd in ("/project", "/new", "/reset"):
        create(project, info.get("agent", "plan"), info.get("model"))
        return None, f"✅ 已在项目 `{project}` 开启新会话。"

    # 查看列表或输入无效编号时不写空历史。只有确认切换后才需要可配置的会话。
    def configure(**changes):
        (api or create())["configure"](**changes)

    if not api:
        info = {"agent": "plan"}
        if cmd == "/clear":
            return None, "暂无会话。"
        if cmd == "/status" or (cmd == "/model" and not args):
            info.update(open_session(route.session_id, defaults_only=True))
        if cmd == "/status":
            return None, (
                f"📊 **会话状态** · 暂无会话\n- 项目 {project}\n"
                f"- 模型 {info['model_name'] or '未配置'}\n- Agent {info['agent']}"
            )
    if cmd == "/model":
        return None, _model(pool, configure, info, args)
    if cmd == "/agent":
        return None, _agent(pool, configure, info, args)
    if cmd == "/clear":
        api["configure"](clear=True)
        manager.receipts.clear(route.session_id, sid)
        return None, "✅ 已清空当前会话。"
    if cmd == "/status":
        usage = info.get("usage")
        status = "生成中" if info["running"] else "空闲"
        lines = [f"📊 **会话状态** `{info['session_id'][:12]}`", f"- 项目 {project}",
                 f"- 模型 {info['model_name'] or '未配置'}", f"- Agent {info['agent']}",
                 f"- {info['message_count']} 条消息，{status}，排队 {info['queued']} 条"]
        if route.chat_type == "dm":
            lines.extend(_delivery_status(manager.receipts, route.session_id, sid, info["running"] or info["queued"]))
        if usage:
            lines.append(f"- 上下文 ~{usage['used_tokens']} / {usage['budget_tokens']} tokens（{usage['percent']}%）")
        return None, "\n".join(lines)
    return api, None
