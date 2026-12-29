"""对可信服务执行一次调用，或按 JSON Lines 逐行调用同一实例。"""

from __future__ import annotations

import json
import math
import os
import sys
from contextlib import contextmanager, redirect_stdout
from pathlib import Path


def add_dependencies(parser, *, execute=True):
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--with-plugin",
        type=Path,
        action="append",
        default=[],
        metavar="DIR",
        help="按依赖顺序加入同级可信服务，可重复指定",
    )
    group.add_argument(
        "--with-deps",
        action="store_true",
        help="递归加入清单中必需的同级服务，仅对可信项目使用",
    )
    if execute:
        parser.add_argument(
            "--runtime-for",
            action="append",
            default=[],
            metavar="NAME=PATH",
            help="为指定前置插件授权本次调用的运行时绝对路径，可重复指定",
        )


def dependency_paths(path, args):
    from drifox_zero.project import service_dependencies

    if getattr(args, "with_deps", False):
        return service_dependencies(path)
    return [item.expanduser().resolve() for item in getattr(args, "with_plugin", ())]


def service_runtimes(path, dependencies, args):
    """先验证所有授权再运行任何入口。显式授权只交给这一次试载的管理器。"""
    from drifox_zero.loaders._stdio_service import StdioSpec
    from drifox_zero.manager import _uses_stdio
    from drifox_zero.plugin_deps import normalize_declared
    from drifox_zero.project import ServiceDependencyError

    from .plugin_contracts import read_manifest

    names = {p.name for p in dependencies}
    overrides = {}
    for pair in getattr(args, "runtime_for", ()):
        name, _, executable = pair.partition("=")
        if name not in names or name in overrides or not executable:
            raise ServiceDependencyError("--runtime-for 需要已选择且不重复的前置插件名和绝对路径 NAME=PATH")
        overrides[name] = executable
    if getattr(args, "runtime", None) is not None:
        overrides[path.name] = args.runtime
    grants = {}
    missing = []
    for directory in [path, *dependencies]:
        manifest = read_manifest(directory)
        name = directory.name
        required = normalize_declared(manifest, name)
        for dep in required.values():
            if not dep.optional and dep.name not in names:
                raise ServiceDependencyError(
                    f"{name} 需要 {dep.name}，请用 --with-plugin DIR 或在可信项目用 --with-deps"
                )
        if not _uses_stdio(manifest):
            if name in overrides:
                raise ServiceDependencyError(f"{name} 没有声明 service_process.stdio，不能指定 --runtime")
            continue
        spec = StdioSpec.parse(manifest["service_process"]["stdio"])
        if name in overrides:
            spec = StdioSpec.parse(
                manifest["service_process"]["stdio"], runtimes={(directory, spec.runtime): overrides[name]}
            )
        try:
            grants[name, spec.runtime] = spec.executable(directory)
        except ValueError, OSError, RuntimeError:
            flag = "--runtime " if directory == path else f"--runtime-for {name}="
            missing.append(f"{name} 需要 {flag}<{spec.runtime} 绝对路径>")
    if missing:
        raise ServiceDependencyError("，".join(missing))
    return grants if overrides else None


def add_run_command(actions):
    parser = actions.add_parser("run", help="执行可信插件发布的服务，支持逐行处理 JSON 参数数组")
    parser.add_argument("path", type=Path, help="插件目录")
    parser.add_argument("operation", help="本插件导出的操作名，例如 ping")
    add_dependencies(parser)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--args", default="[]", help="位置参数的 JSON 数组，例如 '[[1,2,3]]'")
    inputs.add_argument("--jsonl", action="store_true", help="从标准输入逐行读取位置参数数组，逐行输出 JSON")
    parser.add_argument("--runtime", help="本次为该跨语言服务授权的可信运行时绝对路径")
    parser.add_argument("--json", action="store_true", help="输出机器可读结果")


@contextmanager
def runtime_override(path: Path, executable: str | None):
    """仅用于独立 CLI 进程。显式授权绑定到目标目录和清单标识，退出后恢复原环境。"""
    from drifox_zero.loaders._stdio_service import RUNTIME_ENV, StdioSpec

    from .plugin_contracts import read_manifest

    from drifox_zero.loaders.stdio_ui import uses_stdio_ui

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


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON 数字必须有限")
    return number


def _arguments(raw):
    from drifox_zero.loaders._service_worker import _LIMIT

    if len(raw) > _LIMIT:
        raise ValueError("参数超过 4 MiB")
    values = json.loads(raw.decode("utf-8"), parse_constant=_finite, parse_float=_finite)
    if not isinstance(values, list):
        raise ValueError("需要位置参数数组")
    return values


def _emit(output, report, machine):
    if machine:
        message = json.dumps(report, ensure_ascii=False, allow_nan=False)
    elif report["ok"]:
        value = report["result"]
        message = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, allow_nan=False)
    else:
        message = f"{report['stage']} 失败  {report['error']}"
        if "hint" in report:
            message += "  " + report["hint"]
    print(message, file=output, flush=True)


async def _call(action, values):
    import inspect

    result = action(*values)
    return await result if inspect.isawaitable(result) else result


def run(args) -> int:
    import asyncio

    from drifox_zero.loaders._service_worker import _LIMIT
    from drifox_zero.project import ServiceDependencyError
    from drifox_zero.testing import PluginTestRuntime

    from .plugin_contracts import capability_index, check_plugin

    output = sys.stdout
    machine = args.json or args.jsonl
    position = {}
    runtime = None
    stage = "check"
    try:
        with redirect_stdout(sys.stderr):
            path = args.path.expanduser().resolve(strict=True)
            dependencies = dependency_paths(path, args)
            index = capability_index()
            for directory in [path, *dependencies]:
                if not check_plugin(directory, index)["ok"]:
                    raise ServiceDependencyError(f"{directory.name} 未通过静态检查，请运行 plugin check DIR --strict")
            cid = f"service.{path.name}:{args.operation}"
            stage = "runtime"
            grants = service_runtimes(path, dependencies, args)
            stage = "load"
            runtime = PluginTestRuntime(path, dependencies=dependencies, runtimes=grants)
            with runtime, asyncio.Runner() as runner:
                if cid not in runtime.services:
                    raise LookupError("目标插件没有发布该服务")
                runtime.probe_process()
                line = 0
                while True:
                    stage = "input"
                    if args.jsonl:
                        line += 1
                        position = {"line": line}
                        # 保留 CRLF 的两字节空间，超长行在反序列化前拒绝。
                        raw = sys.stdin.buffer.readline(_LIMIT + 2)
                        if not raw:
                            break
                        raw = raw.removesuffix(b"\n").removesuffix(b"\r")
                    else:
                        raw = args.args.encode("utf-8")
                    values = _arguments(raw)
                    stage = "invoke"
                    result = runner.run(_call(runtime[cid], values))
                    stage = "output"
                    _emit(output, {"ok": True, **position, "result": result}, machine)
                    if not args.jsonl:
                        break
                stage = "dispose"
                position = {}
    except (Exception, SystemExit, asyncio.CancelledError) as exc:
        # 插件异常、JSON 解析异常均可能携带业务数据，只返回阶段和类型。
        hint = {
            "check": "运行 plugin check DIR --strict 查看清单和入口问题",
            "runtime": "检查 --runtime 可信绝对路径和 DRIFOX_SERVICE_RUNTIMES 目录授权",
            "load": "运行 plugin test DIR，核对实际导出、清单 actions 和健康检查",
            "input": "每次输入一个 JSON 位置参数数组，单行最多 4 MiB",
        }.get(stage)
        report = {"ok": False, **position, "stage": stage, "error": type(exc).__name__}
        if stage in ("check", "runtime") and isinstance(exc, ServiceDependencyError):
            hint = str(exc)
        if stage == "load" and runtime and runtime.failed_dependency:
            report["dependency"] = runtime.failed_dependency
            hint = f"请单独运行 plugin test 检查前置插件 {runtime.failed_dependency} 的入口和健康检查"
        if hint:
            report["hint"] = hint
        _emit(output, report, machine)
        return 1
    return 0
