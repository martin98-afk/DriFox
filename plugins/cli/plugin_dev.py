"""开发命令。只有显式 test 才执行受测插件的入口。"""

from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path


def add_commands(subparsers):
    parser = subparsers.add_parser("plugin", help="查能力、检查插件、试载服务和管理用户目录开发链接")
    actions = parser.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        child = actions.add_parser(name, help=help_text, description=help_text)
        child.add_argument("--json", action="store_true", help="输出机器可读结果")
        return child

    listing = command("capabilities", "查询所有随包入口的能力和已记录的服务契约")
    listing.add_argument("query", nargs="?", default="", help="按 ID 或摘要筛选")
    listing.add_argument("--include-user", action="store_true", help="同时列出用户插件的服务契约")
    listing.add_argument("--owner", help="按提供方筛选")
    listing.add_argument("--surface", help="按使用入口筛选")
    command("inspect", "查看契约与声明该依赖的插件，不启动宿主").add_argument("id")
    types = actions.add_parser("types", help="输出 Python 或 TypeScript 类型声明")
    types.add_argument("--lang", choices=["python", "typescript"], default="python")
    for action, description in (
        ("init", "在新目录创建普通服务插件"),
        ("check", "静态检查清单、能力及 Python 入口，不执行插件"),
        ("test", "执行受信任的普通服务插件，验证加载、重载、释放。进程权限不隔离"),
        ("link", "将本地插件链接到用户插件目录，运行中的宿主可能立即加载它"),
        ("unlink", "解除指向指定源目录的开发链接，保留源码"),
    ):
        child = command(action, description)
        child.add_argument("path", type=Path, help="插件源码目录")
        if action == "check":
            child.add_argument("--strict", action="store_true", help="警告也返回非零退出码")


def _user_root():
    from .dependencies import base_paths

    return (base_paths.get_app_data_dir() / "plugins").resolve()


def _create(path):
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE

    name = path.name
    if not PLUGIN_NAME_RE.fullmatch(name) or ".." in name:
        raise ValueError("请用字母或数字开头的插件名创建新目录")
    cid = f"service.{name}:ping"
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": [cid],
        "service_contracts": {cid: {"summary": "检查服务是否可用", "version": 1, "signature": "()"}},
    }
    source = (
        'def ping():\n    return "pong"\n\n\n'
        f'def register_services(pool):\n    pool.provide("{cid}", ping)\n\n\n'
        'def __drifox_health__():\n    return ping() == "pong"\n'
    )
    path.mkdir(parents=True, exist_ok=False)
    # 仅在新目录中独占创建。清单最后落盘，避免监听器读到半成品。
    for filename, content in (
        ("services/__init__.py", source),
        (".drifox-plugin/plugin.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"),
    ):
        target = path / filename
        target.parent.mkdir()
        with target.open("xb") as stream:
            stream.write(content.encode("utf-8"))
    return {"ok": True, "path": str(path), "service": cid}


def _link(path: Path, *, remove: bool):
    from drifox_zero.distribution import root
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE

    destination = _user_root()
    system = (root() / "plugins").resolve()
    if destination.is_relative_to(system) or not PLUGIN_NAME_RE.fullmatch(path.name):
        raise ValueError("开发链接只能放入用户插件目录")
    link = destination / path.name
    if remove:
        if not link.is_symlink() or link.resolve() != path:
            raise ValueError("只允许移除指向指定源码目录的符号链接")
        link.unlink()
    else:
        if (system / path.name).exists() or destination.is_relative_to(path):
            raise ValueError("与系统插件重名或链接路径构成循环")
        destination.mkdir(parents=True, exist_ok=True)
        if not (link.is_symlink() and link.resolve() == path):
            link.symlink_to(path, target_is_directory=True)
    return {"ok": True, "linked": not remove, "link": str(link), "source": str(path)}


def _smoke_test(path):
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.testing import PluginTestRuntime

    from .plugin_contracts import read_manifest

    manifest = read_manifest(path)
    if "system_services" in manifest or not (path / "services/__init__.py").is_file():
        return {"ok": False, "error": "独立试载只支持普通插件的 services/__init__.py，请用 check 检查其他组件"}
    stage = "load"
    try:
        with PluginTestRuntime(path) as runtime:
            initial = runtime.services
            bindings = runtime.bindings
            stage = "reload"
            services = runtime.reload()
            bindings.extend(item for item in runtime.bindings if item not in bindings)
            stage = "dispose"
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
        return {"ok": not errors, "services": services, "errors": errors, "bindings": failures}
    except Exception as exc:
        # 异常可能含有凭据，不输出正文或调用参数。
        report = {"ok": False, "stage": stage, "error": type(exc).__name__}
        if isinstance(exc, CapabilityDenied):
            report.update(capability=exc.cap_id, reason=exc.reason)
        trace = exc.__traceback__
        while trace:
            file = Path(trace.tb_frame.f_code.co_filename)
            if file.is_relative_to(path):
                report["location"] = f"{file.relative_to(path)}:{trace.tb_lineno}"
            trace = trace.tb_next
        return report


def _execute(args):
    from drifox_zero.distribution import root

    from .plugin_contracts import capability_index, check_plugin, declarations, suggest

    if args.action == "capabilities":
        query = args.query.casefold()
        items = [
            entry
            for cid, entry in capability_index(_user_root() if args.include_user else None).items()
            if (not args.owner or args.owner == entry["owner"])
            and (not args.surface or args.surface in entry["surfaces"])
            and (query in cid.casefold() or query in entry["summary"].casefold())
        ]
        return {"ok": True, "count": len(items), "items": items}
    if args.action == "inspect":
        index = capability_index(_user_root())
        if args.id not in index:
            raise ValueError("未找到契约 " + args.id + suggest(args.id, index))
        return {"ok": True, **index[args.id], "declared_by": declarations(args.id, _user_root())}

    path = args.path.expanduser().resolve()
    if args.action in {"init", "link"} and path.is_relative_to((root() / "plugins").resolve()):
        raise ValueError("请在系统插件目录以外开发用户插件")
    if args.action == "init":
        return _create(path)
    if args.action == "unlink":
        return _link(path, remove=True)
    report = check_plugin(path, capability_index())
    if not report["ok"] or args.action == "check":
        if getattr(args, "strict", False) and report["warnings"]:
            report["ok"] = False
        return report
    if args.action == "link":
        return _link(path, remove=False)
    return _smoke_test(path)


def _display(action, report):
    if "error" in report:
        print(f"{report.get('stage', action)} 失败  {report['error']}")
        if "location" in report:
            print(f"位置  {report['location']}")
        if "capability" in report:
            print(f"能力  {report['capability']}  {report['reason']}")
    elif action == "capabilities":
        for item in report["items"]:
            print(f"{item['id']:<36} {item['owner']:<22} {','.join(item['surfaces']):<10} {item['summary']}")
        print(f"共 {report['count']} 项声明")
    elif action == "inspect":
        print(f"{report['id']}  ·  {report['summary']}")
        source = "用户" if report["source"] == "user" else "随包"
        sides = ", ".join(report["surfaces"]) or "未标注"
        print(f"提供方 {report['owner']}（{source}）  ·  入口 {sides}  ·  风险等级 {report['level']}")
        print(f"取值方式 {report['style']}  ·  模式 {', '.join(report['modes']) or '动态服务'}")
        for key, value in report["contract"].items():
            print(f"{key}  {', '.join(value) if isinstance(value, list) else value}")
        print("声明此依赖的插件（不代表已授权或运行）")
        for item in report["declared_by"]:
            print(f"  {item['source']}  {item['name']}")
    else:
        print("通过" if report["ok"] else "未通过")
        labels = {
            "warnings": "建议",
            "errors": "错误",
            "name": "插件",
            "files": "已检查 Python 文件",
            "services": "已发布服务",
            "path": "目录",
            "link": "用户目录链接",
            "source": "源码",
            "linked": "已链接",
            "service": "服务",
            "bindings": "依赖",
        }
        for key, value in report.items():
            if key == "ok" or value == []:
                continue
            for item in value if isinstance(value, list) else [value]:
                if key == "bindings":
                    item = f"{item['status']}  {', '.join(item['missing']) or item['error_type']}"
                print(f"{labels.get(key, key)}  {item}")


def run(args):
    if args.action == "types":
        from .plugin_contracts import capability_index, generate_types

        print(generate_types(capability_index(), args.lang))
        return 0
    try:
        with redirect_stdout(sys.stderr):
            report = _execute(args)
    except (ValueError, OSError, RuntimeError, RecursionError) as exc:
        report = {"ok": False, "error": str(exc)}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        _display(args.action, report)
    return 0 if report["ok"] else 1
