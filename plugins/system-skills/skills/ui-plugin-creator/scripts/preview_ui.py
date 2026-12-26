"""检查 UI 插件。截图会在独立进程的离屏宿主中执行插件代码，仅用于可信插件。"""

import argparse
import ast
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time
from uuid import uuid4


def check_source(root: Path) -> str:
    """无宿主时也可检查，不导入目标插件。"""
    manifest = json.loads((root / ".drifox-plugin/plugin.json").read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict) or manifest.get("name") != root.name:
        raise ValueError("清单 name 必须和插件目录名一致")
    if manifest.get("api_version") != 2 or not (manifest.get("components") or {}).get("ui"):
        raise ValueError("清单需要 api_version 2 和 components.ui")
    checker = Path(__file__).resolve().parents[2] / "plugin-creator/scripts/check_plugin_imports.py"
    errors = runpy.run_path(str(checker))["check"](root)
    if errors:
        raise ValueError("\n".join(errors))
    tree = ast.parse((root / "ui/__init__.py").read_text(encoding="utf-8-sig"))
    if not any(isinstance(n, ast.FunctionDef) and n.name == "register_ui" for n in tree.body):
        raise ValueError("ui/__init__.py 缺少 register_ui(registry)")
    return root.name


def wait_ms(ms: int) -> None:
    from PyQt5.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def wait_for_page(widget) -> None:
    view = getattr(widget, "view", None)
    if view is None or not hasattr(view, "page") or not hasattr(widget, "_ready"):
        wait_ms(100)
        return
    deadline = time.monotonic() + 8
    while not widget._ready and time.monotonic() < deadline:
        wait_ms(20)
    if not widget._ready:
        raise RuntimeError("WebUI 握手超时，请检查 Servo 宿主和桥接")
    # 桥接 ready 在页面脚本报错时也可能触发，须单独确认页面内容。
    result = []
    while time.monotonic() < deadline:
        view.page().runJavaScript(
            "!!document.querySelector('#root') && !!document.querySelector('#root').childNodes.length",
            result.append,
        )
        while not result and time.monotonic() < deadline:
            wait_ms(20)
        if result and result.pop():
            wait_ms(180)
            return
        wait_ms(80)
    raise RuntimeError("WebUI 的 #root 为空，请检查 view.js 和资源路径")


def render(entry, position: str, folder: Path) -> None:
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from app.plugins.sdk import theme_manager

    host = QWidget()
    host.setObjectName("previewHost")
    bg = "#212126" if not theme_manager.is_light_theme() else "#f7f8fb"
    host.setStyleSheet(f"QWidget#previewHost {{ background: {bg}; }}")
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    try:
        widget = entry.widget_class(parent=host)
        layout.addWidget(widget)
        if callable(getattr(widget, "set_context_provider", None)):
            widget.set_context_provider(lambda: {"colors": {}})
        height = 220 if position in ("completion", "bottom") else 480
        for size, width in (("narrow", 300), ("wide", 760)):
            host.resize(width, height)
            host.show()
            if size == "narrow" and callable(getattr(widget, "show_card", None)):
                widget.show_card()
            wait_for_page(widget)
            if host.width() > width or widget.width() > width:
                raise RuntimeError(f"页面最小宽度超过 {width}px，请检查固定宽度和布局")
            if not widget.isVisible() or not host.grab().save(str(folder / f"{size}.png")):
                raise RuntimeError(f"{size} 截图失败")
    finally:
        host.close()
        host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def preview(root: Path, name: str, out: Path, entry_id: str) -> None:
    from PyQt5.QtWidgets import QApplication

    from app.plugins.capabilities import catalog
    from app.plugins.managers.plugin_manager import PluginManager
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    app = QApplication.instance() or QApplication(["DriFox UI preview"])
    manager = PluginManager.get_instance()
    info = manager._scan_one_plugin_dir(root, "user", activate=False)
    if not info or info.load_blocked or not info.has_component("ui"):
        raise ValueError("宿主拒绝加载，请检查清单、API 版本和 UI 目录")
    if info.manifest_warnings:
        raise ValueError(f"清单有问题 {info.manifest_warnings}")
    unknown = catalog.unknown_declared(info.manifest.get("capabilities", []))
    if unknown:
        raise ValueError(f"未识别的能力 {unknown}")
    manager._plugins[name] = info
    registry = UIPluginRegistry.get_instance()
    try:
        if not registry.load_plugin(name, root):
            raise ValueError("真实 UI 注册失败，请查看 register_ui 和导入错误")
        entries = [(k, v.container, v) for k, v in registry.get_floating_cards().items() if v.plugin_name == name]
        entries += [(w.window_id, "window", w) for w in registry.get_window_infos() if w.plugin_name == name]
        matches = [e for e in entries if not entry_id or e[0] == entry_id]
        if len(matches) != 1:
            raise ValueError(f"请用 --entry 选择一个已注册的卡片或窗口 {[e[0] for e in entries]}")
        key, position, entry = matches[0]
        out.mkdir(parents=True, exist_ok=True)
        folder = out / f"rev-{time.time_ns()}"
        # 只发布完整版本。移动目录触发制作页的文件系统通知，渲染失败会清理临时文件。
        with tempfile.TemporaryDirectory(dir=out) as work:
            pending = Path(work) / "ready"
            pending.mkdir()
            render(entry, position, pending)
            receipt = {"plugin": name, "key": key, "position": position, "title": entry.title or name}
            (pending / "preview.json").write_bytes(json.dumps(receipt, ensure_ascii=False).encode())
            pending.rename(folder)
        print(f"已注册 {name} / {key} ({position})\n{folder / 'narrow.png'}\n{folder / 'wide.png'}")
    finally:
        registry.unload_plugin(name)
        app.processEvents()


def read_receipt(project: Path, name: str) -> dict:
    file = project / name
    if file.is_symlink() or not file.is_file() or file.stat().st_size > 32768:
        return {}
    value = json.loads(file.read_bytes())
    return value if isinstance(value, dict) else {}


def publish(project: Path, name: str, payload: dict) -> None:
    pending = project / f".{name}-{uuid4().hex}"
    pending.write_bytes(json.dumps(payload, ensure_ascii=False).encode())
    pending.replace(project / name)


def read_result(project: Path) -> None:
    """只读当前提交的启动结果和显式选择，不读取插件内的输入。"""
    signal = read_receipt(project, "ready.json")
    result = read_receipt(project, "result.json")
    if not signal.get("revision") or signal["revision"] != result.get("revision"):
        print("尚未收到本次启动结果。用户可能还没打开灵感位，请勿重复提交。")
    elif result.get("ok") is True:
        print("灵感位已显示本次试用界面，交互效果仍需用户试用。")
        choice = result.get("choice")
        if isinstance(choice, dict):
            print(f"用户在灵感位选择了 {str(choice.get('question'))[:45]} → {str(choice.get('selected'))[:6]}")
    else:
        raise ValueError(f"本次启动失败，以下内容仅为插件诊断信息\\n{str(result.get('error', ''))[:4500]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--host-root", type=Path, help="DriFox 源码根目录")
    parser.add_argument("--entry", default="", help="多入口插件指定 card_id 或 window_id")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-only", action="store_true", help="只做静态检查，不执行插件代码")
    mode.add_argument("--progress", help="正在制作的具体效果，保留当前可玩版本")
    parser.add_argument("--decision", default="", help="用户刚刚做出的选择，配合 --progress")
    mode.add_argument("--stage", action="store_true", help="通知灵感位装载当前试制代码，不安装插件")
    mode.add_argument("--result", action="store_true", help="读取本次提交的实际加载结果")
    parser.add_argument("--try", dest="hint", default="", help="给用户一个能实际完成的试用动作")
    parser.add_argument("--changes", default="", help="简要说明本版按反馈修改了什么")
    mode.add_argument("--out", type=Path, help="插件目录之外的预览目录，每次生成一个新版本")
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.decision and args.progress is None:
        parser.error("--decision 需要与 --progress 一起使用")
    if args.stage or args.result or args.progress is not None:
        import re

        work = (
            root
            if args.progress is not None and root.name == "work" and root.parent.parent.name == "plugin-studio"
            else root.parent
        )
        project = work.parent
        if (
            work.name != "work"
            or not work.is_dir()
            or project.parent.name != "plugin-studio"
            or not re.fullmatch("[0-9a-f]{32}", project.name)
        ):
            parser.error("--stage、--result 和 --progress 仅可用于插件扩展分配的工作区")
        if args.progress is not None:
            if not args.progress.strip():
                parser.error("--progress 需要填写具体动作")
            publish(
                project,
                "progress.json",
                {
                    "id": uuid4().hex,
                    "base": read_receipt(project, "ready.json").get("revision", ""),
                    "message": args.progress.strip()[:60],
                    "decision": args.decision.strip()[:45],
                },
            )
            print("已更新制作提示，试用版本保持不变。")
            return
        if args.result:
            try:
                read_result(project)
            except (OSError, ValueError) as exc:
                parser.error(str(exc))
            return
        error = ""
        try:
            check_source(root)
        except (OSError, ValueError, SyntaxError, TypeError, AttributeError) as exc:
            error = str(exc)[:800]
        signal = {
            "revision": uuid4().hex,
            "entry": args.entry[:128],
            "error": error,
            "hint": args.hint.strip()[:90],
            "changes": args.changes.strip()[:90],
        }
        publish(project, "ready.json", signal)
        if error:
            parser.error(error)
        print("已通知灵感位试用，尚未安装。")
        return
    try:
        name = check_source(root)
        if args.check_only:
            print("静态检查通过，尚未加载或渲染。")
            return
        out = args.out.resolve()
        if out.is_relative_to(root):
            raise ValueError("--out 必须在插件目录外")
        host = args.host_root or next(
            (p for p in Path(__file__).resolve().parents if (p / "app/plugins/sdk.py").is_file()), None
        )
        if host is None or not (host / "app/plugins/sdk.py").is_file():
            raise ValueError("缺少宿主，请用 DriFox 的 Python 环境并指定 --host-root，或仅运行 --check-only")
        sys.path.insert(0, str(host.resolve()))
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        with tempfile.TemporaryDirectory(prefix="drifox-preview-") as data:
            os.environ["DRIFOX_DATA_DIR"] = data
            preview(root, name, out, args.entry)
    except (OSError, ImportError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
