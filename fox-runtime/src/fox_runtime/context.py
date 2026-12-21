"""Composable context pipeline with an explicit audit boundary.

Each stage receives a copy and returns a ``ContextProjection``. A transform may
drop, replace or add messages, but the resulting ledger must account for every
destination token. The same pipeline can therefore serve model input and UI
projection without hidden in-place mutation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .context_audit import ContextProjection, TokenLedger, TokenizerPort, build_ledger
from .models import Message
from .ports import resolve


@dataclass(slots=True, frozen=True)
class ContextStage:
    id: str
    apply: Callable[..., Any]
    order: int = 0


class ContextPipeline:
    def __init__(self, stages: list[ContextStage] | None = None, *, tokenizer: TokenizerPort | None = None) -> None:
        self._stages: list[ContextStage] = sorted(stages or [], key=lambda stage: (stage.order, stage.id))
        self.tokenizer = tokenizer

    def register(self, stage: ContextStage) -> None:
        self._stages = [item for item in self._stages if item.id != stage.id]
        self._stages.append(stage)
        self._stages.sort(key=lambda item: (item.order, item.id))

    async def project(self, messages: list[Message], *, stage: str, metadata: Mapping[str, Any]) -> ContextProjection:
        current = [Message.from_dict(message.to_dict()) for message in messages]
        ledgers: list[TokenLedger] = []
        for transform in self._stages:
            value = await resolve(transform.apply(list(current), stage=stage, metadata=dict(metadata)))
            if value is None:
                continue
            if isinstance(value, ContextProjection):
                current = list(value.messages)
                if value.ledger is not None:
                    ledgers.append(value.ledger)
                ledgers.extend(value.steps)
                continue
            projected = list(value)
            ledgers.append(
                build_ledger(
                    current,
                    projected,
                    session_id=str(metadata.get("session_id", "")),
                    stage=stage,
                    policy_id=transform.id,
                    tokenizer=self.tokenizer,
                    model=str(metadata.get("model", "")),
                )
            )
            current = [Message.from_dict(message.to_dict()) for message in projected]
        ledger = build_ledger(
            messages,
            current,
            session_id=str(metadata.get("session_id", "")),
            stage=stage,
            policy_id=str(metadata.get("context_policy_id", "fox-runtime")),
            tokenizer=self.tokenizer,
            model=str(metadata.get("model", "")),
        )
        return ContextProjection(current, ledger, tuple(ledgers))

    def project_sync(self, messages: list[Message], *, stage: str, metadata: Mapping[str, Any]) -> ContextProjection:
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.project(messages, stage=stage, metadata=metadata))
        raise RuntimeError("project_sync cannot run inside an active event loop")
