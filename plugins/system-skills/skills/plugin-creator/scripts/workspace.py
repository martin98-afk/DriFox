"""安装版插件制作。以随包资源为基准，静态检查过程不导入草稿。"""

import ast
import json
import re
import runpy
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
_FULL_WINDOW = {
    "web-frontend": "web-frontend.md",
    "desktop": "desktop-layout.md",
    "frontend": "independent-frontend.md",
}
# 文件与注册入口在随包组件文档中定义。与宿主支持的组件集合做双向回归。
_REGISTER = {
    "tools",
    "providers",
    "model_adapters",
    "loop_policies",
    "hook_policies",
    "storages",
    "serializers",
    "gateways",
    "transports",
    "stream_sinks",
    "engines",
    "agent_runtimes",
    "subagent_executors",
    "interaction_entries",
    "context_tiers",
    "budget_resolvers",
}
_PATHS = {
    **{key: f"{key}/*.py" for key in _REGISTER},
    "ui": "ui/__init__.py",
    "services": "services/__init__.py",
    "startup_animation": "startup_animation/__init__.py",
    "hooks": "hooks/hooks.json",
    "agents": "agents/*.md",
    "commands": "commands/*.md",
    "skills": "skills/*/SKILL.md",
    "themes": "themes/*/*.yaml",
    "team_templates": "team_templates/*.yaml",
    "mcp": ".mcp.json",
    "lsp": ".lsp.json",
}
_SHARED = {"transports", "stream_sinks", "context_tiers", "budget_resolvers"}


def _guide(key: str) -> str:
    chapter = "protocol-layer" if key in _SHARED else key.replace("_", "-")
    doc = PACKAGE / "references/components" / (chapter + ".md")
    # 各章末尾是供维护者溯源的参考文件列表，不发给安装版制作任务。
    body = re.split(r"^#{2,3} 参考\s*$", doc.read_text(encoding="utf-8"), maxsplit=1, flags=re.MULTILINE)[0]
    return f"在独立草稿中实现 {key} 的 {_PATHS[key]}。只用随包公开说明，不访问其他工程或正式插件目录。\n" + body


def _components(values) -> list[str]:
    if not isinstance(values, list) or not values or not all(isinstance(s, str) and s in _PATHS for s in values):
        raise ValueError("components 需要有效的组件列表，可先用 guide 查看")
    return list(dict.fromkeys(values))


def _create(dest: Path, keys: list[str], title: str, position: str, ui: str) -> None:
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"草稿已存在，未覆盖。可继续编辑 {dest}")
    if not isinstance(title, str) or not title.isprintable() or not title.strip() or len(title) > 80:
        raise ValueError("标题需要 1 到 80 个可见字符")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        root = Path(tmp) / dest.name
        if "ui" in keys and ui not in _FULL_WINDOW:
            helpers = runpy.run_path(str(PACKAGE.parent / "ui-plugin-creator/scripts/scaffold_ui.py"))
            if position not in helpers["POSITIONS"] or ui not in helpers["UI_MODES"]:
                raise ValueError("无效的 UI 入口")
            helpers["scaffold"](root, title, position, ui)
        for key in keys:
            parent = (root / _PATHS[key].replace("*", dest.name)).parent
            parent.mkdir(parents=True, exist_ok=True)
        manifest = {
            "name": dest.name,
            "display_name": {"zh": title},
            "description": title,
            "version": "0.1.0",
            "api_version": 2,
            "components": dict.fromkeys(keys, True),
            "capabilities": ["ui.slots"] if "ui" in keys and ui not in _FULL_WINDOW else [],
        }
        if "ui" in keys:
            manifest["frontends"] = ["pyqt5"]
        if ui == "surface" and "ui" in keys:
            manifest["capabilities"] = ["ui.surfaces"]
        if ui == "web-frontend":
            manifest["capabilities"] = [
                "ui.slots",
                "service.desktop-studio:layout",
                "session.command",
                "session.state",
                "session.events",
            ]
            assets = PACKAGE.parent / "ui-plugin-creator/assets/web_frontend"
            for filename in ("__init__.py", "connection.js", "rich.js"):
                (root / "ui" / filename).write_bytes((assets / filename).read_bytes())
        path = root / ".drifox-plugin/plugin.json"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())
        root.rename(dest)


def _check(dest: Path, ui: str, *, web=False) -> list[str]:
    total = 0
    for p in dest.rglob("*"):
        if p.is_symlink() or p.is_junction() or not (p.is_dir() or p.is_file()):
            raise ValueError("草稿中包含链接或特殊文件")
        if p.is_file():
            total += p.stat().st_size
            if total > 32 * 1024 * 1024:
                raise ValueError("静态检查支持 32 MiB 以内的草稿")
    manifest = json.loads((dest / ".drifox-plugin/plugin.json").read_bytes())
    if not isinstance(manifest, dict) or manifest.get("name") != dest.name or manifest.get("api_version") != 2:
        raise ValueError("请检查清单中的 name 和 api_version 2")
    if not isinstance(manifest.get("capabilities"), list) or not isinstance(manifest.get("components"), dict):
        raise ValueError("清单需要 components 对象和 capabilities 列表")
    if any(k not in _PATHS or not isinstance(v, bool) for k, v in manifest["components"].items()):
        raise ValueError("components 需要有效的组件名和布尔值，使用 guide 查看所有组件")
    if any(not isinstance(value, str) or not value.strip() for value in manifest["capabilities"]):
        raise ValueError("capabilities 只接受非空的能力名")
    keys = _components([k for k, v in manifest["components"].items() if v is True])
    if ui == "surface" and (
        "ui" not in keys
        or "ui.surfaces" not in manifest["capabilities"]
        or "ui_worker" in manifest
        or "ui_process" in manifest
    ):
        raise ValueError("原位绘制需要进程内 ui 和 ui.surfaces")
    atomic = manifest.get("ui_atomic_layout", False)
    if atomic is not False and (
        atomic is not True
        or "ui" not in keys
        or set(manifest["capabilities"]) != {"service.desktop-studio:layout"}
        or {"ui_worker", "ui_process", "service_process"}.intersection(manifest)
    ):
        raise ValueError("事务布局要求 ui_atomic_layout=true、ui 组件、仅 layout 能力且无独立进程入口")
    if ui == "frontend":
        if "ui" not in keys:
            raise ValueError("独立前端需要 ui 组件")
        if web:
            for filename in ("index.html", "connection.js"):
                if not (dest / "ui" / filename).is_file():
                    raise ValueError(f"Web 前端需要 ui/{filename}")
        required = {"ui.slots", "service.desktop-studio:layout", "session.command", "session.state", "session.events"}
        missing = required.difference(manifest["capabilities"])
        if missing:
            raise ValueError("独立对话前端清单缺少能力声明：" + "、".join(sorted(missing)))
    for key in keys:
        pattern = _PATHS[key]
        files = [
            p
            for p in dest.glob(pattern)
            if p.is_file() and p.stat().st_size and not (key in _REGISTER and p.name.startswith(("_", "test_")))
        ]
        if not files:
            raise ValueError(f"缺少 {pattern}，请按 guide 实现 {key} 的实际功能")
        if key in _REGISTER or key in ("ui", "startup_animation", "services"):
            methods = {
                "ui": ("register_ui",),
                "startup_animation": ("paint",),
                "services": ("apply", "register_services"),
            }.get(key, ("register",))
            for path in files:
                tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path.relative_to(dest)))
                if any(isinstance(n, ast.FunctionDef) and n.name in methods for n in tree.body):
                    break
            else:
                raise ValueError(f"{pattern} 缺少 {' 或 '.join(methods)} 入口")
        if key in ("mcp", "lsp", "hooks"):
            data = json.loads(files[0].read_bytes())
            if key == "mcp" and isinstance(data, dict):
                data = data.get("mcpServers")
            if not isinstance(data, dict) or not data:
                raise ValueError(f"{pattern} 缺少有效配置")
    checker = runpy.run_path(str(PACKAGE / "scripts/check_plugin_imports.py"))
    problems = checker["check"](dest)
    if problems:
        raise ValueError("\n".join(problems[:8]))
    return keys


def workspace(
    base: Path,
    action: str,
    name: str = "",
    components=None,
    title: str = "",
    position: str = "right",
    ui: str = "native",
    steps=None,
    report=None,
    round_id="",
    winner="",
    reason="",
) -> str:
    drafts = base / "plugin-drafts"
    if drafts.resolve() != drafts:
        raise ValueError("草稿根目录不能是链接")
    if (ui in _FULL_WINDOW or ui == "surface") and components is None and action in {"guide", "create"}:
        components = ["ui"]
    if action == "guide":
        if not components:
            return "可制作的组件和入口\n" + "\n".join(f"{key}  {value}" for key, value in sorted(_PATHS.items()))
        keys = _components(components)
        if len(keys) != 1:
            raise ValueError("每次查询一种组件")
        if keys[0] == "ui" and ui in _FULL_WINDOW:
            guide = PACKAGE.parent / "ui-plugin-creator/references" / _FULL_WINDOW[ui]
            return guide.read_text(encoding="utf-8")
        if keys[0] == "ui" and ui == "surface":
            return (PACKAGE.parent / "ui-plugin-creator/references/surfaces.md").read_text(encoding="utf-8")
        if keys[0] == "ui" and ui == "web-list":
            guide = PACKAGE.parent / "ui-plugin-creator/references/webview-performance.md"
            return guide.read_text(encoding="utf-8")
        return _guide(keys[0])
    if action == "list":
        existing = (
            [
                s.name
                for s in drafts.iterdir()
                if s.is_dir()
                and not s.name.startswith(".")
                and s.resolve() == s
                and (s / ".drifox-plugin/plugin.json").is_file()
            ]
            if drafts.is_dir()
            else []
        )
        rows = []
        for item in sorted(existing):
            pointer = base / "plugin-previews" / item / "passed.json"
            if pointer.is_file() and pointer.resolve() == pointer:
                try:
                    record = json.loads(pointer.read_bytes())
                    if isinstance(record, dict) and record.get("pending_round"):
                        item += f" · 待选版，review(name={item}) 查看画面并 choose"
                except OSError, ValueError:
                    pass
            rows.append(item)
        return f"独立草稿目录 {drafts}\n" + "\n".join(rows)
    if action == "review" and not name:
        archive = base / "plugin-previews"
        options = [entry.parent.name for entry in archive.glob("*/passed.json") if entry.resolve() == entry]
        if len(options) != 1:
            raise ValueError("请用 name 指定要查看的插件短名")
        name = options[0]
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name)
        or name.startswith("system-")
        or name == "command"
    ):
        raise ValueError("插件短名请用小写英文字母开头，仅用小写字母、数字和短横线，避开系统保留名称")
    dest = drafts / name
    if dest.resolve() != dest:
        raise ValueError("草稿目录不能是链接")
    if action == "create":
        keys = _components(components)
        if ui == "surface" and "ui" not in keys:
            raise ValueError("原位绘制需要 ui 组件")
        if ui in _FULL_WINDOW and "ui" not in keys:
            raise ValueError("整窗接管需要 ui 组件")
        drafts.mkdir(mode=0o700, parents=True, exist_ok=True)
        _create(dest, keys, title or name, position, ui)
        if ui == "surface":
            return f"已创建 {dest}。编辑 ui/__init__.py 的绘制函数，用 ui=surface 执行 check 和 trial 查看实际窗口与绘制统计。"
        if ui in _FULL_WINDOW:
            if ui == "web-frontend":
                return f"创建完成 {dest}。整窗命令 /{name.replace('-', '')}。已有会话桥接。需要设置、审批、插件页时按 guide 编辑草稿 .drifox-plugin/plugin.json 的 capabilities 数组即可，网页操作名无需逐项查询。直接写 ui/index.html 和可选 ui/designs.json，用 trial 或 compare 试运行。"
            if ui == "frontend":
                return f"已创建空白前端 {dest}，按 guide 从零做多套设计，用 compare(name={name},ui=frontend) 运行、观察和修复，再 choose 选优。单案可用 trial。"
            return f"已创建 {dest}。按照 ui={ui} 的 guide 声明所需能力并实现 ui/__init__.py，再用 check 检查，保留 ui={ui} 参数。"
        return f"已创建 {dest}，请实现以下入口后用 check 检查。\n" + "\n".join(_PATHS[k] for k in keys)
    web = ui == "web-frontend"
    if web:
        ui = "frontend"
    multi = dest / "ui/designs.json"
    if ui == "native" and action in ("compare", "review", "choose", "trial", "restore"):
        ui = "frontend"
    pointer = base / "plugin-previews" / name / "passed.json"
    if (
        action in ("compare", "review", "choose")
        or action == "trial"
        and ui == "frontend"
        and (
            multi.is_file()
            or (pointer.is_file() and pointer.resolve() == pointer and json.loads(pointer.read_bytes()).get("round_id"))
        )
    ):
        if ui != "frontend":
            raise ValueError("多方案需要 ui=frontend")
        review = runpy.run_path(str(PACKAGE / "scripts/frontend_review.py"))
        if action == "review":
            return review["review"](dest, report, winner)
        if action == "choose":
            return review["choose"](dest, round_id, winner, reason, report)
        return review["compare"](
            dest, PACKAGE.parents[3], lambda root, kind: _check(root, kind, web=web), steps, report
        )
    if action == "restore":
        if ui != "frontend":
            raise ValueError("restore 只恢复独立前端草稿")
        return runpy.run_path(str(PACKAGE / "scripts/frontend_trial.py"))["restore"](dest)
    if action in {"check", "trial"}:
        try:
            keys = _check(dest, ui, web=web)
        except SyntaxError as exc:
            raise ValueError(f"{exc.filename} 第 {exc.lineno} 行 {exc.msg}") from exc
        if action == "trial":
            if ui == "surface":
                if keys != ["ui"] or steps:
                    raise ValueError("原位试运行只接受纯 ui 草稿，不支持会话步骤")
                script = PACKAGE / "scripts/surface_trial.py"
                return runpy.run_path(str(script))["trial"](dest, PACKAGE.parents[3], report)
            if ui != "frontend" or keys != ["ui"]:
                raise ValueError("trial 仅接受 ui=frontend 的纯界面草稿")
            script = PACKAGE / "scripts/frontend_trial.py"
            return runpy.run_path(str(script))["trial"](dest, PACKAGE.parents[3], steps, report=report)
        return f"{dest} 的 {', '.join(keys)} 已通过清单、入口和静态导入检查。尚未运行或安装。"
    raise ValueError("支持 list、guide、create、check、trial、compare、review、choose、restore")
