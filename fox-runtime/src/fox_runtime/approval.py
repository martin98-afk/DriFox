"""Recoverable approval broker used by interactive hosts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Mapping

from .ports import PermissionDecision


@dataclass(slots=True)
class ApprovalRequest:
    request_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    metadata: Mapping[str, Any]


class ApprovalBroker:
    """Pause a run at an approval boundary and resume it by request id."""

    def __init__(self) -> None:
        self._pending: dict[str, tuple[ApprovalRequest, asyncio.Future[PermissionDecision]]] = {}

    def pending(self) -> list[ApprovalRequest]:
        return [request for request, _ in self._pending.values()]

    async def request(self, request: ApprovalRequest) -> PermissionDecision:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[PermissionDecision] = loop.create_future()
        self._pending[request.request_id] = (request, future)
        try:
            return await future
        finally:
            self._pending.pop(request.request_id, None)

    def resolve(self, request_id: str, decision: PermissionDecision | str) -> bool:
        item = self._pending.get(request_id)
        if item is None:
            return False
        future = item[1]
        if not future.done():
            future.set_result(PermissionDecision(decision))
        return True

    def cancel(self, request_id: str) -> bool:
        item = self._pending.get(request_id)
        if item is None:
            return False
        item[1].cancel()
        return True
