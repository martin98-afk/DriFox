# -*- coding: utf-8 -*-
"""能力面（facet）声明 —— 把「某能力暴露宿主的哪些方法」变成数据。

背景：`team.read` / `tool.read` 这类能力原先在两个 surface 的 provider 里
各手写一份 `{别名: 宿主方法}` 字典，键名必须逐字等于属性名。一次 typo 就
在取用瞬间废掉整个能力——`team.read` 曾引用不存在的
`TeamManager.get_member_agent_name`，导致 system-hooks 两个注入 hook 静默
空转、`team_list_members` 工具直接报 Execution error。

改为数据声明后：
- **白名单即能力边界**：不在名单上的方法插件根本看不见，写操作天然隔离
- 单处声明，tool / ui 两个 surface 共用
- 契约测试遍历 ``FACETS`` 对目标类断言每个名字存在，typo 在 CI 阶段就炸
- 目标对象临时缺方法（测试替身）时按 ``AttributeError`` 降级，调用方的
  ``getattr(..., None)`` 回退逻辑照常工作

provider 侧用法::

    def _team_read(host: Any):
        return build_facet("team.read")
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Tuple


@dataclass(frozen=True)
class FacetSpec:
    """一条能力面声明。

    Attributes:
        target: 发布方的服务名。每次从当前作用域取得实例。
        methods: 暴露的方法名白名单（必须是目标类真实存在的公开方法）。
    """

    target: str
    methods: Tuple[str, ...]

    def resolve(self) -> Any:
        from ..team.team_manager import TeamManager

        if self.target == "teams":
            return TeamManager.get_instance()
        if self.target == "actions":
            from ..dependencies import action_queue

            return action_queue.get_action_queue()
        raise KeyError(self.target)


from drifox_zero.capabilities.facets import ReadOnlyFacade


# 团队只读面：成员表 / 模板 / 运行状态。
# 派任务、改状态等写操作刻意不在名单内（需要时另立写能力）。
_TEAM_READ = FacetSpec(
    target="teams",
    methods=(
        "origin_runs",
        "origin_session",
        "get_members",
        "get_member_by_agent",
        "find_member",
        "is_team_member",
        "get_member_agent_name",
        "get_member_run_id",
        "get_member_capability",
        "get_member_busy_status",
        "get_member_task_summary",
        "get_task_board_snapshot",
        "read_board_mail_page",
        "get_team_tasks",
        "get_team_progress",
        "get_running_tasks",
        "get_pending_tasks",
        "get_mailbox_mails",
        "read_team_mail",
        "get_template",
        "get_template_for_run_id",
        "get_team_run_ids",
        "get_team_label",
        "get_team_label_by_run",
        "get_team_workdir",
        # #4：leader 门禁只读（工具 impl 层比对 leader_window_id）
        "get_leader_window_id",
    ),
)

FACETS: Dict[str, FacetSpec] = {
    "team.read": _TEAM_READ,
    # 团队写面：派发任务邮件（写对方邮箱）。与只读面分开授权，避免
    # 只读插件顺手拿到写入口。
    "team.send": FacetSpec(
        target="teams",
        methods=("send_task",),
    ),
    # #4 团队管理面：建团/入退队/移除成员/群发（leader 门禁在工具 impl 层）
    "team.manage": FacetSpec(
        target="teams",
        methods=(
            "create_team",
            "join_team",
            "leave_team",
            "remove_member",
            "send_task_broadcast",
            "save_team_task",
            "review_permission",
        ),
    ),
    # #4 动作队列只读面：工具层 pending 开窗回执（peek 返回只读副本）
    "action.queue": FacetSpec(
        target="actions",
        methods=("peek",),
    ),
}


def build_facet(facet_id: str, *, target=None) -> Callable[[], Any]:
    """构造能力的 ``api()`` 闭包（provider 直接返回它）。

    Raises:
        KeyError: 未在 ``FACETS`` 声明的能力 ID。
    """
    spec = FACETS[facet_id]

    def api() -> ReadOnlyFacade:
        return ReadOnlyFacade(target if target is not None else spec.resolve(), spec.methods, facet_id)

    return api
