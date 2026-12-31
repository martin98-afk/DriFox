"""只监视首次选定的服务。由引擎按内容判定变化并事务更新。"""

from __future__ import annotations

import asyncio
import json

from ..project import ServiceDependencyError, ServiceProject
from .runner import _arguments, check_project, dependency_paths, service_runtimes


async def watch(args, output):
    path = args.path.expanduser().resolve(strict=True)
    dependencies = dependency_paths(path, args)
    if args.args is not None and not args.operation:
        raise ValueError("--args 需配合明确的操作名使用，保存时将重新调用该操作")
    values = _arguments((args.args if args.args is not None else "[]").encode())
    report = check_project(path, dependencies)
    if not report["ok"]:
        raise ValueError("，".join(report["errors"]))
    grants = service_runtimes(path, dependencies, args)
    project = ServiceProject(path, runtimes=grants or {})
    if set(project.dependencies) != set(dependencies):
        raise ServiceDependencyError("请核对依赖并使用 --with-deps")

    def emit(event):
        if args.json:
            message = json.dumps(event, ensure_ascii=False, allow_nan=False)
        elif event["ok"]:
            message = f"就绪  {', '.join(event['changed']) or path.name}"
            if "result" in event:
                message += "  " + json.dumps(event["result"], ensure_ascii=False, allow_nan=False)
        else:
            message = f"{event['stage']} 失败  {event['error']}  请修正后保存"
        print(message, file=output, flush=True)

    async def publish(changed):
        event = {"ok": True, "changed": list(changed)}
        try:
            if args.operation:
                event["result"] = await project.call(args.operation, *values)
            emit(event)
        except (Exception, SystemExit) as exc:
            emit({"ok": False, "stage": "invoke", "error": type(exc).__name__})

    try:
        async with project:
            await publish(project.changed)
            previous = None
            while True:
                await asyncio.sleep(0.35)
                try:
                    changed = await project.reload()
                except (Exception, SystemExit) as exc:
                    error = type(exc).__name__
                    if error != previous:
                        emit({"ok": False, "stage": "reload", "error": error})
                    previous = error
                    continue
                if changed or previous:
                    await publish(changed)
                previous = None
    except (Exception, SystemExit) as exc:
        emit({"ok": False, "stage": "load", "error": type(exc).__name__})
        return 1
