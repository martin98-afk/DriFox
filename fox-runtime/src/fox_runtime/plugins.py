"""Stable plugin surface for Fox Runtime hosts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .context import ContextStage
from .hooks import HookEventName, HookRegistry
from .ports import ToolRegistry, ToolSpec


@dataclass(slots=True, frozen=True)
class PluginManifest:
    id: str
    version: str = "0"
    capabilities: frozenset[str] = frozenset()


class RuntimePluginHost:
    """Registers a plugin's tools, stages and hooks with ownership metadata."""

    def __init__(self, *, tools: ToolRegistry, hooks: HookRegistry, stages: Any) -> None:
        self.tools = tools
        self.hooks = hooks
        self.stages = stages

    def install(
        self,
        manifest: PluginManifest,
        *,
        tools: list[ToolSpec] | None = None,
        stages: list[ContextStage] | None = None,
        hooks: list[tuple[HookEventName | str, Callable, int]] | None = None,
    ) -> None:
        for tool in tools or []:
            self.tools.register(tool)
        for stage in stages or []:
            self.stages.register(stage)
        for event, handler, priority in hooks or []:
            self.hooks.register(event, handler, source=manifest.id, priority=priority)

    def uninstall(self, manifest: PluginManifest) -> None:
        self.tools.remove_source(manifest.id)
        self.hooks.unregister_source(manifest.id)
        for stage in list(getattr(self.stages, "_stages", ())):
            if stage.id.startswith(f"{manifest.id}:"):
                self.stages._stages.remove(stage)
