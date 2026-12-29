"""Zero 的标准库命令行入口，无需配置应用分发。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from . import runner, templates, validation


def parser():
    cli = argparse.ArgumentParser(prog="zero", description="创建、检查、组合和运行服务插件。仅运行可信代码。")
    actions = cli.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init", aliases=["add"], help="在新目录创建服务")
    init.add_argument("path", type=Path)
    templates.add_template_options(init)
    init.add_argument("--json", action="store_true")
    runner.add_run_command(actions)
    for name, description in (
        ("check", "静态检查清单、能力及 Python 源码"),
        ("test", "试载、重载、校验用例并释放可信服务"),
        ("inspect", "只读查看服务契约和依赖"),
        ("types", "生成服务 ID 的类型声明"),
        ("dev", "监视可信项目，保存后重载。指定操作名时每次重放调用"),
    ):
        child = actions.add_parser(name, help=description, description=description)
        child.add_argument("path", type=Path, nargs="?", default=Path("."))
        if name != "types":
            child.add_argument("--json", action="store_true")
        if name in ("check", "test"):
            runner.add_check_options(child, execute=name == "test")
        elif name == "dev":
            child.add_argument("operation", nargs="?")
            child.add_argument("--args", help="要在每次重载后重放的位置参数数组")
            child.add_argument("--runtime", help="本次授权的可信运行时绝对路径")
            runner.add_dependencies(child, explicit=False)
        else:
            runner.add_dependencies(child, execute=False)
            if name == "types":
                child.add_argument("--lang", choices=("python", "typescript"), default="python")
    return cli


def _execute(args):
    path = args.path.expanduser().absolute()
    if args.action in ("init", "add"):
        if args.lang:
            args.template = templates.LANGUAGES[args.lang]
        return templates.create_service(path, args.template, action=args.service_action, use=args.use)
    path = path.resolve(strict=True)
    dependencies = runner.dependency_paths(path, args)
    report = runner.check_project(path, dependencies, strict=getattr(args, "strict", False))
    if not report["ok"] or args.action == "check":
        return report
    if args.action == "inspect":
        return validation.inspect_project(path, dependencies)
    if args.action == "types":
        return validation.generate_types(validation.service_index([*dependencies, path]), args.lang)
    return runner.test_project(path, dependencies, args)


def _display(args, report):
    if isinstance(report, str):
        print(report)
    elif getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    elif "plugins" in report:
        for plugin in report["plugins"]:
            print(f"{plugin['name']}  {plugin['version']}  {plugin['runtime']}")
            if view := plugin.get("frontend"):
                print(f"  前端 {view['entry']}  ·  {len(view['files'])} 个资源")
            for item in plugin["services"]:
                print(f"  {item['id']}{item['contract'].get('signature', '')}  {item['summary']}")
            if plugin["uses"]:
                print("  调用 " + ", ".join(plugin["uses"]))
    else:
        runner.display_report(args.action, report)
        if args.action in ("init", "add") and report["ok"]:
            templates.show_first_call(args, report, ["zero"])


def main(argv=None):
    args = parser().parse_args(argv)
    if args.action == "run":
        return runner.run(args)
    try:
        output = sys.stdout
        with redirect_stdout(sys.stderr):
            if args.action == "dev":
                from .watch import watch

                return asyncio.run(watch(args, output))
            report = _execute(args)
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, RuntimeError, RecursionError) as exc:
        report = {"ok": False, "error": str(exc)}
    if args.action == "types" and not isinstance(report, str):
        with redirect_stdout(sys.stderr):
            _display(args, report)
    else:
        _display(args, report)
    return 0 if isinstance(report, str) or report["ok"] else 1
