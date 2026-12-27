"""离屏核验指定社区独立卡片的宿主代理、子进程首帧及换代。其它插件只读清单。"""

import argparse
import ast
import json
import os
import sys
import time
from pathlib import Path

from tools.eol_guard import write_text_keep_eol


def inventory(root):
    for manifest in sorted((root / "plugins").glob("*/.drifox-plugin/plugin.json")):
        data = json.loads(manifest.read_bytes())
        path = manifest.parents[1]
        entry = path / "ui/__init__.py"
        row = dict(name=path.name, components=[k for k, v in data.get("components", {}).items() if v])
        if entry.exists():
            row["ui"] = "process" if "ui_process" in data else "host"
            imports = set()
            registrations = set()
            for file in entry.parent.rglob("*.py"):
                source = file.read_text(encoding="utf-8-sig")
                if "app.plugins.sdk" not in source and "register_" not in source:
                    continue
                try:
                    tree = ast.parse(source)
                except SyntaxError:
                    row.setdefault("unparsed", []).append(str(file.relative_to(path)))
                    continue
                for item in ast.walk(tree):
                    if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute):
                        method = item.func.attr
                        if method.startswith("register_") and method != "register_ui":
                            registrations.add(method.removeprefix("register_"))
                    if isinstance(item, ast.ImportFrom) and item.module == "app.plugins.sdk":
                        imports.update(alias.name for alias in item.names)
                    elif isinstance(item, ast.Import) and any(a.name == "app.plugins.sdk" for a in item.names):
                        imports.add("*")
            row["registration"] = sorted(registrations)
            row["legacy_import"] = sorted(imports)
            row["requires_host_registration"] = sorted(
                set(row["registration"]) - {"floating_card", "window", "welcome_tab"}
            )
            row["capabilities"] = len(data.get("capabilities", []))
        yield row


def verify(app, path, output):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.loaders.isolated_ui import mount
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    name = path.name
    spec = json.loads((path / ".drifox-plugin/plugin.json").read_bytes())["ui_process"]
    mount(registry, name, path, spec)
    controller = registry._isolated_ui[name]
    assert not controller.snapshot()["pending"] and not controller.snapshot()["generation"]
    if spec.get("tabs"):
        render = registry.get_welcome_tabs()[name].render_func
        try:
            for dark in (True, False):
                assert render({"is_dark": dark}) == "加载中…"
                deadline = time.monotonic() + 8
                while render.jobs:
                    assert time.monotonic() < deadline
                    app.processEvents()
                    time.sleep(0.005)
                html = render({"is_dark": dark})
                assert html and html not in ("加载中…", "插件进程不可用"), name
            assert "_drifox_remote_ui" not in sys.modules
            return dict(themes=2, generation=controller.snapshot()["generation"])
        finally:
            registry.unload_plugin(name)
    widget = registry._floating_cards[name].widget_class()

    def frame(generation):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.processEvents()
            if controller.snapshot()["error"]:
                raise RuntimeError(controller.snapshot()["error"])
            if widget._generation == generation and widget._frame is not None:
                assert not widget._frame.isNull()
                return
            time.sleep(0.005)
        raise TimeoutError(name)

    try:
        widget.resize(600, 460)
        widget.show_card()
        frame(1)
        assert widget._frame.save(str(output / f"{name}.png"))
        QTest.keyClick(widget, Qt.Key_Right)
        QTest.qWait(400)
        with controller._calls:
            state = controller._current.call("dump")
        mount(registry, name, path, spec)
        frame(2)
        if state is not None:
            with controller._calls:
                assert controller._current.call("dump") == state
        assert "_drifox_remote_ui" not in sys.modules
        return dict(first_frame=True, generation=widget._generation, state_restored=state is not None)
    finally:
        widget.hide()
        registry.unload_plugin(name)
        widget.deleteLater()
        app.processEvents()


def check_strict(root, rows):
    """核对真实 UI 注册入口。额外拦截 exec，防止策略回归导致测试直接运行社区代码。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    plugins = (root / "plugins").resolve()
    attempted = []

    def guard(event, args):
        if event == "exec" and Path(args[0].co_filename).is_relative_to(plugins):
            attempted.append(args[0].co_filename)
            raise PermissionError("验证时禁止宿主执行社区代码")

    sys.addaudithook(guard)
    os.environ["DRIFOX_REQUIRE_ISOLATED_UI"] = "1"
    for row in rows:
        if row.get("ui") == "host":
            name = row["name"]
            assert not registry.load_plugin(name, plugins / name)
            assert not registry.is_loaded(name) and not attempted
            row["strict_rejected"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--cards", nargs="*", default=[])
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    rows = list(inventory(args.root))
    if args.cards or args.strict:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PyQt5.QtWidgets import QApplication

        from drifox_zero import configure

        configure(Path(__file__).resolve().parents[1], mode="ui-preview")
        app = QApplication([])
        if args.strict:
            check_strict(args.root, rows)
        for name in args.cards:
            row = next(item for item in rows if item["name"] == name)
            assert row["ui"] == "process"
            row["verified"] = verify(app, args.root / "plugins" / name, args.artifacts)
            print(name, row["verified"])
    write_text_keep_eol(args.artifacts / "inventory.json", json.dumps(rows, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
