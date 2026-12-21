"""Recoverable approval broker used by interactive hosts."""

from __future__ import annotations

import asyncio
import threading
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
        self._pending: dict[str, tuple[ApprovalRequest, asyncio.Future[PermissionDecision], asyncio.AbstractEventLoop]] = {}
        self._lock = threading.Lock()

    def pending(self) -> list[ApprovalRequest]:
        with self._lock:
            return [request for request, _, _ in self._pending.values()]

    async def request(self, request: ApprovalRequest) -> PermissionDecision:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[PermissionDecision] = loop.create_future()
        with self._lock:
            self._pending[request.request_id] = (request, future, loop)
        try:
            return await future
        finally:
            with self._lock:
                self._pending.pop(request.request_id, None)

    def resolve(self, request_id: str, decision: PermissionDecision | str) -> bool:
        with self._lock:
            item = self._pending.get(request_id)
        if item is None:
            return False
        future, loop = item[1], item[2]

        def deliver() -> None:
            if not future.done():
                future.set_result(PermissionDecision(decision))

        if loop.is_closed():
            return False
        loop.call_soon_threadsafe(deliver)
        return True

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            item = self._pending.get(request_id)
        if item is None:
            return False
        future, loop = item[1], item[2]
        if not loop.is_closed():
            loop.call_soon_threadsafe(future.cancel)
        return True
