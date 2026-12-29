"""对可信服务执行一次调用，或按 JSON Lines 逐行调用同一实例。"""

from __future__ import annotations

import json
import math
import sys
from contextlib import redirect_stdout
from pathlib import Path


def add_dependencies(parser, *, execute=True, explicit=True):
    group = parser.add_mutually_exclusive_group()
    if explicit:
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
        parser.add_argument("--use-path", action="store_true", help="仅本次信任 PATH 中的 Node.js 和 Swift")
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

    from ..capabilities.metadata import read_manifest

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
        if getattr(args, "use_path", False) and name not in overrides and spec.runtime in ("node", "swift"):
            import shutil

            found = shutil.which(spec.runtime)
            if found and Path(found).is_absolute():
                executable = Path(found).resolve(strict=True)
                if not any(executable.is_relative_to(folder) for folder in (path, *dependencies)):
                    overrides[name] = str(executable)
        if name in overrides:
            spec = StdioSpec.parse(
                manifest["service_process"]["stdio"], runtimes={(directory, spec.runtime): overrides[name]}
            )
        try:
            grants[name, spec.runtime] = spec.executable(directory)
        except ValueError, OSError, RuntimeError:
            flag = "--runtime " if directory == path else f"--runtime-for {name}="
            hint = " 或确认 PATH 可信后添加 --use-path" if spec.runtime in ("node", "swift") else ""
            missing.append(f"{name} 需要 {flag}<{spec.runtime} 绝对路径>{hint}")
    if missing:
        raise ServiceDependencyError("，".join(missing))
    return grants


def add_run_command(actions):
    parser = actions.add_parser("run", help="执行可信插件发布的服务，支持逐行处理 JSON 参数数组")
    parser.add_argument("path", type=Path, nargs="?", default=Path("."), help="插件目录，默认当前目录")
    parser.add_argument("operation", nargs="?", help="操作名，只有一个声明时可省略")
    parser.add_argument("--node-bindings", action="store_true", help="随 --jsonl 输出 Node 宿主的绑定与撤销控制帧")
    add_dependencies(parser)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--args", default="[]", help="位置参数的 JSON 数组，例如 '[[1,2,3]]'")
    inputs.add_argument("--jsonl", action="store_true", help="从标准输入逐行读取位置参数数组，逐行输出 JSON")
    parser.add_argument("--runtime", help="本次为该跨语言服务授权的可信运行时绝对路径")
    parser.add_argument("--json", action="store_true", help="输出机器可读结果")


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


def run(args, *, checker=None, command="zero") -> int:
    import asyncio

    from drifox_zero.loaders._service_worker import _LIMIT
    from drifox_zero.project import ServiceDependencyError
    from drifox_zero.testing import PluginTestRuntime

    from .validation import single_operation

    output = sys.stdout
    machine = args.json or args.jsonl
    position = {}
    runtime = None
    stage = "check"
    try:
        with redirect_stdout(sys.stderr):
            if getattr(args, "node_bindings", False) and not args.jsonl:
                raise ServiceDependencyError("--node-bindings 需要 --jsonl")
            path = args.path.expanduser().resolve(strict=True)
            dependencies = dependency_paths(path, args)
            report = check_project(path, dependencies, checker=checker)
            if not report["ok"]:
                raise ServiceDependencyError(f"{report['name']} 未通过静态检查，请运行 {command} check DIR --strict")
            cid = f"service.{path.name}:{args.operation or single_operation(path)}"
            stage = "runtime"
            grants = service_runtimes(path, dependencies, args)
            stage = "load"
            runtime = PluginTestRuntime(path, dependencies=dependencies, runtimes=grants)
            with runtime, asyncio.Runner() as runner:
                if cid not in runtime.services:
                    raise LookupError("目标插件没有发布该服务")
                runtime.probe_process()
                if getattr(args, "node_bindings", False):
                    from ..node import announce

                    announce(runtime, cid, output)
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
            "check": f"运行 {command} check DIR --strict 查看清单和入口问题",
            "runtime": "检查 --runtime 可信绝对路径和 DRIFOX_SERVICE_RUNTIMES 目录授权",
            "load": f"运行 {command} test DIR，核对实际导出、清单 actions 和健康检查",
            "input": "每次输入一个 JSON 位置参数数组，单行最多 4 MiB",
        }.get(stage)
        report = {"ok": False, **position, "stage": stage, "error": type(exc).__name__}
        if stage in ("check", "runtime") and isinstance(exc, ServiceDependencyError):
            hint = str(exc)
        if stage == "load" and runtime and runtime.failed_dependency:
            report["dependency"] = runtime.failed_dependency
            hint = f"请单独运行 {command} test 检查前置插件 {runtime.failed_dependency} 的入口和健康检查"
        if hint:
            report["hint"] = hint
        _emit(output, report, machine)
        return 1
    return 0


def smoke_test(path, dependencies=(), *, runtimes=None, cases=()):
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.testing import PluginTestRuntime

    from ..capabilities.metadata import read_manifest

    manifest = read_manifest(path)
    from drifox_zero.manager import _uses_stdio

    if "system_services" in manifest or not (_uses_stdio(manifest) or (path / "services/__init__.py").is_file()):
        return {"ok": False, "error": "独立试载需要 services/__init__.py 或跨语言服务，请用 check 检查其他组件"}
    stage = "load"
    runtime = None
    try:
        runtime = PluginTestRuntime(path, dependencies=dependencies, runtimes=runtimes)
        with runtime:
            initial = runtime.services
            runtime.probe_process()
            bindings = runtime.bindings
            if dependencies:
                stage = "dependencies"
                runtime.reload_dependencies()
                bindings.extend(item for item in runtime.bindings if item not in bindings)
                if runtime.services != initial:
                    raise RuntimeError("上游换代后服务发布不一致")
            stage = "reload"
            services = runtime.reload()
            process = runtime.probe_process()
            bindings.extend(item for item in runtime.bindings if item not in bindings)
            case_error = _check_cases(path, runtime, cases) if cases else None
            stage = "dispose"
        if case_error:
            return case_error
        failures = [item for item in bindings if item["status"] != "active"]
        errors = []
        if missing := sorted(set(manifest.get("service_contracts", {})) - set(services)):
            errors.append(f"未发布契约中的服务 {', '.join(missing)}")
        if initial != services:
            errors.append("重载前后发布的服务不一致")
        if failures:
            errors.append("存在未满足或失败的注入，请通过 PluginTestRuntime 提供所需依赖")
        if runtime.services:
            errors.append("关闭后仍有已发布服务")
        report = {"ok": not errors, "services": services, "errors": errors, "bindings": failures}
        if dependencies:
            report["dependencies"] = runtime.dependencies
        if cases:
            report["cases"] = len(cases)
        if process:
            report["process"] = process
        return report
    except (Exception, SystemExit) as exc:
        # 异常可能含有凭据，不输出正文或调用参数。
        report = {"ok": False, "stage": stage, "error": type(exc).__name__}
        if runtime and runtime.failed_dependency:
            report["dependency"] = runtime.failed_dependency
        if isinstance(exc, CapabilityDenied):
            report.update(capability=exc.cap_id, reason=exc.reason)
        trace = exc.__traceback__
        while trace:
            file = Path(trace.tb_frame.f_code.co_filename)
            if file.is_relative_to(path):
                report["location"] = f"{file.relative_to(path)}:{trace.tb_lineno}"
            trace = trace.tb_next
        return report


def add_check_options(parser, *, execute):
    add_dependencies(parser, execute=execute)
    parser.add_argument("--strict", action="store_true", help="警告也返回非零退出码")
    if execute:
        parser.add_argument("--runtime", help="仅本次试载使用的可信外部解释器绝对路径")
        parser.add_argument("--cases", type=Path, help="重载后用 JSON 数组逐例调用服务并核对预期输出")


def check_project(path, dependencies=(), *, checker=None, strict=False):
    from ..capabilities.catalog import service_owner
    from ..capabilities.metadata import read_manifest
    from .validation import check_plugin, service_index, suggest

    reports = []
    for directory in [path, *dependencies]:
        report = (checker or check_plugin)(directory)
        if not report["ok"] or (strict and report["warnings"]):
            report["ok"] = False
            return report
        reports.append(report)
    target = reports[0]
    if dependencies:
        target["checked_dependencies"] = [directory.name for directory in dependencies]
        # 仅验证选中提供方的精确声明，不把未选的可选插件或宿主能力视为缺失。
        names = {directory.name for directory in dependencies}
        index = service_index(dependencies)
        for directory in [path, *dependencies]:
            for cid in read_manifest(directory).get("capabilities", []):
                if service_owner(cid) in names and cid not in index:
                    target["ok"] = False
                    target["errors"].append(f"{directory.name} 依赖的服务未声明 {cid}{suggest(cid, index)}")
    return target


def test_project(path, dependencies, args):
    cases = read_cases(args.cases) if getattr(args, "cases", None) else ()
    grants = service_runtimes(path, dependencies, args)
    return smoke_test(path, dependencies, runtimes=grants, cases=cases)


def read_cases(file):
    from ..capabilities.catalog import service_owner
    from ..loaders._service_worker import _LIMIT
    from ..loaders._source_file import read_source

    cases = _arguments(read_source(file.expanduser(), _LIMIT + 1))
    if not cases:
        raise ValueError("--cases 至少需要一个用例")
    for number, case in enumerate(cases, 1):
        if (
            not isinstance(case, dict)
            or set(case) != {"operation", "args", "expect"}
            or not isinstance(case["operation"], str)
            or not service_owner(f"service.test:{case['operation']}")
            or not isinstance(case["args"], list)
        ):
            raise ValueError(f"用例 {number} 需要 operation 操作名、args 位置参数数组和 expect 预期值")
    return cases


def _check_cases(path, runtime, cases):
    import asyncio

    with asyncio.Runner() as loop:
        for index, case in enumerate(cases, 1):
            operation = case["operation"]
            cid = f"service.{path.name}:{operation}"
            try:
                if cid not in runtime.services:
                    raise LookupError
                result = loop.run(_call(runtime[cid], case["args"]))
                # 比较 JSON 表示，区分 true 和 1，忽略对象的字段顺序。
                if json.dumps(result, sort_keys=True, allow_nan=False) != json.dumps(case["expect"], sort_keys=True):
                    raise AssertionError
            except (Exception, SystemExit, asyncio.CancelledError) as exc:
                return {
                    "ok": False,
                    "stage": "cases",
                    "case": index,
                    "operation": operation,
                    "error": type(exc).__name__,
                }
    return None


def display_report(action, report, *, labels=None):
    if "error" in report:
        print(f"{report.get('stage', action)} 失败  {report['error']}")
        if "case" in report:
            print(f"用例 {report['case']}  {report['operation']}")
        if "dependency" in report:
            print(f"前置插件  {report['dependency']}")
        if "location" in report:
            print(f"位置  {report['location']}")
        if "capability" in report:
            print(f"能力  {report['capability']}  {report['reason']}")
    else:
        print("通过" if report["ok"] else "未通过")
        labels = {
            "warnings": "建议",
            "errors": "错误",
            "name": "插件",
            "files": "已检查 Python 文件",
            "services": "已发布服务",
            "cases": "通过用例",
            "path": "目录",
            "service": "服务",
            "bindings": "依赖",
            "dependencies": "已试载的前置插件",
            "checked_dependencies": "已检查的前置插件",
            "process": "进程状态",
            "entry": "业务入口",
            **(labels or {}),
        }
        for key, value in report.items():
            if key == "ok" or value == []:
                continue
            for item in value if isinstance(value, list) else [value]:
                if key == "bindings":
                    item = f"{item['status']}  {', '.join(item['missing']) or item['error_type']}"
                print(f"{labels.get(key, key)}  {item}")
