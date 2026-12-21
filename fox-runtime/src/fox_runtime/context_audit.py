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
from dataclasses import asdict, dataclass, field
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
        if not text:
            return TokenSequence(())
        count = max(1, (len(text) + 3) // 4)
        return TokenSequence(tuple(f"estimate:{index}" for index in range(count)), exact=False)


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
        levels = {route.level for route in (*self.routes, *self.request_routes)}
        if AuditLevel.OPAQUE in levels:
            return AuditLevel.OPAQUE
        if AuditLevel.ESTIMATED in levels:
            return AuditLevel.ESTIMATED
        if AuditLevel.DERIVED in levels:
            return AuditLevel.DERIVED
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
        covered: list[tuple[str, int, int]] = []
        for route in routes:
            for span in route.destinations:
                covered.append((span.segment_id, span.start, span.end))
        if sum(end - start for _, start, end in covered) != expected:
            raise ValueError(f"token ledger does not cover every {label} destination token")
        by_segment: dict[str, list[tuple[int, int]]] = {}
        for segment_id, start, end in covered:
            by_segment.setdefault(segment_id, []).append((start, end))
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
            "routes": [
                {
                    "route_id": route.route_id,
                    "stage": route.stage,
                    "transformation": route.transformation,
                    "policy_id": route.policy_id,
                    "level": route.level.value,
                    "sources": [asdict(span) for span in route.sources],
                    "destinations": [asdict(span) for span in route.destinations],
                    "reason": route.reason,
                }
                for route in self.routes
            ],
            "request_routes": [
                {
                    "route_id": route.route_id,
                    "stage": route.stage,
                    "transformation": route.transformation,
                    "policy_id": route.policy_id,
                    "level": route.level.value,
                    "sources": [asdict(span) for span in route.sources],
                    "destinations": [asdict(span) for span in route.destinations],
                    "reason": route.reason,
                }
                for route in self.request_routes
            ],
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
    before_sequences = [tokenizer.tokenize(message_text(message), model=model) for message in before]
    after_sequences = [tokenizer.tokenize(message_text(message), model=model) for message in after]
    input_tokens = sum(sequence.count for sequence in before_sequences)
    output_tokens = sum(sequence.count for sequence in after_sequences)
    ledger = TokenLedger(session_id, stage, policy_id, tokenizer.identity, input_tokens, output_tokens)
    before_by_fingerprint: dict[str, list[int]] = {}
    for index, message in enumerate(before):
        before_by_fingerprint.setdefault(message_fingerprint(message), []).append(index)
    used_before: set[int] = set()
    for output_index, (message, sequence) in enumerate(zip(after, after_sequences)):
        fingerprint = message_fingerprint(message)
        candidates = before_by_fingerprint.get(fingerprint, [])
        source_index = next((index for index in candidates if index not in used_before), None)
        if source_index is None and output_index < len(before) and output_index not in used_before:
            source_index = output_index
        destination = TokenSpan(f"after:{output_index}", 0, sequence.count)
        if source_index is not None:
            used_before.add(source_index)
            source = TokenSpan(f"before:{source_index}", 0, before_sequences[source_index].count)
            level = AuditLevel.EXACT if fingerprint == message_fingerprint(before[source_index]) else AuditLevel.DERIVED
            transformation = "identity" if level is AuditLevel.EXACT else "legacy-transform"
            reason = "message fingerprint matched" if level is AuditLevel.EXACT else "legacy projection did not expose token mapping"
        else:
            source = TokenSpan(f"generated:{policy_id}", 0, sequence.count)
            level = AuditLevel.ESTIMATED if not sequence.exact else AuditLevel.OPAQUE
            transformation = "generated"
            reason = "message inserted by projection"
        ledger.add_route(
            TokenRoute(
                route_id=f"route:{output_index}",
                stage=stage,
                transformation=transformation,
                policy_id=policy_id,
                level=level if sequence.exact else AuditLevel.ESTIMATED,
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
                level=level if sequence.exact else AuditLevel.ESTIMATED,
                sources=(destination,),
                destinations=(TokenSpan(f"request:message:{output_index}", 0, sequence.count),),
                reason="projected context copied into model request",
            )
        )
    for input_index, sequence in enumerate(before_sequences):
        if input_index not in used_before:
            ledger.add_route(
                TokenRoute(
                    route_id=f"drop:{input_index}",
                    stage=stage,
                    transformation="dropped",
                    policy_id=policy_id,
                    level=AuditLevel.EXACT if sequence.exact else AuditLevel.ESTIMATED,
                    sources=(TokenSpan(f"before:{input_index}", 0, sequence.count),),
                    destinations=(),
                    reason="input segment omitted by projection",
                )
            )
    ledger.validate()
    return ledger

