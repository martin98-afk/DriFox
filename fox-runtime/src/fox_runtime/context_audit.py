"""Token provenance and context projection audit primitives.

Token boundaries belong to a model tokenizer. The runtime therefore never
pretends that a character estimate is exact. Each projection records the
tokenizer identity and an audit level, while every destination token is covered
by a route to an original segment, a derived transform, or an explicit
generated/opaque source.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping, Protocol, Sequence

from .models import Message


class AuditLevel(StrEnum):
    EXACT = "exact"
    DERIVED = "derived"
    OPAQUE = "opaque"
    ESTIMATED = "estimated"


@dataclass(frozen=True, slots=True)
class TokenSequence:
    ids: tuple[str, ...]
    exact: bool = True

    @property
    def count(self) -> int:
        return len(self.ids)


class TokenizerPort(Protocol):
    identity: str

    def tokenize(self, text: str, *, model: str = "") -> TokenSequence: ...


class HeuristicTokenizer:
    """Explicitly estimated tokenizer used only when a host has no tokenizer."""

    identity = "heuristic-chars-4"

    def tokenize(self, text: str, *, model: str = "") -> TokenSequence:
        count, exact = self.estimate(text)
        return TokenSequence(tuple(f"estimate:{index}" for index in range(count)), exact=exact)

    @staticmethod
    def estimate(text: str) -> tuple[int, bool]:
        return ((len(text) + 3) // 4, False) if text else (0, True)


def token_count(tokenizer: TokenizerPort, text: str, *, model: str) -> tuple[int, bool]:
    """审计只需数量和精度，内置估算器无需为每四个字符分配一个占位 ID。"""
    if type(tokenizer) is HeuristicTokenizer:
        return tokenizer.estimate(text)
    sequence = tokenizer.tokenize(text, model=model)
    return sequence.count, sequence.exact


@dataclass(frozen=True, slots=True)
class TokenSpan:
    segment_id: str
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.start < 0 or self.end < self.start:
            raise ValueError("invalid token span")

    @property
    def count(self) -> int:
        return self.end - self.start

    def to_dict(self) -> dict[str, Any]:
        return {"segment_id": self.segment_id, "start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class TokenRoute:
    route_id: str
    stage: str
    transformation: str
    policy_id: str
    level: AuditLevel
    sources: tuple[TokenSpan, ...]
    destinations: tuple[TokenSpan, ...]
    reason: str = ""

    @property
    def destination_tokens(self) -> int:
        return sum(span.count for span in self.destinations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "route_id": self.route_id,
            "stage": self.stage,
            "transformation": self.transformation,
            "policy_id": self.policy_id,
            "level": self.level.value,
            "sources": [span.to_dict() for span in self.sources],
            "destinations": [span.to_dict() for span in self.destinations],
            "reason": self.reason,
        }


@dataclass(slots=True)
class TokenLedger:
    session_id: str
    stage: str
    policy_id: str
    tokenizer: str
    input_tokens: int
    output_tokens: int
    routes: list[TokenRoute] = field(default_factory=list)
    request_tokens: int = 0
    request_routes: list[TokenRoute] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.request_tokens == 0:
            self.request_tokens = self.output_tokens

    def add_route(self, route: TokenRoute) -> None:
        if route.stage != self.stage:
            raise ValueError("route stage does not match ledger stage")
        self.routes.append(route)

    def add_request_route(self, route: TokenRoute) -> None:
        self.request_routes.append(route)

    @property
    def level(self) -> AuditLevel:
        levels = {route.level for rows in (self.routes, self.request_routes) for route in rows}
        for level in (AuditLevel.OPAQUE, AuditLevel.ESTIMATED, AuditLevel.DERIVED):
            if level in levels:
                return level
        return AuditLevel.EXACT

    @property
    def routed_output_tokens(self) -> int:
        return sum(route.destination_tokens for route in self.routes)

    def validate(self) -> None:
        """Ensure context and final request destination tokens are covered."""
        self._validate_routes(self.routes, self.output_tokens, "context")
        if self.request_routes:
            self._validate_routes(self.request_routes, self.request_tokens, "request")

    @staticmethod
    def _validate_routes(routes: list[TokenRoute], expected: int, label: str) -> None:
        covered = 0
        by_segment: dict[str, list[tuple[int, int]]] = {}
        for route in routes:
            for span in route.destinations:
                covered += span.count
                by_segment.setdefault(span.segment_id, []).append((span.start, span.end))
        if covered != expected:
            raise ValueError(f"token ledger does not cover every {label} destination token")
        for ranges in by_segment.values():
            ranges.sort()
            cursor = 0
            for current_start, current_end in ranges:
                if current_start != cursor:
                    raise ValueError("token ledger contains a destination gap or overlap")
                cursor = current_end

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "stage": self.stage,
            "policy_id": self.policy_id,
            "tokenizer": self.tokenizer,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "request_tokens": self.request_tokens,
            "level": self.level.value,
            "routes": [route.to_dict() for route in self.routes],
            "request_routes": [route.to_dict() for route in self.request_routes],
        }


@dataclass(frozen=True, slots=True)
class ContextProjection:
    messages: list[Message]
    ledger: TokenLedger | None = None
    steps: tuple[TokenLedger, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        result = self.ledger.to_dict() if self.ledger is not None else {}
        result["steps"] = [ledger.to_dict() for ledger in self.steps]
        return result


def message_text(message: Message) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, Sequence) and not isinstance(content, (bytes, bytearray, str)):
        return "".join(str(item.get("text", "")) for item in content if isinstance(item, Mapping))
    return json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)


def message_fingerprint(message: Message) -> str:
    raw = json.dumps(message.to_dict(), ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _exact_sources(before: list[Message], after: list[Message]) -> Sequence[int | None]:
    # 默认管线仅复制列表。整列消息按对象和顺序相同，无需序列化和哈希。
    if len(before) == len(after) and all(a is b for a, b in zip(before, after)):
        return range(len(before))
    # 先为相同消息保留来源，防止开头插入一条消息后，位置匹配抢占后续所有精确匹配。
    available: dict[str, list[int]] = {}
    for index in reversed(range(len(before))):
        available.setdefault(message_fingerprint(before[index]), []).append(index)
    return [items.pop() if (items := available.get(message_fingerprint(message))) else None for message in after]


def build_ledger(
    before: list[Message],
    after: list[Message],
    *,
    session_id: str,
    stage: str,
    policy_id: str,
    tokenizer: TokenizerPort | None = None,
    model: str = "",
) -> TokenLedger:
    """Build a compatibility-safe ledger for one projection.

    Identical messages receive exact routes. Changed messages are linked by
    position as derived transforms. New messages receive an explicit generated
    source. This keeps every output token attributable even when a legacy tier
    does not expose a token-level mapping.
    """
    tokenizer = tokenizer or HeuristicTokenizer()
    before_counts = [token_count(tokenizer, message_text(message), model=model) for message in before]
    after_counts = [token_count(tokenizer, message_text(message), model=model) for message in after]
    input_tokens = sum(count for count, _ in before_counts)
    output_tokens = sum(count for count, _ in after_counts)
    ledger = TokenLedger(session_id, stage, policy_id, tokenizer.identity, input_tokens, output_tokens)
    matches = _exact_sources(before, after)
    used_before = {index for index in matches if index is not None}
    for output_index, (count, exact) in enumerate(after_counts):
        source_index = matches[output_index]
        matched = source_index is not None
        if not matched and output_index < len(before) and output_index not in used_before:
            source_index = output_index
            used_before.add(source_index)
        destination = TokenSpan(f"after:{output_index}", 0, count)
        if source_index is not None:
            source = TokenSpan(f"before:{source_index}", 0, before_counts[source_index][0])
            level = AuditLevel.EXACT if matched else AuditLevel.DERIVED
            transformation = "identity" if matched else "legacy-transform"
            reason = "message fingerprint matched" if matched else "legacy projection did not expose token mapping"
        else:
            source = TokenSpan(f"generated:{policy_id}", 0, count)
            level = AuditLevel.OPAQUE
            transformation = "generated"
            reason = "message inserted by projection"
        ledger.add_route(
            TokenRoute(
                route_id=f"route:{output_index}",
                stage=stage,
                transformation=transformation,
                policy_id=policy_id,
                level=level if exact else AuditLevel.ESTIMATED,
                sources=(source,),
                destinations=(destination,),
                reason=reason,
            )
        )
        ledger.add_request_route(
            TokenRoute(
                route_id=f"request-route:{output_index}",
                stage=stage,
                transformation="request-identity",
                policy_id=policy_id,
                level=level if exact else AuditLevel.ESTIMATED,
                sources=(destination,),
                destinations=(TokenSpan(f"request:message:{output_index}", 0, count),),
                reason="projected context copied into model request",
            )
        )
    for input_index, (count, exact) in enumerate(before_counts):
        if input_index not in used_before:
            ledger.add_route(
                TokenRoute(
                    route_id=f"drop:{input_index}",
                    stage=stage,
                    transformation="dropped",
                    policy_id=policy_id,
                    level=AuditLevel.EXACT if exact else AuditLevel.ESTIMATED,
                    sources=(TokenSpan(f"before:{input_index}", 0, count),),
                    destinations=(),
                    reason="input segment omitted by projection",
                )
            )
    ledger.validate()
    return ledger
