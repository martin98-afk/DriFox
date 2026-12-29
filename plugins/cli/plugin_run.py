"""DriFox 为 Zero 注入应用契约检查，stdio 界面单独使用临时授权。"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path

from drifox_zero.dev import runner
from drifox_zero.dev.runner import add_run_command as add_run_command


def run(args) -> int:
    from .plugin_contracts import host_checker

    return runner.run(args, checker=host_checker(), command="plugin")


@contextmanager
def runtime_override(path: Path, executable: str | None):
    """仅用于独立 CLI 进程。显式授权绑定到目标目录和清单标识，退出后恢复原环境。"""
    from drifox_zero.loaders._stdio_service import RUNTIME_ENV, StdioSpec
    from drifox_zero.loaders.stdio_ui import uses_stdio_ui

    from .plugin_contracts import read_manifest

    manifest = read_manifest(path)
    spec = manifest.get("ui_worker" if uses_stdio_ui(manifest) else "service_process")
    if not isinstance(spec, dict) or "stdio" not in spec:
        if executable is not None:
            raise ValueError("--runtime 仅支持 service_process.stdio 或 ui_worker.stdio")
        yield
        return
    stdio = StdioSpec.parse(spec["stdio"])
    if executable is None:
        try:
            stdio.executable(path)
        except (ValueError, OSError) as exc:
            raise PermissionError(f"请用 --runtime 指定可信的 {stdio.runtime} 绝对路径，或配置 {RUNTIME_ENV}") from exc
        yield
        return
    previous = os.environ.get(RUNTIME_ENV)
    try:
        directory = str(path.resolve(strict=True))
        try:
            grants = json.loads(previous or "{}")
        except ValueError, RecursionError:
            grants = {}
        if not isinstance(grants, dict):
            grants = {}
        current = grants.get(directory)
        grants[directory] = {**(current if isinstance(current, dict) else {}), stdio.runtime: str(executable)}
        os.environ[RUNTIME_ENV] = json.dumps(grants)
        stdio.executable(path)
        yield
    finally:
        if previous is None:
            os.environ.pop(RUNTIME_ENV, None)
        else:
            os.environ[RUNTIME_ENV] = previous
