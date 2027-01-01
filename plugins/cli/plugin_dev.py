"""开发命令。test 和 preview 会运行受测插件的入口。"""

from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from drifox_zero.dev import runner
from drifox_zero.dev.templates import (
    DATA_TEMPLATES as _DATA_TEMPLATES,
)
from drifox_zero.dev.templates import (
    LANGUAGES,
    add_template_options,
    create_service,
    write_plugin,
)
from drifox_zero.dev.templates import (
    SERVICE_TEMPLATES as _SERVICE_TEMPLATES,
)

from .stdio_view_template import TEMPLATES as _VIEW_TEMPLATES


def add_commands(subparsers):
    parser = subparsers.add_parser("plugin", help="查能力、检查插件、试载服务和管理用户目录开发链接")
    actions = parser.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        child = actions.add_parser(name, help=help_text, description=help_text)
        child.add_argument("--json", action="store_true", help="输出机器可读结果")
        return child

    runner.add_run_command(actions)
    listing = command("capabilities", "查询所有随包入口的能力和已记录的服务契约")
    listing.add_argument("query", nargs="?", default="", help="按 ID 或摘要筛选")
    listing.add_argument("--include-user", action="store_true", help="同时列出用户插件的服务契约")
    listing.add_argument("--owner", help="按提供方筛选")
    listing.add_argument("--surface", help="按使用入口筛选")
    command("inspect", "查看契约与声明该依赖的插件，不启动宿主").add_argument("id")
    types = actions.add_parser("types", help="输出 Python 或 TypeScript 类型声明")
    types.add_argument("--lang", choices=["python", "typescript"], default="python")
    for action, description in (
        ("init", "在新目录创建服务、UI 或 MCP 插件"),
        ("build-view", "编译可信的 Swift 原生界面并显示授权信息，保留桌面权限设置"),
        ("preview", "在临时离屏宿主内运行可信 UI，检查窄屏与宽屏布局并生成截图"),
        ("check", "静态检查清单、能力、Python 入口及 MCP 配置，不执行插件"),
        ("test", "试载可信服务或 stdio 界面逻辑，验证加载、重载、释放。进程权限不隔离"),
        ("link", "将本地插件链接到用户插件目录，运行中的宿主可能立即加载它"),
        ("unlink", "解除指向指定源目录的开发链接，保留源码"),
    ):
        child = command(action, description)
        child.add_argument("path", type=Path, help="插件源码目录")
        if action == "init":
            add_template_options(
                child,
                extra=(
                    *_VIEW_TEMPLATES,
                    "tool",
                    "service-card",
                    "native",
                    "web",
                    "web-list",
                    "surface",
                    "mcp-typescript",
                ),
            )
            child.add_argument("--title", help="UI 标题")
            child.add_argument("--with-card", action="store_true", help="同时在同级目录生成调用此服务的 Qt 卡片")
            child.add_argument("--service", help="service-card 或工具要调用的无参服务。tool 省略时生成本地工具")
            child.add_argument(
                "--position", default="right", choices=("left", "right", "bottom", "full", "completion", "window")
            )
        if action == "build-view":
            child.add_argument("--out", type=Path, required=True, help="插件目录之外的新 .dylib 路径")
        if action == "preview":
            child.add_argument("--out", type=Path, required=True, help="插件目录以外的预览输出目录")
            child.add_argument("--entry", default="", help="多入口卡片或窗口 ID")
        if action in ("check", "test"):
            runner.add_check_options(child, execute=action == "test")


def _user_root():
    from .dependencies import base_paths

    return (base_paths.get_app_data_dir() / "plugins").resolve()


def _tool_template(name, cid):
    from drifox_zero.capabilities.catalog import service_owner

    tool = name.replace("-", "_").replace(".", "_")
    if cid is None:
        manifest = {
            "name": name,
            "api_version": 2,
            "version": "0.1.0",
            "type": "user",
            "components": {"tools": True},
            "capabilities": [],
        }
        source = f'''from drifox_zero.sdk import ToolResult


def invoke(tool_ctx, text):
    return ToolResult(True, content=str(len(text)))


def register(registry):
    description = "统计文本的字符数"
    registry.register(
        "{tool}",
        {{"type": "function", "function": {{
            "name": "{tool}", "description": description,
            "parameters": {{"type": "object", "properties": {{"text": {{"type": "string"}}}},
                           "required": ["text"], "additionalProperties": False}},
        }}}},
        impl=invoke, danger="safe", cn_name="{name}", description=description,
        metadata={{"legacy_services": ()}},
    )
'''
        return manifest, {"tools/entry.py": source}, tool
    owner = service_owner(cid)
    if not owner or owner == name:
        raise ValueError("请指定其他插件的无参服务 --service service.<插件名>:<操作>")
    manifest = {
        "name": name,
        "api_version": 2,
        "version": "0.1.0",
        "type": "user",
        "components": {"tools": True},
        "capabilities": [cid],
        "dependencies": {"plugins": {owner: "*"}},
    }
    source = f'''import asyncio
import inspect
import json

from drifox_zero.sdk import ToolResult, pool_for


def register(registry):
    service = "{cid}"
    # 当前分发的独立服务由 ui 入口发布，跨入口仍使用工具所属插件的权限和生命周期。
    pool = pool_for(surface="ui")

    def invoke(tool_ctx):
        # 工具在宿主的同步工具线程运行。每次通过当前能力池取句柄，不持有上代函数。
        if pool is None or service not in pool:
            return ToolResult(False, error="当前服务不可用或尚未授权")
        try:
            value = pool[service]()
            if inspect.isawaitable(value):
                value = asyncio.run(value)
        except Exception as exc:
            return ToolResult(False, error=f"独立服务调用失败（{{type(exc).__name__}}）")
        return ToolResult(True, content=json.dumps(value, ensure_ascii=False))

    description = "调用独立服务 " + service
    registry.register(
        "{tool}",
        {{"type": "function", "function": {{
            "name": "{tool}", "description": description,
            "parameters": {{"type": "object", "properties": {{}}, "additionalProperties": False}},
        }}}},
        impl=invoke, danger="dangerous", cn_name="{name}", description=description,
        metadata={{"legacy_services": ()}},
    )
'''
    return manifest, {"tools/entry.py": source}, tool


def _mcp_typescript_template(name):
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"mcp": True},
        "capabilities": [],
    }
    config = {
        "mcpServers": {
            name: {
                "type": "stdio",
                "command": "node",
                "args": ["${CLAUDE_PLUGIN_ROOT}/server.mts"],
                "enabled": False,
            }
        }
    }
    # Node 24 原生类型擦除；这是无需依赖的小型协议示例，复杂服务建议使用 MCP SDK。
    source = r"""import { createInterface } from "node:readline";

type Request = { id?: number | string; method: string; params?: { protocolVersion?: string; name?: string } };
const send = (payload: unknown) => process.stdout.write(JSON.stringify(payload) + "\n");
const name = __SERVER_NAME__;
const tools = [{ name: "ping", description: "Check service health", inputSchema: { type: "object", properties: {} } }];

for await (const line of createInterface({ input: process.stdin, terminal: false })) {
  let request: Request;
  try { request = JSON.parse(line); }
  catch { send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Invalid JSON" } }); continue; }
  if (!request || typeof request !== "object" || !("id" in request)) continue;
  const reply = (result: unknown) => send({ jsonrpc: "2.0", id: request.id, result });
  switch (request.method) {
    case "initialize":
      reply({ protocolVersion: request.params?.protocolVersion ?? "2024-11-05", capabilities: { tools: {} }, serverInfo: { name, version: "0.1.0" } });
      break;
    case "ping": reply({}); break;
    case "tools/list": reply({ tools }); break;
    case "tools/call":
      reply(request.params?.name === "ping"
        ? { content: [{ type: "text", text: "pong" }] }
        : { isError: true, content: [{ type: "text", text: "Unknown tool" }] });
      break;
    default: send({ jsonrpc: "2.0", id: request.id, error: { code: -32601, message: "Method not found" } });
  }
}
""".replace("__SERVER_NAME__", json.dumps(name))
    return manifest, {".mcp.json": json.dumps(config, indent=2) + "\n", "server.mts": source}


def _create(path, template="service", service=None, *, action=None, data_card=False, title=None):
    if template in _SERVICE_TEMPLATES:
        return create_service(path, template, action=action)
    name = path.name
    if template in _VIEW_TEMPLATES:
        from drifox_zero.loaders.stdio_ui import ViewSpec

        from .stdio_view_template import view_template

        manifest, files, source = view_template(name, template, title)
        ViewSpec.parse(manifest)
        result = {"card": name, "entry": str(path / source)}
    elif template == "service-card":
        from .service_card import service_card_template

        manifest, files, card = service_card_template(name, service, data=data_card)
        result = {"card": card, "service": service}
    elif template == "tool":
        manifest, files, tool = _tool_template(name, service)
        result = {"tool": tool, "entry": str(path / "tools/entry.py")}
        if service:
            result["service"] = service
    elif template == "mcp-typescript":
        manifest, files = _mcp_typescript_template(name)
        result = {"mcp": name}
    else:
        raise ValueError(f"未知模板 {template}")
    return write_plugin(path, manifest, files, result)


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


def _ui_command(command, *args):
    """只从分发包的公开命令声明取脚本，独立解释器运行，用户目录不能覆盖入口。"""
    import os
    import subprocess

    from drifox_zero.distribution import root

    from .plugin_contracts import read_manifest

    if getattr(sys, "frozen", False):
        raise ValueError("UI 制作命令需要源码版 DriFox 的 Python 环境")
    directory = root() / "plugins" / "system-skills"
    relative = read_manifest(directory)["developer_commands"][command]
    script = (directory / relative).resolve(strict=True)
    if directory.is_symlink() or not script.is_relative_to(directory.resolve()):
        raise PermissionError("无效的 UI 开发命令路径")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(script), *map(str, args)],
            capture_output=True,
            timeout=45,
            cwd=root(),
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("UI 开发命令超时") from exc
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-800:] or "UI 开发命令失败")


def _execute(args):
    from drifox_zero.distribution import root

    from .plugin_contracts import capability_index, declarations, suggest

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
        if getattr(args, "lang", None):
            args.template = LANGUAGES[args.lang]
        if getattr(args, "use", None):
            if args.with_card or args.service:
                raise ValueError("--use 组合入口需单独创建，配套工具或卡片只支持固定参数")
            return create_service(path, args.template, action=args.service_action, use=args.use)
        if args.service and args.template not in ("tool", "service-card"):
            raise ValueError("--service 仅用于 tool 或 service-card 模板")
        action = getattr(args, "service_action", None)
        if action is not None and args.template not in _SERVICE_TEMPLATES:
            raise ValueError("--action 仅适用于服务模板 " + "、".join(_SERVICE_TEMPLATES))
        if getattr(args, "with_card", False):
            if args.template == "frontend":
                raise ValueError("frontend 已包含独立界面，不能同时生成服务卡片")
            if args.template not in _SERVICE_TEMPLATES:
                raise ValueError("--with-card 适用于服务模板 " + "、".join(_SERVICE_TEMPLATES))
            from .service_card import service_card_template

            card = path.with_name(path.name + "-card")
            data = args.template in _DATA_TEMPLATES
            operation = action if action is not None else "summarize" if data else "ping"
            service_card_template(card.name, f"service.{path.name}:{operation}", data=data)
            if card.exists() or card.is_symlink():
                raise ValueError("同级卡片目录已存在，请更换插件名")
            result = _create(path, args.template, action=action)
            result["card"] = _create(card, "service-card", result["service"], data_card=data)["path"]
            return result
        if args.template in ("native", "web", "web-list", "surface"):
            _ui_command(
                "scaffold_ui",
                path,
                "--ui",
                args.template,
                "--position",
                args.position,
                "--title",
                args.title or path.name,
            )
            if args.template == "surface":
                return {"ok": True, "path": str(path), "capabilities": ["ui.surfaces"]}
            return {"ok": True, "path": str(path), "card": path.name}
        return _create(path, args.template, args.service, action=action, title=getattr(args, "title", None))
    if args.action == "build-view":
        from .stdio_view_template import build_view

        return build_view(path, args.out)
    if args.action == "preview":
        import tempfile

        folder = args.out.expanduser().resolve()
        if folder.is_relative_to(path):
            raise ValueError("预览输出必须在插件目录外")
        folder.mkdir(parents=True, exist_ok=True)
        target = Path(tempfile.mkdtemp(prefix="preview-", dir=folder))
        _ui_command("preview_ui", path, "--out", target, "--entry", args.entry, "--host-root", root())
        (receipt,) = target.glob("rev-*/preview.json")
        images = [receipt.parent / filename for filename in ("narrow.png", "wide.png")]
        if not all(image.is_file() and image.stat().st_size for image in images):
            raise ValueError("预览未生成完整截图")
        return {"ok": True, "screenshots": list(map(str, images)), "entry": json.loads(receipt.read_bytes())}
    if args.action == "unlink":
        return _link(path, remove=True)
    from .plugin_contracts import host_checker

    dependencies = runner.dependency_paths(path, args)
    report = runner.check_project(path, dependencies, checker=host_checker(), strict=getattr(args, "strict", False))
    if not report["ok"] or args.action == "check":
        return report
    if args.action == "link":
        from drifox_zero.loaders.stdio_ui import uses_stdio_ui
        from drifox_zero.manager import _uses_stdio

        from .plugin_contracts import read_manifest

        manifest = read_manifest(path)
        if _uses_stdio(manifest) or uses_stdio_ui(manifest):
            raise ValueError("跨语言服务要求真实目录。请在用户插件目录创建或复制插件并为实际目录配置运行时")
        return _link(path, remove=False)
    from drifox_zero.loaders.stdio_ui import uses_stdio_ui

    from .plugin_contracts import read_manifest

    manifest = read_manifest(path)
    if uses_stdio_ui(manifest):
        from .stdio_view_template import probe

        if (
            dependencies
            or getattr(args, "runtime_for", ())
            or getattr(args, "use_path", False)
            or getattr(args, "cases", None)
        ):
            raise ValueError("stdio 界面单独试载，只支持 --runtime 指定解释器")
        from .plugin_run import runtime_override

        with runtime_override(path, getattr(args, "runtime", None)):
            return probe(path, manifest)
    return runner.test_project(path, dependencies, args)


def _display(action, report):
    if not report["ok"]:
        runner.display_report(action, report)
    elif action == "build-view":
        print("编译完成。核实可信后，可将以下 JSON 配置到 DRIFOX_NATIVE_VIEWS")
        print(json.dumps(report["DRIFOX_NATIVE_VIEWS"], ensure_ascii=False))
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
        runner.display_report(
            action,
            report,
            labels={
                "card": "卡片",
                "link": "用户目录链接",
                "source": "源码",
                "linked": "已链接",
                "tool": "工具",
                "screenshots": "预览截图",
                "entry": "业务入口" if action == "init" else "预览入口",
            },
        )


def run(args):
    if args.action == "run":
        from .plugin_run import run as invoke

        return invoke(args)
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
        if args.action == "init" and report["ok"] and args.template in _VIEW_TEMPLATES:
            print("本插件自带界面。使用 plugin test DIR --runtime 绝对路径 可单独试载 stdio 逻辑")
            if args.template == "swift-ui":
                print("用 plugin build-view DIR --out ../Panel.dylib 编译，再单独授权 DRIFOX_NATIVE_VIEWS")
        if args.action == "init" and report["ok"] and args.template in _SERVICE_TEMPLATES:
            from drifox_zero.dev.templates import show_first_call

            prefix = [sys.executable]
            if not getattr(sys, "frozen", False):
                prefix.append(sys.argv[0])
            show_first_call(args, report, [*prefix, "plugin"])
    return 0 if report["ok"] else 1
