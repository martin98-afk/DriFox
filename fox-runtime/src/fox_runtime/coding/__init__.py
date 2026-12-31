"""Fox native tools. Pure standard library. The caller owns OS isolation and authorization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..ports import ToolSpec, run_sync

FILE_TOOLS = ("read", "write", "edit", "multi_edit", "grep", "list", "glob", "scan_repo")
CODING_TOOLS = (*FILE_TOOLS, "bash")


def create_coding_tools(
    workspace, *, names=CODING_TOOLS, session_id="", state=None, cancelled=lambda: False, on_result=None
):
    """Build independent ToolSpec instances for one session. Pass names=() for no tools."""
    from drifox_coding import bash, files

    root = Path(workspace).resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    storage = state if state is not None else {}
    ctx = {
        "session_id": session_id,
        "workdir": str(root),
        "services": {"window_state": {"get": storage.get, "set": storage.__setitem__}},
    }

    def bind(name):
        async def execute(arguments, *, metadata, cancel_event):
            def stopped():
                return cancelled() or cancel_event.is_set()

            if stopped():
                raise InterruptedError("已中止")
            options = metadata.get("context", {})
            if name == "bash":
                evidence = {} if options.get("verify_tests") else None
                try:
                    return await bash.run_shell(root, arguments, stopped, evidence)
                finally:
                    if on_result and evidence:
                        on_result(metadata, files.ToolResult(evidence["exit_code"] == 0, data=evidence))
            impl = getattr(files, "_" + name + "_impl")
            result = await run_sync(metadata, cancel_event, impl, dict(ctx, **options), **arguments)
            if on_result:
                on_result(metadata, result)
            if not result.success:
                raise RuntimeError(result.error)
            return result.content

        return execute

    tools = []
    for name in dict.fromkeys(names):
        if name not in CODING_TOOLS:
            raise ValueError(f"unknown native tool {name}")
        schema: dict[str, Any]
        if name == "bash":
            schema = dict(
                description="Run a shell command in the workspace.",
                parameters={
                    "type": "object",
                    "properties": {"command": {"type": "string"}, "timeout": {"type": "number"}},
                    "required": ["command"],
                },
            )
        else:
            schema = getattr(files, "_" + name.upper() + "_SCHEMA")["function"]
        tools.append(
            ToolSpec(
                name,
                schema["description"],
                schema["parameters"],
                bind(name),
                danger="high" if name in ("write", "edit", "multi_edit", "bash") else "low",
                source="fox-runtime",
            )
        )
    return tools
