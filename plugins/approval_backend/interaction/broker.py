"""Recoverable approval broker used by interactive hosts."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass
from typing import Any, Mapping

from enum import StrEnum


class PermissionDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@dataclass(slots=True)
class ApprovalRequest:
    request_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    metadata: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ApprovalReply:
    decision: PermissionDecision
    reason: str = ""
    remember: str = ""


class ApprovalBroker:
    """One pending decision per id, shared by async engines and synchronous hosts."""

    def __init__(self) -> None:
        self._pending: dict[str, tuple[ApprovalRequest, Future[ApprovalReply]]] = {}
        self._lock = threading.Lock()

    def pending(self) -> list[ApprovalRequest]:
        with self._lock:
            return [request for request, _ in self._pending.values()]

    def begin(self, request: ApprovalRequest) -> Future[ApprovalReply]:
        """Register before notifying a frontend, so even an immediate reply can be delivered."""
        future: Future[ApprovalReply] = Future()
        key = request.request_id
        with self._lock:
            existing = self._pending.get(key)
            if existing is not None and not existing[1].done():
                raise ValueError("Approval already pending")
            self._pending[key] = (request, future)

        def forget(done: Future[ApprovalReply]) -> None:
            with self._lock:
                current = self._pending.get(key)
                if current is not None and current[1] is done:
                    del self._pending[key]

        future.add_done_callback(forget)
        return future

    async def request(self, request: ApprovalRequest) -> PermissionDecision:
        future = self.begin(request)
        try:
            return (await asyncio.wrap_future(future)).decision
        finally:
            future.cancel()

    def resolve(
        self, request_id: str, decision: PermissionDecision | str, *, reason: str = "", remember: str = ""
    ) -> bool:
        reply = ApprovalReply(PermissionDecision(decision), reason, remember)
        with self._lock:
            item = self._pending.get(request_id)
        if item is None:
            return False
        # Future serializes competing decisions and cancellation. Callbacks run outside the broker lock.
        try:
            item[1].set_result(reply)
        except InvalidStateError:
            return False
        return True

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            item = self._pending.get(request_id)
        return item is not None and item[1].cancel()
