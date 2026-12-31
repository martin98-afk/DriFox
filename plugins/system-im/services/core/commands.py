"""IM 命令只负责选择宿主会话并展示结果，不修改桌面当前窗口。"""

from __future__ import annotations

EXCLUDED_TOOLS = ("subagent_para", "subagent_list", "subagent", "subagent_create", "subagent_thread",
                  "subagent_status", "todowrite")

HELP = """🤖 **DriFox 网关命令**
- /model 查看供应商，/model 1 查看第一家，/model 1 2 切换到它的第二个模型，也可输入名称
- /project 查看项目，/project 名称或编号 在该项目开启新会话
- /agent 查看角色，/agent 名称或编号 切换
- /new 或 /reset 新建会话，/clear 清空当前会话
- /session 查看本聊天的会话，/session #2 或 /session ID 切回历史会话
- /status 查看模型、项目和上下文用量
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


def resolve(pool, manager, route, text):
    """返回 (会话操作, 命令响应)。命令响应为空时交给宿主发送。"""
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower() if parts else ""
    args = parts[1] if len(parts) > 1 else ""
    if cmd == "/help":
        return None, HELP

    open_session = pool["session.background"]
    sid = route.metadata.get("chat_session_id", "")
    saved = route.metadata.get("sessions", {})

    def create(project="默认项目", agent="plan", model=None):
        title = f"[{route.platform}] {route.user_name or route.user_id[:8]}"
        api = open_session(route.session_id, title=title, project=project, agent=agent, model=model)
        manager.bind(route, api["info"]()["session_id"], project)
        return api

    if cmd == "/session" and not args:
        lines = ["📋 **本聊天的会话** · 发送 /session #编号 切换"]
        for i, (key, project) in enumerate(reversed(saved.items()), 1):
            lines.append(f"#{i} `{key[:12]}` {project}" + (" ◀ 当前" if key == sid else ""))
        return None, "\n".join(lines) if saved else "暂无会话。"
    if cmd == "/stop" and not sid:
        return None, "当前没有正在进行的回复。"
    api = None
    if sid:
        try:
            api = open_session(route.session_id, sid)
        except KeyError:
            if cmd not in ("/new", "/reset", "/session"):
                return None, "当前会话已不存在，请使用 /new 新建或 /session 切换。"
    if cmd == "/stop":
        return None, "🛑 已停止当前会话" if api["stop"]() else "当前没有正在进行的回复。"
    if cmd not in {"/session", "/project", "/new", "/reset", "/model", "/agent", "/clear", "/status"}:
        return api or create(), None
    info = api["info"](usage=cmd == "/status") if api else {}
    if cmd in ("/session", "/new", "/reset", "/project") and (info.get("running") or info.get("queued")):
        if cmd != "/project" or args:
            return None, "当前会话正在生成，请等回复结束或先发送 /stop。"
    if cmd == "/session":
        if args.startswith("#"):
            target = _number(args[1:], list(reversed(saved)))
            matches = [target] if target else []
        else:
            matches = [s for s in saved if s.startswith(args)]
        if len(matches) != 1:
            return None, "❌ 请使用 /session 列表中的 #编号 或唯一会话 ID。"
        target = matches[0]
        try:
            target_info = open_session(route.session_id, target)["info"]()
        except KeyError:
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
        return None, "✅ 已清空当前会话。"
    if cmd == "/status":
        usage = info.get("usage")
        status = "生成中" if info["running"] else "空闲"
        lines = [f"📊 **会话状态** `{info['session_id'][:12]}`", f"- 项目 {project}",
                 f"- 模型 {info['model_name'] or '未配置'}", f"- Agent {info['agent']}",
                 f"- {info['message_count']} 条消息，{status}，排队 {info['queued']} 条"]
        if usage:
            lines.append(f"- 上下文 ~{usage['used_tokens']} / {usage['budget_tokens']} tokens（{usage['percent']}%）")
        return None, "\n".join(lines)
    return api, None
