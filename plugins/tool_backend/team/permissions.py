"""团队工具审批。待决请求只存活在发起调用的进程内，历史消息不能重放授权。"""

from dataclasses import dataclass, field
import threading
import time
from uuid import uuid4


@dataclass
class _Request:
    member: str
    role: str
    leader: str
    run: str
    expires: float
    ready: threading.Event = field(default_factory=threading.Event)
    decision: tuple[bool, str] | None = None
    revoked: bool = False


class TeamPermissions:
    """与成员表共用锁。投递和等待期间释放锁，允许其他会话处理邮件和审批。"""

    def __init__(self, team):
        self._team = team
        self._pending: dict[str, _Request] = {}

    def _active(self, request: _Request) -> bool:
        team = self._team
        return (
            not request.revoked
            and team.is_team_member(request.member)
            and team.get_member_run_id(request.member) == request.run
            and team.get_member_agent_name(request.member) == request.role
            and team.get_leader_window_id(run_id=request.run) == request.leader
            and team.is_team_member(request.leader)
        )

    def can_deliver(self, token: str) -> bool:
        """排队转到事件循环期间，成员可能已离开、改任或换队。"""
        with self._team._data_lock:
            req = self._pending.get(token)
            return req is not None and not req.ready.is_set() and time.monotonic() < req.expires and self._active(req)

    def fail_delivery(self, token: str, reason: str) -> None:
        """停止或投递失败只允许拒绝，不能覆盖已经给出的决定。"""
        with self._team._data_lock:
            req = self._pending.get(token)
            if req is not None and not req.ready.is_set():
                req.decision = (False, reason)
                req.ready.set()

    def allows_cached_approval(self, session: str) -> bool:
        """仅普通会话和当前 Leader 能复用人工授权，成员加入团队前的授权不能带入。"""
        team = self._team
        with team._data_lock:
            return not team.is_team_member(session) or session == team.get_leader_window_id(
                run_id=team.get_member_run_id(session)
            )

    def invalidate_changed(self):
        """在成员表变更的同一把锁内撤销，原会话立即重新入队也不能复用旧请求。"""
        with self._team._data_lock:
            for request in self._pending.values():
                if not self._active(request):
                    request.revoked = True
                    request.ready.set()

    def request(self, member: str, *, deliver, cancelled, deadline: float) -> tuple[bool, str] | None:
        """返回 None 时执行原审批流程。已入队的非 Leader 绝不回落到人工或自动同意。"""
        team = self._team
        with team._data_lock:
            if not team.is_team_member(member):
                return None
            run = team.get_member_run_id(member)
            leader = team.get_leader_window_id(run_id=run)
            if member == leader:
                return None
            if not leader:
                return False, "所属团队没有可用的 Leader"
            role = team.get_member_agent_name(member)
            token = "approval_" + uuid4().hex
            request = _Request(member, role, leader, run, deadline)
            self._pending[token] = request

        try:
            if cancelled() or time.monotonic() >= deadline:
                return False, "审批请求已取消或过期"
            if not deliver(token, leader, run, role):
                return False, "未能将权限请求送达 Leader"
            while not cancelled():
                with team._data_lock:
                    if not self._active(request):
                        return False, "成员或 Leader 已变更，原审批失效"
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False, "等待 Leader 审批超时"
                    if request.decision is not None:
                        return request.decision
                request.ready.wait(min(remaining, 0.2))
            return False, "审批请求已取消"
        finally:
            with team._data_lock:
                self._pending.pop(token, None)

    def decide(self, actor: str, request_id: str, decision: str, reason: str) -> None:
        if decision not in ("allow", "deny") or not isinstance(reason, str) or not reason.strip():
            raise ValueError("审批必须明确传入 allow 或 deny 和文字理由")
        if not isinstance(request_id, str) or not request_id:
            raise ValueError("缺少审批请求编号")
        with self._team._data_lock:
            req = self._pending.get(request_id)
            if not req or req.decision is not None or time.monotonic() >= req.expires:
                raise ValueError("审批请求不存在、已处理或已过期")
            if actor != req.leader or not self._active(req):
                raise ValueError("仅本次请求所属团队的当前 Leader 可以审批")
            req.decision = (decision == "allow", reason.strip()[:500])
            req.ready.set()
