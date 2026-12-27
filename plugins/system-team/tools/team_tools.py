# -*- coding: utf-8 -*-
"""系统工具插件 — 团队协作工具（自包含实现）

team_*：经 team.read / team.send / team.manage 能力调用主程序 TeamManager，
窗口团队上下文从 tool_ctx["team_window_id"]/["team_agent_name"] 获取。

#4（一句话组队）：team_manage 单工具 + action 分发（list/create/add/remove/leave），
team_only=False → 非团队窗口可发起组队；权限按 action 在 impl 内分层。
create 不再把调用窗口入队：leader 与成员全部新开窗，调用窗口保持非团队成员，
可直接用 team_send_message 给成员派任务（非成员发送标识为 user）。

🚪 外部消息统一经 leader（用户定案）：非成员窗口的任何消息不得直投内部成员——
单发成员改投 leader 转交；单发 leader 本身直投（leader 即外部入口）；群发整体
打包一封改投 leader 分发；团队未登记 leader 时回退直投并提示。团队内部成员间
自由交流不受限。

子智能体工具（subagent_para / subagent_status + 结果注入器）已迁
``plugins/system-subagent/tools/subagent_tools.py``。
"""

import json
from typing import Any, Dict, List, Optional

from drifox_zero.sdk import ToolResult, use
from loguru import logger

action_queue = use("service.conversation_engine:action_queue")

GROUP_TEAM = "团队协作"


def _member_label(agent_name, window_id) -> str:
    """成员对外展示标识：长会话 ID 只展示后 4 位（如 plan@a453）。"""
    from drifox_zero.sdk import member_label

    return member_label(agent_name, window_id)


def _ident_matches(member: dict, ident: str) -> bool:
    """成员目标匹配：角色名 / 角色@完整ID / 角色@短后缀。"""
    from drifox_zero.sdk import member_ident_matches

    return member_ident_matches(member, ident)


# ============================================================
# 团队服务（内联实现：TeamManager 为主程序平台能力，插件 import 调用）
# ============================================================

_STATUS_LABELS = {
    "busy": "🟡 执行任务中",
    "idle": "🟢 空闲",
    "running": "🟡 执行任务中",
    "pending": "⏳ 等待处理",
}


def _get_team_manager():
    """团队只读面（成员表 / 模板 / 运行状态）。"""
    from drifox_zero.sdk import caps_for

    team = caps_for("team.read")
    return team() if team is not None else None


def _get_team_sender():
    """团队写面（仅派发任务邮件）。"""
    from drifox_zero.sdk import caps_for

    sender = caps_for("team.send")
    return sender() if sender is not None else None


def _get_team_manage():
    """团队管理面（建团/入退队/移除成员/群发）。"""
    from drifox_zero.sdk import caps_for

    manage = caps_for("team.manage")
    return manage() if manage is not None else None


def _resolve_window_id(tool_ctx) -> str:
    """解析调用窗口 ID（已入队窗口走 tool_ctx；降级链经 team.spawn.sync_caller_context）。"""
    return str(tool_ctx.get("team_window_id", "") or "")


def _spawn_facade() -> Optional[dict]:
    """取 team.spawn 能力面（pool 值即 provider 返回的 dict，非 api 闭包，勿再调用）。"""
    try:
        from drifox_zero.sdk import caps_for

        sp = caps_for("team.spawn")
    except Exception:
        return None
    if sp is None:
        return None
    facade = sp
    return facade if isinstance(facade, dict) else None


def _format_capability(cap: dict) -> str:
    """格式化能力摘要：如 `写✓/编✓/bash✓ | 标签: implement`。"""
    mark = lambda ok: "✓" if ok else "✗"
    parts = [
        f"写{mark(bool(cap.get('can_write')))}",
        f"bash{mark(bool(cap.get('can_bash')))}",
        # T16：团队成员恒具团队工具 → 恒 ✓（不读 can_team，防御老快照）
        "团队✓",
    ]
    tags = cap.get("task_tags") or []
    if tags:
        parts.append("标签: " + ",".join(tags))
    return " / ".join(parts)


def _team_list_members(tool_ctx) -> ToolResult:
    """列出团队所有成员（🛡️ M1：按 run 分组，单团队/多团队自适应）。

    - 单团队（无 run_id 成员 / 仅 1 个 run）：输出本团队明细，无其他团队段
    - 多团队并存：本团队明细 + 「其他团队 (N 个):」概要 + 跨团队沟通提示
    """
    window_id = tool_ctx.get("team_window_id", "")
    agent_name = tool_ctx.get("team_agent_name", "")
    if not window_id:
        return ToolResult(False, error="当前不在团队上下文中，请先执行 /team --join=<agent> 加入团队")

    tm = _get_team_manager()
    members = tm.get_members()
    if not members:
        return ToolResult(
            True,
            content='当前没有团队成员。用 team_manage(action="create", team_name=..., team_role=...) 创建团队，或 /team --join=<agent> 加入。',
        )

    # 🛡️ M1 防御性调用：旧测试用 _FakeTM mock 可能不实现新增方法，
    # getattr fallback 让老测试零改动仍工作。
    def _safe_team_label() -> str:
        getter = getattr(tm, "get_team_label", None)
        if callable(getter):
            try:
                return getter() or "default"
            except Exception:
                return "default"
        return "default"

    def _safe_team_label_by_run(rid: str) -> str:
        getter = getattr(tm, "get_team_label_by_run", None)
        if callable(getter) and rid:
            try:
                return getter(rid) or rid
            except Exception:
                return rid
        return rid

    role_descs = {}
    try:
        # 🛡️ M1'：按本窗口所属 run_id 读专属模板槽（templates_by_run_id），
        # 防多团队并存时顶层 template 单槽互相覆盖；getattr 回退保证
        # 老测试 mock 未实现新方法时零改动仍工作（与 _safe_team_label 同模式）。
        run_id = ""
        _run_getter = getattr(tm, "get_member_run_id", None)
        if callable(_run_getter) and window_id:
            run_id = _run_getter(window_id) or ""
        _tpl_getter = getattr(tm, "get_template_for_run_id", None)
        if callable(_tpl_getter) and run_id:
            template = _tpl_getter(run_id)
        else:
            template = tm.get_template()
        for item in (template or {}).get("agents") or []:
            if isinstance(item, dict) and item.get("agent_name"):
                desc = str(item.get("description") or "").strip()
                if desc:
                    role_descs[item["agent_name"]] = desc
    except Exception:
        role_descs = {}

    # 🛡️ M1：按 run_id 分组——当前窗口所属 run 视为「本团队」，其他 run
    # 折叠到「其他团队」概要；无 run_id 老成员并入「本团队」（向后兼容）。
    from collections import OrderedDict

    by_run: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    legacy_members: list = []
    for m in members:
        rid = m.get("run_id", "") or ""
        if rid:
            slot = by_run.get(rid)
            if slot is None:
                slot = {"label": (m.get("team_label") or ""), "members": []}
                by_run[rid] = slot
            elif not slot["label"] and m.get("team_label"):
                slot["label"] = m["team_label"]
            slot["members"].append(m)
        else:
            legacy_members.append(m)

    # 当前窗口所属 run（决定「本团队」边界）
    my_run_id = ""
    _is_member_view = False
    for m in members:
        if m["window_id"] == window_id:
            my_run_id = m.get("run_id", "") or ""
            _is_member_view = True
            break

    # 🛡️ M1（S1 review 修复）：多团队判定——
    #   - 系统存在任何 run_id 成员 → 多团队
    #     ├─ 当前窗口有 run_id：本团队 = 该 run 成员 ∪ legacy；其他团队 = 其他 run
    #     └─ 当前窗口无 run_id：本团队 = 所有无归属成员（含自己）；其他团队 = 所有 run
    #   - 系统无任何 run_id（纯 legacy） → 单团队，全部视为本团队（向后兼容）
    # 🆕 非成员只读视角（外部窗口查看团队）：不做团队边界切分，全部成员
    # 按单团队展示（否则会全落进「其他团队」段，读起来像别人的团队）。
    multi_team = bool(by_run) and _is_member_view

    if multi_team:
        if my_run_id:
            # 当前窗口有 run：本团队 = 该 run 的成员 ∪ legacy 成员
            my_slot = by_run.get(my_run_id, {"label": "", "members": []})
            my_members = list(my_slot["members"]) + list(legacy_members)
            my_label = my_slot.get("label") or _safe_team_label_by_run(my_run_id) or _safe_team_label()
            other_teams = [(rid, info) for rid, info in by_run.items() if rid != my_run_id]
        else:
            # 🛡️ S1（review 建议修）：当前窗口无 run_id 但系统存在 run 团队 →
            # 本团队折叠为「未归属」组（所有无 run_id 成员），有 run_id 的成员
            # 按 label 折叠进「其他团队」概要——避免误判为单团队把所有人混在一起。
            my_members = list(legacy_members)
            my_label = "未归属"
            other_teams = list(by_run.items())
    else:
        if not _is_member_view and by_run:
            # 🆕 非成员只读视角（多团队常态）：按团队分段并列展示，
            # 每段用各自 team_label 命名，不再混排成单个 default 组。
            my_members = []
            my_label = ""
            other_teams = list(by_run.items())
            if legacy_members:
                my_members = list(legacy_members)
                my_label = "未归属"
        else:
            # 单团队（含 legacy 兼容）：全部视为本团队
            my_members = list(members)
            my_label = _safe_team_label()
            other_teams = []

    def _render_member(m: dict) -> str:
        suffix = ""
        if m["window_id"] == window_id and m["agent_name"] == agent_name:
            suffix = " ← 你"
        summary = tm.get_member_task_summary(m["window_id"])
        status_label = _STATUS_LABELS.get(summary["status"], "🟢 空闲")
        running_count = int(summary.get("running_count", 0) or 0)
        queued_count = int(summary.get("queued_count", 0) or 0)
        if running_count or queued_count:
            status_label += f"（运行 {running_count}，排队 {queued_count}）"
        if summary["subject"]:
            status_label += f" 「{summary['subject'][:40]}」"
        # 🛡️ M1：行格式「agent_name: agent_name@window_id」便于按角色扫读；
        # 同时保留 @window_id 以满足现有按 window_id 标识成员的调用方式。
        line = f"  - {m['agent_name']}: {_member_label(m['agent_name'], m['window_id'])}  {status_label}{suffix}"
        desc = role_descs.get(m["agent_name"], "")
        if desc:
            line += f"\n      角色: {desc}"
        cap = None
        try:
            cap = tm.get_member_capability(m["agent_name"])
        except Exception:
            cap = None
        if cap:
            line += f"\n      权限: {_format_capability(cap)}"
        return line

    lines: list = []
    if my_members:
        lines.append(f"团队「{my_label}」 ({len(my_members)} 人):")
        for m in my_members:
            lines.append(_render_member(m))

    if other_teams:
        if lines:
            lines.append("")
        if _is_member_view:
            lines.append(f"其他团队 ({len(other_teams)} 个):")
        for rid, info in other_teams:
            label = info.get("label") or _safe_team_label_by_run(rid) or rid
            lines.append(f"团队「{label}」({len(info['members'])} 人): run:{rid}")
            for m in info["members"]:
                lines.append(_render_member(m))
        if _is_member_view:
            lines.append("")
            lines.append("⚠ 团队间沟通：角色名和 * 仅投本团队；跨团队请指定 角色@窗口ID，建议经各自 leader 协调。")

    # P1③：pending 开窗回执（防模型把「团队 (1 人)」误判为全员就绪）
    try:
        pending_roles = _team_pending_window_snapshot(window_id)
    except Exception:
        pending_roles = []
    if pending_roles:
        lines.append("")
        lines.append(f"开窗中成员: [{', '.join(pending_roles)}]（成员登记后可派单）")

    return ToolResult(True, content="\n".join(lines))


def _team_send_message(tool_ctx, to_agent, message: str, task_id: str = "") -> ToolResult:
    """向团队成员发送任务邮件（to_agent: str | list[str]；"*"/["*"]=全队群发）

    单目标路径行为不变（向后兼容）；群发走 team.manage.send_task_broadcast
    （任意成员/外部窗口可群发，发件人=调用窗口，不再限 leader），targets
    原样透传（"*" 展开语义由 TeamManager 侧负责，工具层不先展开）。

    🛡️ M1（user 拍板放行+打标）：跨团队消息**不再硬拦截**，改为放行+打标——
    mail dict 写 from_run_id / to_run_id 字段，返回成功结果后追加「⚠ 跨团队
    消息已发送（run_a → run_b）」提示，由接收方/历史面板决定如何呈现。

    🆕 非团队成员（外部发起）也可发送：发送方标识记为 "user"。

    🚪 外部消息统一经 leader（用户定案）：非成员窗口的任何消息不得直投内部
    成员——单发成员自动改投 leader 邮箱（正文标注原目标），由 leader 转交；
    单发 leader 本身直投（leader 即外部入口）；群发整体打包一封改投 leader。
    团队未登记 leader 时回退直投并提示（避免死路）。团队内部成员间交流不受限；
    成员无法直接回复到外部窗口，执行状态用 team_manage(action="list") 查看。
    """
    window_id = str(tool_ctx.get("team_window_id", "") or "")
    from_agent = str(tool_ctx.get("team_agent_name", "") or "")
    if not window_id:
        # 兜底解析调用窗口身份（buildin_tools 未初始化时走 team.spawn 能力）
        facade0 = _spawn_facade()
        if facade0 is not None and "sync_caller_context" in facade0:
            try:
                _sr = facade0["sync_caller_context"]()
                if _sr.get("ok"):
                    window_id = str(_sr.get("window_id", "") or "")
            except Exception:
                pass
    if not window_id:
        return ToolResult(False, error="无法定位调用窗口（window_id 缺失）")

    tm = _get_team_manager()

    # 调用方是否团队成员：非成员允许发送（外部发起），发送方标识记为 user
    is_member = False
    try:
        is_member = bool(tm.is_team_member(window_id))
    except Exception:
        is_member = False
    if task_id and not is_member:
        return ToolResult(False, error="只有团队成员可以关联团队任务")
    link = {"task_id": task_id} if task_id else {}
    if not is_member:
        from_agent = "user"
        facade = _spawn_facade()
        if facade and "sync_caller_context" in facade:
            context = facade["sync_caller_context"]()
            if context.get("window_id") == window_id and context.get("session_id"):
                link["origin_session"] = context["session_id"]

    # ── 🚪 外部消息统一经 leader（用户定案）：非成员窗口的任何消息不得直投
    # 内部成员——单发成员改投 leader 转交；单发 leader 本身直投（leader 即
    # 外部入口）；群发整体打包一封改投 leader 分发。团队未登记 leader 时
    # 回退直投并提示。团队内部成员间交流不受限。──
    leader_wid = ""
    if not is_member:
        try:
            leader_wid = str(tm.get_leader_window_id() or "")
        except Exception:
            leader_wid = ""
    is_group = isinstance(to_agent, list) or to_agent == "*"
    if not is_member:
        members = tm.get_members()
        if len({m.get("run_id", "") for m in members}) > 1:
            # 外部窗口没有默认团队。显式解析目标，避免投给另一个团队的 leader。
            ids = to_agent if isinstance(to_agent, list) else [to_agent]
            target_runs = set()
            resolved = []
            for ident in ids:
                matches = [m for m in members if _ident_matches(m, ident)]
                if not matches:
                    return ToolResult(False, error="请用 team_manage(action=list) 查看目标团队，指定 角色@短ID。")
                target_runs.update(m.get("run_id", "") for m in matches)
                resolved.extend(_member_label(m["agent_name"], m["window_id"]) for m in matches)
            if len(target_runs) != 1:
                return ToolResult(False, error="请按团队分别派单，用 角色@短ID 指定收件人。")
            leader_wid = tm.get_leader_window_id(run_id=next(iter(target_runs)))
            to_agent = resolved if is_group else resolved[0]

    if not is_member and leader_wid:
        leader_agent = tm.get_member_agent_name(leader_wid) or "leader"
        leader_ident = _member_label(leader_agent, leader_wid)
        text = str(message or "")

        if is_group:
            # 群发：整体改投 leader 一封，由 leader 分发
            targets_desc = "全队(*)" if (to_agent == "*" or not to_agent) else ", ".join(str(t) for t in to_agent)
            wrapped = f"【外部群发改投·请分发】\n原目标: {targets_desc}\n来自: 外部窗口(user)\n---\n{text}"
            sender0 = _get_team_sender()
            if sender0 is None:
                return ToolResult(False, error="团队派单能力不可用（缺少 team.send 能力声明）")
            mail_id0 = sender0.send_task(
                from_window=window_id,
                from_agent="user",
                to_identifier=leader_ident,
                task_description=wrapped,
                **link,
            )
            if not mail_id0:
                return ToolResult(False, error=f"改投 leader 失败（{leader_ident} 不在成员表）")
            return ToolResult(
                True,
                content=(
                    f"团队外消息须经 leader：群发已整体改投 leader「{leader_ident}」分发 (#{mail_id0})，"
                    f'原目标: {targets_desc}。\n执行状态用 team_manage(action="list") 查看。'
                ),
            )

        # 单发：目标即 leader → 直投（落下方原路径）；目标为其他成员 → 改投
        single = str(to_agent or "")
        target_pre = None
        try:
            target_pre = tm.find_member(single)
        except Exception:
            target_pre = None
        if (target_pre or {}).get("window_id", "") != leader_wid:
            if target_pre is None:
                members = tm.get_members()
                available = ", ".join(_member_label(m["agent_name"], m["window_id"]) for m in members)
                return ToolResult(False, error=f"未找到目标「{single}」。当前团队成员: {available}")
            wrapped = (
                f"【外部消息改投·请转交】\n"
                f"原目标: {_member_label(target_pre.get('agent_name', '?'), target_pre.get('window_id', '?'))}\n"
                f"来自: 外部窗口(user)\n---\n{text}"
            )
            sender0 = _get_team_sender()
            if sender0 is None:
                return ToolResult(False, error="团队派单能力不可用（缺少 team.send 能力声明）")
            mail_id0 = sender0.send_task(
                from_window=window_id,
                from_agent="user",
                to_identifier=leader_ident,
                task_description=wrapped,
                **link,
            )
            if not mail_id0:
                return ToolResult(False, error=f"改投 leader 失败（{leader_ident} 不在成员表）")
            return ToolResult(
                True,
                content=(
                    f"团队外消息须经 leader：已改投 leader「{leader_ident}」转交 (#{mail_id0})，"
                    f"原目标「{_member_label(target_pre.get('agent_name', '?'), target_pre.get('window_id', '?'))}」。"
                    f'\n执行状态用 team_manage(action="list") 查看。'
                ),
            )
        # 目标即 leader → 直投原路径

    # 团队未登记 leader 的外部消息提示（回退直投场景，正常路径为空串）
    leader_fallback_notice = ""
    if not is_member and not leader_wid:
        leader_fallback_notice = (
            "\n⚠ 团队未登记 leader：消息已直投目标成员（建议建团登记 leader，外部消息统一经 leader 转交）"
        )

    # ── 群发分支：list 或 "*"（任何成员/外部窗口可群发，发件人=调用窗口；
    # 单目标行为完全不变）──
    if isinstance(to_agent, list) or to_agent == "*":
        mg = _get_team_manage()
        if mg is None:
            return ToolResult(False, error="团队管理能力不可用（缺少 team.manage 能力声明）")
        targets = [str(t) for t in to_agent] if isinstance(to_agent, list) else None
        text = str(message or "")
        result = mg.send_task_broadcast(subject=text[:80], body=text, targets=targets, from_window=window_id, **link)
        sent = result.get("sent", []) or []
        skipped = result.get("skipped", []) or []
        lines = [f"群发完成：成功 {len(sent)} 封，跳过 {len(skipped)} 个目标。"]
        for s in sent:
            mark = " ⚠跨团队" if s.get("cross_team") else ""
            lines.append(f"  ✓ {s.get('identifier', '?')} (#{s.get('mail_id', '?')}){mark}")
        for ident, reason in skipped:
            lines.append(f"  ⊘ {ident}：{reason}")
        report = "\n".join(lines) + leader_fallback_notice
        return ToolResult(True, content=report) if sent else ToolResult(False, error=report)

    # ── 单目标原路径（保持不变）──
    to_agent = str(to_agent or "")

    # 🐛 发件人角色兜底（B1 修复后保留作最后防线）：tool_ctx["team_agent_name"]
    # 来自 BuiltinTools 团队上下文，若 join 时序晚于 chat_engine 就绪会滞留
    # 默认值 "build"。这里以 TeamManager 成员表为权威反查并覆盖，保证邮件
    # 发件人显示实际成员名。B1 修复后正常路径不应触发，触发即说明存在别的
    # tool_ctx 漏传问题——保留以便定位而不至于发件人字段错乱。
    try:
        for _m in tm.get_members() or []:
            if _m.get("window_id") == window_id and _m.get("agent_name"):
                if _m["agent_name"] != from_agent:
                    logger.info(
                        f"[TeamMail] 发件人角色校正 {from_agent} → {_m['agent_name']} "
                        f"(tool_ctx 与成员表不一致，以成员表为准)"
                    )
                from_agent = _m["agent_name"]
                break
    except Exception:
        pass  # 成员表不可用时保持 tool_ctx 原值

    from_run_id = tm.get_member_run_id(window_id) if is_member else ""
    target = tm.find_member(to_agent, run_id=from_run_id if is_member else None)
    if target is None:
        return ToolResult(
            False, error=f"未找到目标「{to_agent}」。请用 team_manage(action=list) 确认成员已就绪及窗口 ID。"
        )
    to_run_id = target.get("run_id", "")
    target_ident = f"{target['agent_name']}@{target['window_id']}"
    target_label = _member_label(target["agent_name"], target["window_id"])
    cross_team_notice = ""
    if from_run_id and to_run_id and from_run_id != to_run_id:
        cross_team_notice = f"\n⚠ 跨团队消息已发送（{from_run_id} → {to_run_id}）：建议经双方 leader 协调任务边界"

    sender = _get_team_sender()
    if sender is None:
        return ToolResult(False, error="团队派单能力不可用（缺少 team.send 能力声明）")

    mail_id = sender.send_task(
        from_window=window_id,
        from_agent=from_agent,
        to_identifier=target_ident,
        task_description=message,
        from_run_id=from_run_id,
        to_run_id=to_run_id,
        **link,
    )
    if mail_id:
        cap_hint = ""
        target_agent_name = (target or {}).get("agent_name", "")
        try:
            cap = tm.get_member_capability(target_agent_name) if target_agent_name else None
            if cap:
                cap_hint = f"\n      目标能力: {_format_capability(cap)}"
        except Exception:
            cap_hint = ""
        external_notice = ""
        if not is_member:
            external_notice = (
                '\n⚠ 外部发起（你不在团队中）：成员无法直接回复到本窗口；执行状态用 team_manage(action="list") 查看。'
            )
        return ToolResult(
            True,
            content=f"任务邮件已发送给「{target_label}」(#{mail_id}){cap_hint}{cross_team_notice}{external_notice}{leader_fallback_notice}",
        )
    else:
        members = tm.get_members()
        available = ", ".join(_member_label(m["agent_name"], m["window_id"]) for m in members)
        return ToolResult(False, error=f"未找到目标「{to_agent}」。当前团队成员: {available}")


# ============================================================
# 管理团队工具 impl（#4：create / leave / add / remove）
# ============================================================


def _team_create(tool_ctx, team_name: str, team_role: str, members) -> ToolResult:
    """一句话建团（team_only=False：任何窗口可发起「一句话组队」）

    新语义（全部重新创建，调用窗口不动）：
    - 建 run + 槽位；**调用窗口不加入团队**（不 join、不回填团队上下文、
      不迁移标签页），保持原非团队成员身份与提示词
    - 开窗清单 = ["leader"] + members 角色，全部新建窗口；leader 由新建的
      leader 窗口担任（开窗路径 join 后回写 leader_window_id）
    - 开窗实时生效：leader 与成员窗口在本轮对话进行中创建（team_spawn
      实时处理器，不等流结束）；当前窗口保持非团队成员、不切标签页
    - 窗口创建期间可用 team_manage(action=list) 查看已有成员
    """
    if not str(team_name or "").strip():
        return ToolResult(False, error="team_name 不能为空")

    # 成员清单规范化：[{agent_name, description}]；leader 由开窗路径固定创建，
    # 调用方重复传 leader 时过滤，防双 leader 窗口
    agents: list = []
    if isinstance(members, list):
        for item in members:
            if isinstance(item, dict) and str(item.get("agent_name", "") or "").strip():
                _name = str(item["agent_name"]).strip()
                if _name == "leader":
                    continue
                agents.append(
                    {
                        "agent_name": _name,
                        "description": str(item.get("description", "") or "").strip(),
                        "model_profile": str(item.get("model_profile", "") or "").strip().lower(),
                    }
                )

    mg = _get_team_manage()
    if mg is None:
        return ToolResult(False, error="团队管理能力不可用（缺少 team.manage 能力声明）")

    window_id = _resolve_window_id(tool_ctx)
    if not window_id:
        # 调用窗口身份解析降级走 team.spawn.sync_caller_context（仅解析，
        # agent_name 空串不触碰上下文；护栏禁止插件直碰 builtin_tools）
        facade0 = _spawn_facade()
        if facade0 is not None and "sync_caller_context" in facade0:
            try:
                _sr = facade0["sync_caller_context"]()
                if _sr.get("ok"):
                    window_id = str(_sr.get("window_id", "") or "")
            except Exception:
                pass

    # P0④：已在团队中 → 引导增补而非重复建团。
    # 判定依据：TeamManager.is_team_member(window_id) 以成员表为权威。
    if window_id:
        try:
            _tm0 = _get_team_manager()
            if _tm0.is_team_member(window_id):
                _label = _tm0.get_team_label()
                return ToolResult(
                    False,
                    error=f'你已在团队「{_label}」中，如需增补成员用 team_manage(action="add")；如需新建请先 team_manage(action="leave")',
                )
        except Exception:
            pass

    # 不登记 leader：调用窗口保持非团队成员，leader_window_id 由 leader 新窗口
    # 开窗路径回写（见 _spawn_team_member_window 的 is_leader 分支）。
    result = mg.create_team(
        team_label=str(team_name).strip(),
        team_role=str(team_role or "").strip(),
        agents=agents,
        leader_window_id="",
    )
    run_id = result.get("run_id", "")

    agent_lines = (
        "\n".join(f"  - {a['agent_name']}: {a['description'] or '(无描述)'}" for a in agents)
        or "  （仅有 leader，其他角色可用 team_manage(action=add) 增补）"
    )

    # 全部重新创建：leader 首个入队（先建先 join，leader_window_id 立即可用），
    # 随后是成员；keep_current_active=True 保证搭建过程不抢当前焦点 tab。
    spawn_note = ""
    queued = 0
    pending_window: list = []
    spawn_roles = ["leader"] + [a if a.get("model_profile") else a["agent_name"] for a in agents]
    try:
        from drifox_zero.sdk import caps_for as _cf

        _sp = _cf("team.spawn")
        # pool[cap_id] 即 provider(host) 返回值本身（dict），非 api 闭包，勿再调用
        _facade = _sp if _sp else None
        if isinstance(_facade, dict) and "spawn_members" in _facade:
            _receipt = _facade["spawn_members"](
                spawn_roles,
                run_id,
                team_label=str(team_name).strip(),
                leader_agent="leader",
                keep_current_active=True,
            )
            if _receipt.get("submitted"):
                queued = int(_receipt.get("queued", 0))
                pending_window = list(_receipt.get("pending_window") or [])
                spawn_note = "\n" + (_receipt.get("note") or "开窗请求已提交，请用 list 确认目标已登记后派单。")
            else:
                spawn_note = f'\n⚠ note: "团队已建，窗口未拉起（{_receipt.get("error", "开窗请求被拒")}），稍后可用 action=add 重试"'
        else:
            spawn_note = '\n⚠ note: "团队已建，窗口未拉起（team.spawn 返回形态异常），稍后可用 action=add 重试"'
    except Exception as e:  # noqa: BLE001
        spawn_note = f'\n⚠ note: "团队已建，窗口未拉起（{e}），稍后可用 action=add 重试"'

    # leader 分组与邮箱监听由开窗路径自带（_spawn_team_member_window →
    # _join_new_window_for_template 的 _refresh_team_ui + _start_team_watcher），
    # 不再需要 ensure_leader_watch 迁移调用窗口。
    receipt_block = ""
    if queued or pending_window:
        receipt_block = (
            f"\n回执: {json.dumps({'queued': queued, 'pending_window': pending_window}, ensure_ascii=False)}"
        )
    return ToolResult(
        True,
        content=(
            f"团队「{team_name}」已创建（run_id={run_id}）。"
            f"leader 与成员全部新建窗口，当前窗口保持非团队成员（未加入、未切换）。"
            f"\n开窗清单：\n  - leader: 团队统筹（新建窗口）\n{agent_lines}"
            f"{spawn_note}{receipt_block}"
            f'\n窗口拉起后：用 team_manage(action="list") 查看成员；'
            f"当前窗口可直接用 team_send_message 给成员派任务（成员自动开始执行）。"
        ),
    )


def _resolve_target_run(tm, team_name: str):
    """管理操作只接受唯一名称或显式 run:<完整 ID>，重名时禁止猜测。"""
    want = team_name.strip()
    try:
        runs = {rid: tm.get_team_label_by_run(rid) or rid for rid in tm.get_team_run_ids()}
    except Exception:
        return ToolResult(False, error="团队列表不可用，请稍后重试")
    if want.startswith("run:"):
        rid = want[4:]
        if rid in runs:
            return rid, runs[rid]
    else:
        matches = [rid for rid, label in runs.items() if label == want]
        if len(matches) == 1:
            return matches[0], want
        if len(matches) > 1:
            choices = "、".join(f"run:{rid}" for rid in matches)
            return ToolResult(False, error=f"团队「{want}」重名，请将 team_name 指定为其中一个：{choices}")
        if not runs and tm.get_team_label() == want:
            return "", want
    return ToolResult(False, error=f'团队「{want}」不存在，请用 team_manage(action="list") 查看现存团队')


def _team_leave(tool_ctx, team_name: str = "") -> ToolResult:
    """调用者退出团队（数据层直接改；无 leader 判定）

    目标团队：team_name 缺省=本团队（须已入队，非成员直接报错）；
    写 team_name=退出指定团队（校验归属，防写错团队名误退别队）。
    """
    window_id = tool_ctx.get("team_window_id", "")

    tm = _get_team_manager()
    mg = _get_team_manage()
    if mg is None:
        return ToolResult(False, error="团队管理能力不可用（缺少 team.manage 能力声明）")

    target_team = str(team_name or "").strip()
    was_leader = False
    if window_id:
        try:
            my_rid = tm.get_member_run_id(window_id)
            was_leader = tm.get_leader_window_id(run_id=my_rid) == window_id
        except Exception:
            pass

    if target_team:
        if not window_id:
            return ToolResult(False, error="leave 退出的是调用者所在团队：当前窗口无团队上下文，无从退出")
        # 归属校验：调用者须确实属于指定团队
        try:
            my_rid = tm.get_member_run_id(window_id)
            my_label = (tm.get_team_label_by_run(my_rid) if my_rid else "") or tm.get_team_label()
        except Exception:
            my_label = ""
        if str(my_label or "").strip() != target_team:
            return ToolResult(False, error=f"你不在团队「{target_team}」中，无法退出该团队")
    else:
        if not window_id:
            return ToolResult(False, error="当前不在团队上下文中，无需退出")
        try:
            if not tm.is_team_member(window_id):
                return ToolResult(False, error="调用者不在团队成员表中，无需退出")
        except Exception:
            pass  # 成员表不可用时保持旧行为（leave_team 幂等）

    mg.leave_team(window_id)

    # P0③：清调用窗口团队上下文（对齐 backend set_team_context 清空语义；
    # 经 team.spawn.clear_caller_context，护栏禁止插件直碰 builtin_tools）
    note = ""
    facade = _spawn_facade()
    if facade is not None and "clear_caller_context" in facade:
        result = facade["clear_caller_context"]()
        if not result.get("ok"):
            note = f"\n⚠ 窗口上下文清理失败（{result.get('error', '未知')}）"
    else:
        note = "\n⚠ 窗口上下文清理跳过（team.spawn 未就绪）"

    # UI 收尾实时生效：清团队标记 + 移除 Tab 胶囊/团队分组 + 恢复工具权限
    # + 默认智能体回切。只清数据层 leave_team 会留下左侧团队框（工具路径
    # 不走 _handle_team_leave 的 UI 部分）。
    ui_note = ""
    try:


        if action_queue.submit_immediate(window_id, "team_leave", {"window_id": window_id}):
            ui_note = "\nUI 已同步：胶囊/团队分组已移除，标签页将自动关闭。"
        else:
            ui_note = "\n⚠ UI 未同步（主窗口实时通道未就绪）：左侧团队框可能残留，可用 /team --leave 完成 UI 退出。"
    except Exception as e:  # noqa: BLE001
        ui_note = f"\n⚠ UI 同步失败（{e}）：可用 /team --leave 完成 UI 退出。"

    lines = ["已退出团队。"]
    if was_leader:
        try:
            new_leader = str(tm.get_leader_window_id(run_id=my_rid) or "")
            if new_leader:
                lines.append(
                    f"leader 已自动移交：{_member_label(tm.get_member_agent_name(new_leader) or '?', new_leader)}"
                )
            else:
                lines.append("团队已无存活成员，团队状态已清空。")
        except Exception:
            pass
    if note:
        lines.append(note)
    if ui_note:
        lines.append(ui_note)
    return ToolResult(True, content="\n".join(lines))


def _validate_agent_exists(tm, agent_name: str) -> Optional[ToolResult]:
    """校验角色存在（P0①：防 ghost 成员）。失败返回结构化错误，None=存在或通道不可用。"""
    try:
        from drifox_zero.sdk import caps_for

        agent_read = caps_for("agent.read")
        if agent_read is None:
            return None  # 能力未授权时放行，由开窗侧兜底
        # agent.read 能力返回的就是裸 AgentManager（非 wrapper），勿再调
        # get_agent_manager（仅存在于 engine_host Protocol 声明，实际不存在）
        am = agent_read()
        if am is None:
            return None
        names = [a.name for a in am.list_agents(include_hidden=False) if getattr(a, "mode", "") in ("subagent", "all")]
        if agent_name not in names:
            return ToolResult(
                False,
                error=f'{{"submitted": false, "error": "角色 {agent_name} 不存在", "available": {json.dumps(names[:20], ensure_ascii=False)}}}',
            )
    except Exception:
        return None  # 校验通道异常不阻塞（开窗侧有兜底）
    return None


def _team_pending_window_snapshot(window_id: str) -> list:
    """读该窗口 pending 开窗角色清单（action.queue.peek 只读；经能力池）。"""
    try:
        from drifox_zero.sdk import caps_for

        cap = caps_for("action.queue")
        if cap is None:
            return []
        queue = cap()
        items = queue.peek(window_id) or []
        roles: list = []
        for item in items:
            if not isinstance(item, dict) or item.get("action") != "team_spawn":
                continue
            payload = item.get("payload") or {}
            for a in payload.get("agents") or []:
                # spawn_members 入队的 agents 是角色名字符串；兼容 dict 形态
                if isinstance(a, str) and a:
                    roles.append(a)
                elif isinstance(a, dict) and a.get("agent_name"):
                    roles.append(str(a["agent_name"]))
        return roles
    except Exception:
        return []


def _team_add_member(tool_ctx, agent_name: str, role: str, team_name: str = "", model_profile: str = "") -> ToolResult:
    """拉人入队（入队开窗请求语义；成员可拉人，无 leader 限制）

    - 不自己 join_team（新成员的 members 写入由开窗路径前置完成，防孤儿记录）
    - 校验角色存在（P0①）→ 解析目标团队 → 调 team.spawn 能力入队开窗
    - 目标团队：team_name 缺省=本团队（须已入队，非成员报错）；写 team_name=
      指定团队（非成员也能拉，主窗口管理指定团队由此支持）
    - team.spawn 未注册（本轮）→ 结构化「能力未就绪」，不写 members/槽位
    """
    window_id = tool_ctx.get("team_window_id", "")
    agent_name = str(agent_name or "").strip()
    if not agent_name:
        return ToolResult(False, error="agent_name 不能为空")

    tm = _get_team_manager()

    # P0①：角色存在校验（失败直接拒绝，不入队）
    invalid = _validate_agent_exists(tm, agent_name)
    if invalid is not None:
        return invalid

    # 目标团队解析：缺省=本团队（成员专属）；写 team_name=指定团队（非成员可拉）
    target_team = str(team_name or "").strip()
    if target_team:
        target = _resolve_target_run(tm, target_team)
        if isinstance(target, ToolResult):
            return target
        run_id, team_label = target
    else:
        if not window_id:
            return ToolResult(
                False, error="非团队成员调用 add 必须写 team_name（目标团队名）；不写则仅团队成员可向本团队拉人"
            )
        # 调用者必须已入队（成员表核查）
        try:
            if not tm.is_team_member(window_id):
                return ToolResult(
                    False, error="调用者不在团队成员表中：非成员拉人必须写 team_name（目标团队名）；成员缺省操作本团队"
                )
        except Exception:
            return ToolResult(False, error="成员表不可用，无法校验调用者身份")
        run_id = ""
        team_label = ""
        try:
            run_id = tm.get_member_run_id(window_id)
            team_label = (tm.get_team_label_by_run(run_id) if run_id else "") or tm.get_team_label()
        except Exception:
            pass

    # team.spawn 能力（#10 注册；本轮未注册 → 结构化未就绪，不产生假成功）
    try:
        from drifox_zero.sdk import caps_for

        spawn = caps_for("team.spawn")
    except Exception:
        spawn = None
    if spawn is None:
        return ToolResult(
            False,
            error='{"submitted": false, "error": "team.spawn 能力未授权或未注册，成员未加入"}',
        )
    try:
        # pool[cap_id] 即 provider(host) 返回的 dict 本身（非 api 闭包），勿再调用
        facade = spawn
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[team_manage] team.spawn 取值异常: {e}")
        return ToolResult(
            False,
            error='{"submitted": false, "error": "team.spawn 能力取值失败，成员未加入"}',
        )
    if not isinstance(facade, dict) or "spawn_members" not in facade:
        logger.warning(f"[team_manage] team.spawn 返回形态异常: {type(facade).__name__}")
        return ToolResult(
            False,
            error='{"submitted": false, "error": "team.spawn 返回形态异常（预期 dict.spawn_members），成员未加入"}',
        )

    try:
        # keep_current_active=True：拉人入队同样不抢当前焦点 tab——成员窗口在
        # 后台拉起，调用方（leader 或其他成员）视角停在原会话。与 create 路径
        # 对齐（原先默认 False 会切到新成员 tab）。
        member_entry = {"agent_name": agent_name, "description": str(role or "").strip()}
        if model_profile:
            member_entry["model_profile"] = str(model_profile).strip().lower()
        receipt = facade["spawn_members"](
            [member_entry],
            run_id,
            team_label,
            keep_current_active=True,
        )
    except TypeError as e:
        # 只兜 provider 签名漂移；形态错误已在上方 isinstance 拦截并明示
        logger.warning(f"[team_manage] team.spawn.spawn_members 调用签名不匹配: {e}")
        return ToolResult(
            False,
            error=f'{{"submitted": false, "error": "team.spawn 调用签名不匹配（{e}），成员未加入"}}',
        )
    except Exception as e:  # noqa: BLE001
        return ToolResult(False, error=f'{{"submitted": false, "error": "开窗请求提交失败: {e}"}}')
    if not isinstance(receipt, dict) or not receipt.get("submitted"):
        err = (receipt or {}).get("error", "开窗请求被拒")
        return ToolResult(False, error=f'{{"submitted": false, "error": "{err}"}}')

    # P0②：状态回执（pending_window 由 provider 从 action_queue.peek 现算）
    receipt["note"] = receipt.get("note") or "开窗请求已提交。请用 team_manage(action=list) 确认成员已登记后派单。"
    team_note = f" → 团队「{team_label}」" if str(team_label or "").strip() else ""
    lines = [
        f"开窗请求已提交：{agent_name}{team_note}" + (f"（{role}）" if str(role or "").strip() else ""),
        f"回执: {json.dumps(receipt, ensure_ascii=False)}",
    ]
    return ToolResult(True, content="\n".join(lines))


def _team_remove_member(tool_ctx, agent_name: str, team_name: str = "") -> ToolResult:
    """按 agent_name 移除成员（任意成员可调；多同名全移并在返回里说明）

    目标团队：team_name 缺省=本团队（须已入队，非成员报错）；写 team_name=
    限定指定团队内移除（非成员也可调，同名只删目标团队内的窗口）。
    """
    window_id = tool_ctx.get("team_window_id", "")
    agent_name = str(agent_name or "").strip()
    if not agent_name:
        return ToolResult(False, error="agent_name 不能为空")

    tm = _get_team_manager()
    mg = _get_team_manage()
    if mg is None:
        return ToolResult(False, error="团队管理能力不可用（缺少 team.manage 能力声明）")

    target_team = str(team_name or "").strip()
    if target_team:
        target = _resolve_target_run(tm, target_team)
        if isinstance(target, ToolResult):
            return target
        run_id, _ = target
    else:
        if not window_id or not tm.is_team_member(window_id):
            return ToolResult(False, error="非团队成员调用 remove 必须写 team_name（目标团队名）")
        run_id = tm.get_member_run_id(window_id)
    members = tm.get_members(run_id=run_id)
    targets = [m["window_id"] for m in members if m.get("agent_name") == agent_name]
    if window_id in targets:
        return ToolResult(False, error="不能移除自己；如需退出请用 team_manage(action=leave)")
    previous_leader = tm.get_leader_window_id(run_id=run_id)
    removed = []
    for wid in targets:
        removed.extend(mg.remove_member(window_id=wid, run_id=run_id))
    if not removed:
        return ToolResult(False, error=f"未找到名为「{agent_name}」的团队成员")

    lines = [f"已移除 {len(removed)} 个成员窗口：" if len(removed) > 1 else "已移除成员："]
    for r in removed:
        lines.append(f"  - {_member_label(r['agent_name'], r['window_id'])}")
    # 被移除窗口同步 UI 退出：清胶囊/团队分组并恢复权限与默认智能体
    # （否则成员窗口仍挂在左侧团队框里，看起来像没被踢掉）
    try:


        ui_synced = sum(
            1
            for r in removed
            if action_queue.submit_immediate(r["window_id"], "team_leave", {"window_id": r["window_id"]})
        )
    except Exception:
        ui_synced = 0
    if removed and ui_synced == 0:
        lines.append("⚠ 被移除窗口的 UI 未同步（实时通道未就绪），左侧团队框可能残留。")
    elif removed:
        lines.append("被移除窗口的标签页已自动关闭。")
    if previous_leader in targets:
        new_leader = tm.get_leader_window_id(run_id=run_id)
        if new_leader:
            lines.append(f"leader 已自动接任: {_member_label(tm.get_member_agent_name(new_leader) or '?', new_leader)}")
    return ToolResult(True, content="\n".join(lines))


# ============================================================
# schema
# ============================================================

_TEAM_SEND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "team_send_message",
        "description": "派发团队任务，对方自动串行执行。非成员以 user 身份发送，由队长转交；成员不能回复外部窗口，用 team_manage 查看状态。",
        "parameters": {
            "type": "object",
            "properties": {
                "to_agent": {
                    "type": ["string", "array"],
                    "items": {"type": "string"},
                    "description": "角色名或角色@短ID（成员会话 ID 后 4 位，如 plan@a453）；数组群发，* 仅本队且跳过自己",
                },
                "message": {"type": "string", "description": "消息内容"},
                "task_id": {"type": "string", "description": "关联本队已有任务，普通沟通省略"},
            },
            "required": ["to_agent", "message"],
        },
    },
}


_TEAM_MANAGE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "team_manage",
        "description": (
            "管理团队。list=跨窗口只读，返 agent_name@短ID（成员会话 ID 后 4 位，如 plan@a453）。create=为队长和成员新开窗口，不切标签。"
            "add=异步开窗，待 list 确认再派单。remove=同名全移除，不能移自己。leave=队长自动移交。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "create", "add", "remove", "leave"],
                    "description": "操作类型",
                },
                "team_name": {
                    "type": "string",
                    "description": "create 指定团队名；增删默认本团队，重名时用 run:完整运行ID",
                },
                "team_role": {"type": "string", "description": "创建必填，职责与目标"},
                "members": {
                    "type": "array",
                    "description": "创建时的初始成员",
                    "items": {
                        "type": "object",
                        "properties": {
                            "agent_name": {"type": "string", "description": "角色名（系统中存在的子代理名）"},
                            "description": {"type": "string", "description": "该角色在团队中的职责描述"},
                            "model_profile": {
                                "type": "string",
                                "description": "可选模型档案 ID，例如 coding 或 frontend",
                            },
                        },
                        "required": ["agent_name"],
                    },
                },
                "agent_name": {"type": "string", "description": "增删必填，使用已有子代理名"},
                "role": {"type": "string", "description": "添加必填，用于权限推导和上下文注入"},
                "model_profile": {"type": "string", "description": "添加成员的模型档案 ID"},
            },
            "required": ["action"],
        },
    },
}


# ============================================================
# impl
# ============================================================


def _team_send_impl(tool_ctx, **kwargs):
    try:
        return _team_send_message(
            tool_ctx, kwargs.get("to_agent", ""), kwargs.get("message", ""), kwargs.get("task_id", "")
        )
    except ValueError as exc:
        return ToolResult(False, error=str(exc))


def _team_manage_list(tool_ctx):
    """team_manage(action="list")：任何窗口可调（含非团队成员只读查看）。

    非团队成员（例如 team_manage(create) 发起组队的原窗口）也能查看团队
    全部成员与开窗回执——发送任务后靠它跟踪执行状态。
    """
    tm = _get_team_manager()
    wid = _resolve_window_id(tool_ctx)
    try:
        if not wid:
            return ToolResult(True, content='无法定位当前窗口；请直接使用 team_manage(action="create") 创建团队。')
        if not tm.is_team_member(wid):
            if not tm.get_members():
                return ToolResult(
                    True,
                    content='当前没有团队成员。用 team_manage(action="create", team_name=..., team_role=...) 创建团队。',
                )
            # 非成员只读视角：复用成员列表渲染（_team_list_members 内部按
            # 「不在成员表」走全量只读分组），窗口身份透传用于开窗回执查询。
            _ctx = dict(tool_ctx)
            _ctx["team_window_id"] = wid
            return _team_list_members(_ctx)
    except Exception:
        pass
    return _team_list_members(tool_ctx)


def _team_manage_impl(tool_ctx, **kwargs):
    """team_manage 统一入口：按 action 分发到内部 impl（权限分层见各函数）。"""
    action = str(kwargs.get("action", "") or "").strip().lower()
    if action == "list":
        return _team_manage_list(tool_ctx)
    if action == "create":
        return _team_create(tool_ctx, kwargs.get("team_name", ""), kwargs.get("team_role", ""), kwargs.get("members"))
    if action == "add":
        return _team_add_member(
            tool_ctx,
            kwargs.get("agent_name", ""),
            kwargs.get("role", ""),
            kwargs.get("team_name", ""),
            kwargs.get("model_profile", ""),
        )
    if action == "remove":
        return _team_remove_member(tool_ctx, kwargs.get("agent_name", ""), kwargs.get("team_name", ""))
    if action == "leave":
        return _team_leave(tool_ctx, kwargs.get("team_name", ""))
    return ToolResult(False, error=f"未知 action: {action!r}。可用: list / create / add / remove / leave")


_TASK_LIST_LIMIT = 20
_TASK_TITLE_LIMIT = 160


def _markdown_cell(value) -> str:
    """转义 Markdown 清单中的特殊字符并保留单元格内容。"""
    text = str(value if value is not None else "—").replace("\r\n", "\n").replace("\r", "\n")
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def _task_status_label(status: str) -> str:
    return {
        "pending": "待处理",
        "in_progress": "进行中",
        "blocked": "阻塞",
        "completed": "已完成",
    }.get(status, status or "—")


def _format_task_list(
    tasks: list[dict], *, version: int, total: int, offset: int, has_more: bool, truncate_title: bool
) -> str:
    """用简洁 Markdown 列表展示任务，省去表格重复列名。"""
    lines = [f"v={version} n={total} f={offset} m={str(has_more).lower()}"]
    for task in tasks:
        title = str(task.get("title", ""))
        if truncate_title and len(title) > _TASK_TITLE_LIMIT:
            title = title[:_TASK_TITLE_LIMIT].rstrip() + "…"
        owner = task.get("owner", "")
        window = task.get("window", "")
        assignee = _member_label(owner, window) if owner and window else owner or "未指派"
        progress = task.get("progress")
        progress_text = f"{progress}%" if progress is not None else "进度未知"
        line = (
            f"- {task.get('id', '')} {_markdown_cell(title)} · "
            f"{_task_status_label(task.get('status', ''))} {progress_text} · {_markdown_cell(assignee)}"
        )
        completed_by = task.get("completed_by", "")
        completed_window = task.get("completed_by_window", "")
        if completed_by and (completed_by, completed_window) != (owner, window):
            completed_by_label = _member_label(completed_by, completed_window) if completed_window else completed_by
            line += f" · 完成人 {_markdown_cell(completed_by_label)}"
        if task.get("depends_on"):
            dependencies = ",".join(task["depends_on"])
            readiness = "已就绪" if task.get("ready") else "未就绪"
            line += f" · 前置 {dependencies} {readiness}"
        if task.get("blocked_reason"):
            line += f" · 阻塞 {_markdown_cell(task['blocked_reason'])}"
        if not truncate_title and task.get("description"):
            line += f" · 说明 {_markdown_cell(task['description'])}"
        if not truncate_title and task.get("report"):
            line += f" · 交付 {_markdown_cell(task['report'])}"
        if task.get("assignment_history"):
            history = task["assignment_history"][-20:]
            details = "; ".join(
                f"{event.get('at', '')} {event.get('by', '')} "
                f"{event.get('from_window', '')}→{event.get('to_window', '')}"
                for event in history
            )
            if len(task["assignment_history"]) > 20:
                details += f"; 更早记录 {len(task['assignment_history']) - 20}"
            line += f" · 改派 {details}"
        lines.append(line)
    return "\n".join(lines)


def _format_task_changes(snapshot: dict, *, since_version: int, offset: int, limit: int) -> str:
    changes = snapshot.get("changes") or []
    page = changes[offset : offset + limit]
    lines = [
        f"v={snapshot['version']} since={since_version} f={offset} "
        f"m={str(offset + len(page) < len(changes)).lower()} "
        f"r={str(not snapshot['changes_complete']).lower()}"
    ]
    for change in page:
        action = "删除" if change.get("deleted") else "更新"
        line = f"- v{change.get('version', '')} {change.get('id', '')} {action}"
        task = change.get("task")
        if task:
            progress = task.get("progress")
            progress_text = f"{progress}%" if progress is not None else "进度未知"
            owner = task.get("owner", "")
            window = task.get("window", "")
            assignee = _member_label(owner, window) if owner and window else owner or "未指派"
            line += (
                f" · {_markdown_cell(task.get('title', ''))} · "
                f"{_task_status_label(task.get('status', ''))} {progress_text} · {_markdown_cell(assignee)}"
            )
            if task.get("depends_on"):
                dependencies = ",".join(task["depends_on"])
                readiness = "已就绪" if task.get("ready") else "未就绪"
                line += f" · 前置 {dependencies} {readiness}"
            if task.get("blocked_reason"):
                line += f" · 阻塞 {_markdown_cell(task['blocked_reason'])}"
        lines.append(line)
    return "\n".join(lines)


def _team_task_impl(
    tool_ctx,
    action="",
    task_id=None,
    title=None,
    assignee=None,
    status=None,
    progress=None,
    limit=None,
    offset=0,
    since_version=None,
    depends_on=None,
    blocked_reason=None,
    description=None,
    report=None,
):
    wid = _resolve_window_id(tool_ctx)
    try:
        if action == "list":
            if since_version is not None and any(value is not None for value in (task_id, status, assignee)):
                raise ValueError("since_version 不能与 task_id / status / assignee 同时使用")
            page_size = _TASK_LIST_LIMIT if limit is None else limit
            if type(page_size) is not int or not 1 <= page_size <= 100:
                raise ValueError("limit 必须是 1 到 100 之间的整数")
            snapshot = _get_team_manager().get_team_tasks(
                wid,
                task_id=task_id,
                status=status,
                assignee=assignee,
                limit=page_size,
                offset=offset,
                include_history=task_id is not None,
                newest_first=True,
                since_version=since_version,
            )
            items = snapshot["items"] or []
            if since_version is not None:
                content = _format_task_changes(snapshot, since_version=since_version, offset=offset, limit=page_size)
            else:
                content = _format_task_list(
                    items,
                    version=snapshot["version"],
                    total=snapshot["total"],
                    offset=offset,
                    has_more=offset + len(items) < snapshot["total"],
                    truncate_title=task_id is None,
                )
            return ToolResult(True, content=content)
        elif action == "read_mail":
            manager = _get_team_manager()
            if isinstance(task_id, str) and task_id.startswith("T-"):
                # 只允许负责人用任务号定位自己的现行指派。正文仍由邮箱按收件人校验。
                items = manager.get_team_tasks(wid, task_id=task_id, include_history=False)["items"]
                task = items[0] if items else {}
                if task.get("window") != wid or not task.get("assignment_mail_id"):
                    raise ValueError("当前没有这项任务的指派邮件。请用 list 和任务编号读取任务说明。")
                task_id = task["assignment_mail_id"]
            data = manager.read_team_mail(
                wid,
                mail_id=task_id,
                offset=offset,
                limit=4000 if limit is None else limit,
            )
        elif action in ("create", "update", "claim", "delete"):
            data = _get_team_manage().save_team_task(
                wid,
                action=action,
                task_id=task_id,
                title=title,
                assignee=assignee,
                status=status,
                progress=progress,
                depends_on=depends_on,
                blocked_reason=blocked_reason,
                **({"description": description} if description is not None else {}),
                **({"report": report} if report is not None else {}),
            )
        else:
            raise ValueError("action 应为 list / create / update / claim / delete / read_mail")
    except (ValueError, OSError) as exc:
        return ToolResult(False, error=str(exc))
    return ToolResult(True, content=json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _review_permission(tool_ctx, request_id="", decision="", reason=""):
    """审批者取自运行时绑定的执行会话，模型不能指定成员、工具参数或长期授权。"""
    actor = _resolve_window_id(tool_ctx)
    if not actor or actor != tool_ctx.get("session_id") or tool_ctx.get("is_subagent_call"):
        return ToolResult(False, error="只有当前团队的 Leader 会话可以审批")
    manager = _get_team_manage()
    if manager is None:
        return ToolResult(False, error="团队管理能力不可用")
    try:
        manager.review_permission(actor, request_id, decision, reason)
    except ValueError as exc:
        return ToolResult(False, error=str(exc))
    result = "已批准本次调用" if decision == "allow" else "已拒绝本次调用"
    return ToolResult(True, content=f"{result}。{reason[:500]}")


def register(registry):
    from drifox_zero.sdk import caps_for

    read = caps_for("plugin.config.read", plugin="system-team", surface="tool")
    if not read or read("enabled", False) is not True:
        return

    registry.register(
        "team_review_permission",
        {
            "type": "function",
            "function": {
                "name": "team_review_permission",
                "description": "仅当前 Leader 可用。对成员的一个待决工具调用批准一次或拒绝，不执行工具。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "request_id": {"type": "string", "description": "权限请求中的 approval_ 编号"},
                        "decision": {"type": "string", "enum": ["allow", "deny"]},
                        "reason": {"type": "string", "description": "说明依据，拒绝时给出可行的调整建议"},
                    },
                    "required": ["request_id", "decision", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        impl=_review_permission,
        danger="safe",
        icon="团队",
        cn_name="审批成员工具",
        group=GROUP_TEAM,
        description="Leader 审批成员的单次工具调用",
        team_only=True,
    )
    registry.register(
        "team_task",
        {
            "type": "function",
            "function": {
                "name": "team_task",
                "description": (
                    "团队任务。list 返回紧凑 Markdown 清单，按最近更新读取 20 项；since_version 读取变更清单，m=true 时用 offset 翻页，r=true 时全量刷新。"
                    "创建时把完整要求写入 description，指定 assignee 会自动派单，不要再发同一份消息。"
                    "depends_on 未完成时自动等待，完成后自动投递。list 指定 T-编号查详情，read_mail 用 mail_编号读长邮件。"
                    "负责人完成时用 update + completed + report 一次性完成并回信，系统自动发给当前队长，不再另发。"
                ),
                "parameters": {
                    "type": "object",
                    "required": ["action"],
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "create", "update", "claim", "delete", "read_mail"],
                        },
                        "task_id": {"type": "string", "description": "任务编号 T-001，read_mail 时为邮件编号 mail_…"},
                        "title": {"type": "string", "description": "任务简短名称"},
                        "description": {"type": "string", "description": "发给负责人的目标、输入、产出、约束和验收条件，最多 4000 字"},
                        "report": {
                            "type": "string",
                            "description": "负责人交付的结果和验证依据，使用 update 且 status=completed 时自动回信给队长。最多 4000 字",
                        },
                        "assignee": {"type": "string", "description": "角色名或 角色@短ID（成员会话 ID 后 4 位）"},
                        "status": {"type": "string", "enum": ["pending", "in_progress", "blocked", "completed"]},
                        "progress": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 100,
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 8000,
                            "description": "列表 1-100 项；邮件 1-8000 字符",
                        },
                        "offset": {"type": "integer", "minimum": 0, "description": "跳过条数"},
                        "since_version": {"type": "integer", "minimum": 0, "description": "list 读取此版本后的变更"},
                        "depends_on": {"type": "array", "items": {"type": "string"}, "description": "前置任务编号"},
                        "blocked_reason": {"type": "string", "description": "阻塞原因，最多 500 字"},
                    },
                },
            },
        },
        impl=_team_task_impl,
        danger="safe",
        icon="todo",
        cn_name="团队任务清单",
        group=GROUP_TEAM,
        description="查看、创建或更新全队共享的任务",
        metadata={"ordered_calls": True},
        team_only=True,
    )

    # team_manage：team_only=False —— 非团队窗口（主窗口）可 action=create/list
    # 发起「一句话组队」，否则会被 agent.py 的 team_only schema 过滤拦在第一步；
    # 权限按 action 在 impl 内分层（add 须成员、remove 须成员、leave 须成员）
    registry.register(
        "team_manage",
        _TEAM_MANAGE_SCHEMA,
        impl=_team_manage_impl,
        danger="safe",
        icon="团队",
        cn_name="团队管理",
        group=GROUP_TEAM,
        description="团队管理统一入口（查看/建团/拉人/踢人/退出）",
    )
    # team_send_message：team_only=False —— 非团队成员（组队发起窗口等外部
    # 会话）也要能向成员派任务，成员收到后由邮箱 watcher 自动拉起执行；
    # 群发仍由 impl 内的 leader 门禁拦截。
    registry.register(
        "team_send_message",
        _TEAM_SEND_SCHEMA,
        impl=_team_send_impl,
        danger="safe",
        icon="邮件-发送",
        cn_name="发送邮件",
        group=GROUP_TEAM,
        description='向团队成员发送任务（非成员也可发送，外部消息自动经 leader 转交；数组/["*"] 群发）',
    )
