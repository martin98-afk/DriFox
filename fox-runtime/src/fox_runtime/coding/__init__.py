"""Fox native tools. Pure standard library. The caller owns OS isolation and authorization."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import signal
import tempfile
import time
from typing import Any

from ..ports import ToolSpec, run_sync

FILE_TOOLS = ("read", "write", "edit", "multi_edit", "grep", "list", "glob", "scan_repo")
CODING_TOOLS = (*FILE_TOOLS, "bash")


async def _shell(cwd, args, cancelled, evidence):
    from .compression import compress_output

    command = args["command"]
    if not isinstance(command, str) or not command.strip():
        raise ValueError("缺少命令")
    seconds = float(args.get("timeout", 120))
    deadline = time.monotonic() + seconds if seconds > 0 else None
    with tempfile.TemporaryFile() as output:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=output,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=os.name != "nt",
        )
        try:
            while proc.returncode is None:
                if cancelled():
                    raise InterruptedError("已中止")
                if deadline and time.monotonic() > deadline:
                    raise TimeoutError("命令执行超时")
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.1)
                except TimeoutError:
                    pass
        finally:
            if proc.returncode is None:
                try:
                    if os.name != "nt":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        size = output.tell()
        output.seek(max(0, size - 1024 * 1024))
        text = output.read().decode("utf-8", "replace")
        if size > 1024 * 1024:
            text = "[输出仅保留最后 1 MiB]\n" + text
    if evidence is not None:
        from .receipts import _test_summary, _pytest_clean_passes

        tail = text[-8192:]
        evidence.update(exit_code=proc.returncode, test_summary=_test_summary(tail))
        if evidence["test_summary"] == "passed":
            evidence["pytest_clean_passes"] = _pytest_clean_passes(tail)
    if proc.returncode:
        raise RuntimeError(f"exit {proc.returncode}\n{text}")
    return compress_output(command, text) or text


def create_coding_tools(
    workspace, *, names=CODING_TOOLS, session_id="", state=None, cancelled=lambda: False, on_result=None
):
    """Build independent ToolSpec instances for one session. Pass names=() for no tools."""
    from . import files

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
                    return await _shell(root, arguments, stopped, evidence)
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
