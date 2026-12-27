"""只在启用团队时向主智能体提供组队指引。"""


_MEMBER_GUIDE = """## 团队协作

用 `team_manage(action="list")` 确认角色和窗口，`team_task(action="list")` 查看交付项、负责人、状态与进度（默认最近 20 项；跟进已有任务传 task_id 精确查询）。建团和成员管理用 team_manage。

- 指派用 `team_task(action="create", title=..., description=..., assignee=...)`，description 写完整要求和用户限制。指派自动发信，waiting 等前置完成后自动送达，queued 时自动补投。不要重复派单或轮询，结束本轮等待成员回信。改派用 update（通知新旧负责人）；保留实际任务编号。
- 收到带编号指派后确认分工开工；空闲可 `team_task(action="claim", task_id=...)` 认领合适待认领项，已被认领就换一项。
- 长任务开工后 update 设 in_progress 并填整数 progress，短任务可直接交付。前置完成后才可开始；阻塞设 blocked 并填 blocked_reason。负责人交付时只调一次 team_task(action="update", task_id=..., status="completed", report=...)，在 report 写明交付物与验证结果。系统记 100%、锁定并自动发信给队长，不要另发同一份报告。回执 already_completed 时读 completed_by/completed_at，避免重复认领或发报；新增工作另建任务；清理测试项按编号 delete。
- 任务号 T-… 用 list 查详情。仅邮件出现截断标记时用标记中的 mail_… 编号调用 `team_task(action="read_mail", task_id=..., offset=...)` 按页读，响应中的 next 传给 offset。临时协调和补充信息用 `team_send_message(to_agent=..., task_id=..., message=...)`；问候和一般沟通可省 task_id。团队靠邮件传报告，向用户简述进展；leader 汇总后直接交付。
- 中途消息：【⚠️ 紧急打断 P0】立即暂停；【🔁 任务变更 P1】当前原子步骤结束后处理；【📝 补充 P2】自然暂停点处理。"""


def hook(event: str, context: dict) -> str:
    from drifox_zero.sdk import caps_for

    read = caps_for("plugin.config.read", plugin="system-team", surface="tool")
    if not read or read("enabled", False) is not True:
        return ""
    if event == "SessionStart":
        return _MEMBER_GUIDE
    return (
        "<team_orchestration>\n"
        "仅用户要求或需多角色协作时组队。说明分工，subagent_list 查角色，team_manage 新建 2~5 人团队或给已有团队加人。"
        "角色缺失就近替换一次，仍失败提示 /team --create。仅 leader 可移除和群发，未经要求不解散，退出用 leave。\n"
        "</team_orchestration>"
    )
