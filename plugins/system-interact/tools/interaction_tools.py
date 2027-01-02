# -*- coding: utf-8 -*-
"""
系统工具插件 — 交互与系统（平台服务）

skill / manage_skill / mcp_manage：
技能库、MCP 客户端是平台能力，
impl 通过 tool_ctx["services"] / tool_ctx["capabilities"] 调用，工具层逻辑在插件内。
"""
import re
from pathlib import Path

from drifox_zero.sdk import ToolResult
from drifox_zero.sdk import make_summarize_from_preview

GROUP_INTERACTION = "交互与技能"
_PAGE = {"type": "integer", "minimum": 1, "description": "list 页码，从 1 开始"}


def _page(value):
    try:
        return max(1, int(value or 1))
    except (ValueError, TypeError, OverflowError):
        return 1


_SKILL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "skill",
        "description": (
            "上下文缺技能正文时加载。/技能名 已注入正文则直接执行，勿重复调用。"
            "问 DriFox 用法加载 drifox-help。偏好技能只是一部分，查本地技能用 manage_skill(action=list)。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": ["string", "array"],
                    "items": {"type": "string", "minLength": 1},
                    "minItems": 1,
                    "description": '技能名（可写 plugin:skill）；多个技能一次传数组，如 ["drifox-help", "diagnose"]。',
                },
                "reference": {
                    "type": "string",
                    "description": "仅 name 为字符串时可用。技能内相对路径，裸文件名也查 references/。读主正文时省略。",
                },
            },
            "required": ["name"],
        },
    },
}


_MAX_SKILL_FILE_BYTES = 256 * 1024


def _skill_reference_hint(workspace: str) -> str:
    """列出技能目录下可读的文件，供模型传错路径时自纠。"""
    base = Path(workspace)
    try:
        files = sorted(
            p.relative_to(base).as_posix()
            for p in base.rglob("*")
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(base).parts)
        )
    except OSError:
        return ""
    if not files:
        return ""
    listed = "、".join(files[:60]) + ("…" if len(files) > 60 else "")
    return f"可用文件（相对技能目录）：{listed}；省略 reference 只返回主正文"


def _with_hint(message: str, hint: str) -> str:
    return f"{message}\n{hint}" if hint else message


def _skill_impl(tool_ctx, **kwargs):
    name = kwargs.get("name")
    names = name if isinstance(name, list) else [name]
    if not names or any(
        not isinstance(n, str) or not n.strip() or "/" in n or "\\" in n or ".." in n.split(":") for n in names
    ):
        return ToolResult(False, error="请提供已安装技能的名称或非空名称数组")
    workdir = (tool_ctx or {}).get("workdir") or None
    reference = kwargs.get("reference")
    if isinstance(name, str):
        return _load_one_skill(name, workdir, reference)
    if reference is not None and (not isinstance(reference, str) or reference.strip()):
        return ToolResult(False, error="批量加载只返回技能正文，读取 reference 请用单个技能名。")

    parts = []
    loaded = False
    for skill in dict.fromkeys(names):
        result = _load_one_skill(skill, workdir)
        if result.success:
            loaded = True
            parts.append(result.content)
        else:
            parts.append(f"Skill failed: {skill}\n\n{result.error}")
    text = "\n\n---\n\n".join(parts)
    return ToolResult(True, content=text) if loaded else ToolResult(False, error=text)


def _load_one_skill(name, workdir, reference=None):
    from drifox_zero.sdk import load_skill

    try:
        success, content, workspace = load_skill(name, project_dir=workdir)
    except (OSError, ValueError, RuntimeError) as exc:
        return ToolResult(False, error=f"无法加载技能 {name}：{exc}")
    if not success:
        return ToolResult(False, error=content)
    index = f"Skill loaded: {name}\n\nSkill workspace: {workspace}\n\n{content}"
    # 可选参数常被模型填成空串，等同未传
    if reference is None or (isinstance(reference, str) and not reference.strip()):
        return ToolResult(True, content=index)
    if not isinstance(reference, str):
        return ToolResult(False, error=_with_hint(
            "reference 需为技能目录内的相对文件路径（如 references/workflow.md）",
            _skill_reference_hint(workspace),
        ))
    relative = Path(reference.strip().replace("\\", "/"))
    base = Path(workspace).resolve()
    try:
        path = (base / relative).resolve()
        if relative.anchor or not path.is_relative_to(base):
            return ToolResult(False, error=_with_hint(
                f"reference 仅支持 {name} 目录内的相对文件路径（如 references/workflow.md、scripts/run.py）",
                _skill_reference_hint(workspace),
            ))
        # 兼容旧写法：只给文件名时按 references/ 查
        if not path.is_file() and relative.parts[0:1] != ("references",):
            alias = (base / "references" / relative).resolve()
            if alias.is_file():
                path = alias
        if path.is_file() and path.stat().st_size > _MAX_SKILL_FILE_BYTES:
            return ToolResult(False, error=(
                f"技能文件超过 {_MAX_SKILL_FILE_BYTES // 1024}KB，未载入：{path}\n"
                "请用 read 工具读取该路径"
            ))
        return ToolResult(True, content=path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RuntimeError) as e:
        return ToolResult(False, error=_with_hint(f"无法读取技能文件 {reference}：{e}", _skill_reference_hint(workspace)))


_MANAGE_SKILL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "manage_skill",
        "description": "查看已安装技能和自建技能指引。list=清单(来源/位置/agent_created，可按 query/source 过滤，每页 16 条)；create/modify/delete 不改文件，只返回路径、SKILL.md 模板与步骤，由你用 write/edit/bash 执行。仅用户目录内 agent_created: true 的自建技能可改可删；删前须用户确认。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "create", "modify", "delete"], "description": "list=清单；create=新建指引；modify=编辑指引；delete=删除指引"},
                "name": {"type": "string", "description": "create/modify/delete 必填：技能名（小写字母/数字/中划线）"},
                "page": _PAGE,
                "query": {"type": "string", "description": "list 可选：按技能名/描述子串过滤（不分大小写），如「visualization」"},
                "source": {"type": "string", "description": "list 可选：按来源过滤（system/user/插件名子串）"},
            },
            "required": ["action"],
        },
    },
}


def _agent_created_check(skill: dict) -> tuple[bool, str]:
    """双校验：技能位于用户数据技能目录 + frontmatter 标记 agent_created: true"""
    from drifox_zero.sdk import get_app_data_dir

    p = Path(skill.get("path", "")).resolve()
    user_base = (get_app_data_dir() / "skills").resolve()
    if user_base not in p.parents:
        return False, f"技能不在用户技能目录（{user_base}）内，系统/用户安装的插件技能受保护"
    md = p / "SKILL.md"
    if not md.exists():
        md = p / "skill.md"
    if not md.exists():
        return False, "SKILL.md 不存在"
    if "agent_created: true" not in md.read_text(encoding="utf-8")[:600]:
        return False, "frontmatter 缺 agent_created: true，受保护不可修改/删除"
    return True, ""


def _skill_inventory(query: str = "", source: str = "", workdir: str = "", page=1) -> str:
    from drifox_zero.sdk import get_app_data_dir, get_local_skills

    skills = get_local_skills(project_dir=workdir or None)
    if not skills:
        return "当前没有任何技能。用 create 动作可创建新技能。"
    user_base = (get_app_data_dir() / "skills").resolve()
    q = (query or "").lower()
    src = (source or "").lower()

    rows = []
    for s in skills:
        p = Path(s.get("path", "")).resolve()
        tag = ""
        if user_base in p.parents:
            md = p / "SKILL.md"
            if md.exists() and "agent_created: true" in md.read_text(encoding="utf-8")[:600]:
                tag = " [agent_created]"
        src_name = s.get("plugin_name") or s.get("source") or ("system" if s.get("is_system") else "user")
        if src and src not in src_name.lower():
            continue
        desc = (s.get("description") or "").strip().replace("\n", " ")
        if q and q not in s["qualified_name"].lower() and q not in desc.lower():
            continue
        rows.append((s, tag, src_name, desc))

    if not rows:
        return f"无匹配技能（query={query!r}, source={source!r}）。清空过滤条件查看全部 {len(skills)} 个。"

    # 无过滤且量大时降为单行精简视图，避免全量输出被截断
    brief = not q and not src and len(rows) > 30
    lines = [f"共 {len(skills)} 个技能，匹配 {len(rows)} 个："]
    start = (page - 1) * 16
    for s, tag, src_name, desc in rows[start:start + 16]:
        if brief:
            lines.append(f"- {s['qualified_name']}{tag}（{src_name}）")
        else:
            lines.append(f"- {s['qualified_name']}{tag}（来源: {src_name}）\n  {desc[:100]}\n  位置: {s['path']}")
    if start + 16 < len(rows):
        lines.append(f"下一页 page={page + 1}")
    if brief:
        lines.append("\n超过 30 个，已显示精简视图；用 query（名称/描述子串）或 source（system/user/插件名）过滤查看详情。")
    lines.append(f"\n仅 [agent_created] 技能可用 modify/delete；create 的新技能放用户技能目录：{user_base}")
    return "\n".join(lines)


def _guide_create(name: str) -> str:
    from drifox_zero.sdk import get_app_data_dir

    if not name or not re.match(r"^[a-z0-9][a-z0-9-]*$", name):
        return "错误：name 必填，技能名须为小写字母/数字/中划线（如 pdf-summary）。"
    base = get_app_data_dir() / "skills"
    target = base / name
    if target.exists():
        return f"错误：{target} 已存在。同名技能请用 modify。"
    return f"""技能创建指引（本工具不写文件，按以下步骤用 write 工具执行）：

目标目录：{target}

第 1 步：创建 {target / "SKILL.md"}，内容模板：
---
name: {name}
description: （必填。一句话说明该技能解决什么问题、何时触发；这是模型路由的依据，务必覆盖用户会说的触发词）
agent_created: true
---

# {name}

（技能正文：工作流步骤、规则约束、示例。详细资料可拆到 references/ 子文件按需加载）

第 2 步：如需校验脚本/评测用例，放同目录 scripts/、evals/ 子目录（可选）
第 3 步：完成后用 manage_skill(action="list") 核验技能已被发现

约束：description 决定技能是否被主动加载，写清触发场景；agent_created: true 是后续 modify/delete 的凭证，勿删。"""


def _guide_modify(name: str) -> str:
    from drifox_zero.sdk import get_skill_by_name

    skill = get_skill_by_name(name or "")
    if not skill:
        return f"错误：技能「{name}」不存在。用 list 动作查看全部技能。"
    ok, reason = _agent_created_check(skill)
    if not ok:
        return f"拒绝：{reason}"
    p = Path(skill["path"])
    return f"""技能编辑指引：

技能目录：{p}
标准结构：SKILL.md（frontmatter: name/description/agent_created）+ 可选 references/、scripts/、evals/

步骤：
1. read {p}\\SKILL.md 查看现状
2. 按需 edit 正文；改动 description 会影响触发倾向，谨慎
3. 保持 frontmatter 的 agent_created: true（删掉将失去后续修改权限）
4. 保存即热生效（技能列表按 mtime 缓存，自动失效）"""


def _guide_delete(name: str) -> str:
    from drifox_zero.sdk import get_skill_by_name

    skill = get_skill_by_name(name or "")
    if not skill:
        return f"错误：技能「{name}」不存在。"
    ok, reason = _agent_created_check(skill)
    if not ok:
        return f"拒绝：{reason}"
    p = Path(skill["path"])
    return f"""技能删除指引：

⚠️ 执行前必须先向用户确认（question 工具或正文询问），获得明确同意后才能继续。

技能目录：{p}
步骤：
1. 获得用户明确确认
2. 用 bash 删除整个目录（含子文件，删除不可逆）
3. 用 manage_skill(action="list") 核验已消失

注意：若技能含用户数据（evals 运行记录等），先提示用户。"""


def _manage_skill_impl(tool_ctx, **kwargs):
    action = (kwargs.get("action") or "list").lower()
    name = kwargs.get("name", "")
    if action == "list":
        wd = (tool_ctx or {}).get("workdir") or ""
        return ToolResult(True, content=_skill_inventory(kwargs.get("query", ""), kwargs.get("source", ""), workdir=wd, page=_page(kwargs.get("page"))))
    if action == "create":
        return ToolResult(True, content=_guide_create(name))
    if action == "modify":
        return ToolResult(True, content=_guide_modify(name))
    if action == "delete":
        return ToolResult(True, content=_guide_delete(name))
    return ToolResult(False, error=f"未知 action: {action}（支持 list/create/modify/delete）")


_MCP_MANAGE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "mcp_manage",
        "description": (
            "MCP 默认 list 查全部状态。已连接用 tool_search。按需服务 enable 后用 tool_search 查定义，再用 tool_execute，"
            "仅本任务临时开启的用完 disable，不自动超时。启动中用 list 复查。已关闭的服务不可启动。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "enable", "disable"],
                },
                "page": _PAGE,
                "name": {
                    "type": "string",
                    "description": "服务器名，list 可按名称过滤，enable/disable 必填",
                },
            },
        },
    },
}

# 与 plugins/tool_backend/toolkit/mcp_tools.py 的 MCPState 常量一致；插件侧用字面量，
# 避免顶层导入主程序内部模块（plugins 加载到 app 重依赖是历史坑）。
_MCP_STATE_CN = {
    "connecting": "启动中",
    "connected": "已连接",
    "failed": "连接失败",
    "auth_expired": "授权失效",
    "disabled": "已关闭",
}


def _mcp_render_list(status: list, page=1) -> str:
    """把 get_status() 的结构渲染成模型可读文本（避免裸 dict 白烧 token）"""
    if not status:
        return (
            "没有任何 MCP 服务器配置。需要新增请让用户在「能力管理 → MCP」中配置。"
        )
    lines = [f"MCP 服务器共 {len(status)} 个："]
    start = (page - 1) * 12
    for item in status[start:start + 12]:
        name = item.get("name", "?")
        if item.get("ephemeral"):
            tag = "临时开启"
        elif item.get("enabled"):
            tag = "常驻开启"
        elif item.get("onDemand"):
            tag = "按需"
        else:
            tag = "关闭"
        state = _MCP_STATE_CN.get(item.get("state", ""), item.get("state", ""))
        tools = item.get("tools") or []
        if tag == "按需" and state == "已关闭":
            state = "待连接"
        # 未连接的按需服务尚无当前工具定义，避免把未知数量误报为零。
        pending = tag == "按需" and not item.get("connected")
        inventory = "连接后可查工具" if pending else f"{len(tools)} 个工具"
        line = f"- {name}（{tag}·{state}，{inventory}）"
        if item.get("busy") or item.get("state") == "connecting":
            line += " → 正在处理，稍后用 list 复查"
        elif item.get("can_recover"):
            line += " → 需要时用 enable 请求恢复一次，等待授权或结果"
        elif item.get("state") == "auth_expired":
            line += " → 授权已失效，需在「能力管理 → MCP」重新授权"
        elif item.get("state") == "failed":
            line += " → 请在「能力管理 → MCP」中检查此服务，确认修复后再重试"
        elif item.get("ephemeral"):
            line += f' → 复用已有连接，仅本任务开启的用完才关闭：action="disable", name="{name}"'
        elif pending:
            line += f' → 可临时开启：action="enable", name="{name}"'
        lines.append(line)
    if start + 12 < len(status):
        lines.append(f"下一页 page={page + 1}")
    lines.append("")
    lines.append("用 tool_search 查询工具定义，按需工具用 tool_execute 调用。")
    return "\n".join(lines)


def _mcp_render_enabled(name: str, schemas: list) -> str:
    """开启只报告连接结果；工具名、描述和参数均由主动查询返回。"""
    inventory = f"有 {len(schemas)} 个可用工具" if schemas else "未发现任何工具"
    return (
        f"MCP 服务器 '{name}' 已临时开启，{inventory}。服务已连接不代表目标应用已就绪。"
        f'用 tool_search(mode="list", group="MCP·{name}") 查目录，'
        f'用完请 mcp_manage(action="disable", name="{name}") 回收。'
    )


def _mcp_manage_impl(tool_ctx, **kwargs):
    service = (tool_ctx or {}).get("services", {}).get("mcp")
    if service is None:
        return ToolResult(False, error="MCP 服务不可用")
    action = (kwargs.get("action") or "list").lower()
    name = (kwargs.get("name") or "").strip()

    if action == "list":
        servers = [
            row for row in service.get_status()
            if row.get("configured", True) or row.get("connected") or row.get("busy") or row.get("state") != "disabled"
        ]
        if name:
            servers = [row for row in servers if name.casefold() in row["name"].casefold()]
            if not servers:
                return ToolResult(True, content="未找到匹配的 MCP 服务。")
        return ToolResult(True, content=_mcp_render_list(servers, _page(kwargs.get("page"))))

    if action not in ("enable", "disable"):
        return ToolResult(False, error=f"未知 action: {action}（支持 list/enable/disable）")
    if not name:
        return ToolResult(False, error=f"action=\"{action}\" 需要提供 name（服务器名）")

    if action == "enable":
        ok, payload = service.enable_ephemeral(name)
        if not ok:
            return ToolResult(False, error=str(payload))
        allowed = tool_ctx.get("allow_deferred")
        schemas = [s for s in payload or [] if not allowed or allowed(s["function"]["name"])]
        return ToolResult(True, content=_mcp_render_enabled(name, schemas))

    ok, error = service.disable_ephemeral(name)
    if not ok:
        return ToolResult(False, error=error)
    return ToolResult(True, content=f"MCP 服务器 '{name}' 的临时连接已关闭。")



# ========== preview 闭包（inline 卡/折叠头自然语言预览，随插件定义） ==========


def _skill_label(name):
    if isinstance(name, list):
        return "、".join(dict.fromkeys(n for n in name if isinstance(n, str)))
    return name


def _preview_skill(tool_args: dict) -> str:
    tool_args = tool_args or {}
    name = _skill_label(tool_args.get("name", ""))
    if not name:
        return "加载技能"
    raw = tool_args.get("reference")
    reference = raw.strip().replace("\\", "/") if isinstance(raw, str) else ""
    return f'加载技能 "{name}" · {reference}' if reference else f'加载技能 "{name}"'


def _preview_manage_skill(tool_args: dict) -> str:
    action = (tool_args or {}).get("action") or "list"
    name = (tool_args or {}).get("name", "")
    cn = {"list": "列出技能", "create": "新建技能", "modify": "编辑技能", "delete": "删除技能"}.get(action, action)
    return f"{cn}: {name}" if name else cn


def _preview_mcp_manage(tool_args: dict) -> str:
    tool_args = tool_args or {}
    action = (tool_args.get("action") or "list").lower()
    name = tool_args.get("name", "")
    cn = {"list": "查看 MCP 服务器", "enable": "临时开启 MCP", "disable": "关闭临时 MCP"}.get(
        action, action
    )
    return f"{cn}: {name}" if name else cn


def _summarize_skill(tool_name, tool_args, tool_content):
    """skill 压缩摘要（从 history_compactor 迁出）"""
    name = _skill_label((tool_args or {}).get("name", "?"))
    content_len = len(tool_content or "")
    return f"[{tool_name}] name={name} ({content_len:,} chars)"


def register(registry):
    registry.register(
        "skill", _SKILL_SCHEMA, impl=_skill_impl,
        danger="safe", icon="技能", cn_name="加载技能",
        group=GROUP_INTERACTION, description="加载一个或多个技能",
        aliases=["Skill"],
        preview=_preview_skill,
        summarize=_summarize_skill,
        metadata={"legacy_services": (), "discovery_intent": "load_skill", "protect": True, "permission_arg": "name", "no_prune": True, "no_offload": True},  # 技能内容完整保留；权限按技能名；结果小且语义完整
    )
    registry.register(
        "manage_skill", _MANAGE_SKILL_SCHEMA, impl=_manage_skill_impl,
        danger="safe", icon="技能", cn_name="管理技能",
        group=GROUP_INTERACTION, description="查询已安装技能、查找本地技能和获取新建、修改、删除自建技能指引",
        aliases=["ListSkills", "listSkills", "ManageSkill", "skillmanage"],
        preview=_preview_manage_skill,
        summarize=make_summarize_from_preview(_preview_manage_skill),
        metadata={"legacy_services": (), "no_offload": True},  # 服务器列表小且结构化，落盘无收益
    )
    registry.register(
        "mcp_manage", _MCP_MANAGE_SCHEMA, impl=_mcp_manage_impl,
        danger="safe", icon="工具", cn_name="管理MCP",
        group=GROUP_INTERACTION, description="查看 MCP 服务器状态、临时连接按需服务、恢复可重试的连接并关闭临时连接",
        aliases=["mcp_list_servers", "McpListServers", "McpManage", "mcp_list"],
        preview=_preview_mcp_manage,
        summarize=make_summarize_from_preview(_preview_mcp_manage),
        metadata={"legacy_services": ("mcp",), "discovery_intent": "manage_mcp", "no_offload": True},  # 服务器列表小且结构化，落盘无收益
    )
