"""Project DriFox's live tool registry and executor into Fox ports."""

from __future__ import annotations

from typing import Any

from ..ports import ToolSpec, run_sync


class DriFoxToolPort:
    """Duck-typed adapter with one source of truth for schemas and execution."""

    def __init__(self, registry: Any, executor: Any) -> None:
        self.registry = registry
        self.executor = executor

    def list(self) -> list[ToolSpec]:
        result: list[ToolSpec] = []
        for item in self.registry.list():
            schema = dict(getattr(item, "schema", {}) or {})
            function = schema.get("function", schema)
            name = str(function.get("name", getattr(item, "name", "")))
            parameters = dict(function.get("parameters") or {"type": "object"})
            result.append(
                ToolSpec(
                    name=name,
                    description=str(function.get("description", getattr(item, "description", ""))),
                    parameters=parameters,
                    execute=self._make_executor(name),
                    danger=str(getattr(item, "danger", "low")),
                    source=str(getattr(item, "source", "drifox")),
                )
            )
        return result

    def get(self, name: str) -> ToolSpec | None:
        return next((tool for tool in self.list() if tool.name == name), None)

    def _make_executor(self, name: str):
        async def execute(arguments: dict[str, Any], *, metadata: dict[str, Any], cancel_event: Any) -> Any:
            if cancel_event.is_set():
                raise RuntimeError("tool execution cancelled")
            session_id = str(metadata.get("session_id", ""))
            return await run_sync(metadata, cancel_event, self.executor.execute, name, arguments, session_id=session_id)

        return execute
