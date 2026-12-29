"""比较三种启动方式的原生 Qt 布局、组件注册和差异探测耗时。"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def prepare(project, root):
    subprocess.run(["git", "init", "-q", "-b", "main", str(root / "test-repo")], check=True, timeout=10)
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    yield


def measure(action):
    expected = action()
    samples = []
    for _ in range(50):
        start = time.perf_counter_ns()
        assert action() == expected
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(sorted(samples)[47], 3),
        "missing": expected,
    }


def exercise_panels(tm, chat, registry, root):
    """离屏点按原生控件。反复重新挂载工作树，再打开分享记录。"""
    from collections.abc import Callable
    from typing import cast

    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget

    # Qt5 的存根把 C++ 命名空间函数误标为实例方法，运行时 QTest 不能实例化。
    mouse_click = cast(Callable[[QWidget, Qt.MouseButton], None], QTest.mouseClick)

    def click(widget: QWidget):
        assert widget.isVisible() and widget.isEnabled()
        mouse_click(widget, Qt.MouseButton.LeftButton)

    def wait_for(check, action):
        end = time.monotonic() + 5
        while not check():
            if time.monotonic() >= end:
                raise TimeoutError(action)
            yield 20

    key = "worktree-manager"
    for name in (key, "share-history"):
        assert registry.ensure_plugin_loaded(name, root / "plugins" / name)
    tm.resize(1220, 800)
    tm.set_workbench_visible(False)
    registry.hide_floating_card_globally(key)
    tm._tab_panel.set_collapsed(True)
    tm._on_sidebar_toggled(True, animate=False)
    yield 150
    widths = []
    for _ in range(3):
        old = chat._branch_widget
        assert old is not None
        registry.unload_plugin(key)
        assert chat._branch_widget is None and old.isHidden()
        assert registry.ensure_plugin_loaded(key, root / "plugins" / key)
        chip = chat._branch_widget
        assert chip is not None and chip is not old
        yield from wait_for(lambda: chip.isVisible() and chip.text() == "main", "工作树分支未就绪")
        click(chip)
        menu = next(w for w in chip.findChildren(QWidget) if w.objectName() == "branchMenuPopup" and w.isVisible())
        click(menu.manage)
        yield from wait_for(
            lambda: (
                (page := registry.get_floating_card_widget(key)) is not None
                and page.isVisible()
                and tm._global_left_wrapper.width() > 60
            ),
            "工作树左侧面板未展开",
        )
        page = registry.get_floating_card_widget(key)
        assert tm._global_left_wrapper.isAncestorOf(page) and page._current_project == chat._current_project
        yield 320
        assert page.isVisible() and page._close_btn.isVisible()
        widths.append(tm._global_left_wrapper.width())
        if len(widths) == 3:
            tm.grab().save(str(root / "stage-worktree.png"))
        click(page._close_btn)
        yield from wait_for(lambda: not page.isVisible(), "工作树未关闭")
    assert tm.open_workbench_tab("share-history")
    share = tm.workbench_panel._plugin_widgets["share-history"]
    yield from wait_for(lambda: share.isVisible() and share._refresh_btn.isEnabled(), "分享记录未就绪")
    yield 450
    assert tm.workbench_panel.current_tab_id() == "share-history" and share.visibleRegion().boundingRect().width() > 100
    tm.grab().save(str(root / "stage-share.png"))
    return {"worktree_widths": widths, "share_history": True}


def drive(app, root):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.distribution import bundled

    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry
    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.foundation.utils.app_paths import get_app_data_dir
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from tools.eol_guard import write_text_keep_eol

    host = PluginHostService.get_instance()
    while not (
        (tm := TabManagerWindow.get_instance())
        and (chat := tm.get_current_window())
        and chat.isVisible()
        and host._plugin_watcher_started
        and not host._watcher_suppressed()
    ):
        yield 100
    yield 800
    pm = PluginManager.get_instance()
    ui = UIPluginRegistry.get_instance()
    reg = CapabilityRegistry.get_instance()
    graph = reg.dependency_snapshot()
    inventory = {
        "plugins": sorted(p.name for p in pm.list_plugins()),
        "enabled": sorted(p.name for p in pm.get_enabled_plugins()),
        "providers": sorted(ProviderRegistry.get_instance().names()),
        "tools": sorted(t.name for t in ToolRegistry.get_instance().list()),
        "commands": sorted(ui.get_ui_commands()),
        "ui_plugins": sorted(ui.list_loaded_plugins()),
        "modules": sorted(ui.list_ui_module_ids()),
        "welcome": sorted(ui.get_welcome_tabs()),
        "renderers": sorted(ui.get_all_fence_renderers()),
        "tags": sorted(ui.get_registered_tag_names()),
        "buttons": sorted(item.button_id for item in ui.get_input_buttons()),
        "footer_actions": sorted(item.action_id for item in ui.get_footer_actions()),
        "footer_stats": sorted(item.stat_id for item in ui.get_footer_stats()),
        "sidebar": sorted(item.item_id for item in ui.get_sidebar_items()),
        "titlebar": sorted(item.tab_id for item in ui.get_titlebar_tabs()),
        "workbench": sorted(item.page_id for item in ui.get_workbench_tabs()),
        "windows": sorted(item.window_id for item in ui.get_window_infos()),
        "settings_cards": sorted(item.card_id for item in ui.get_settings_cards()),
        "settings_tabs": sorted(item.tab_id for item in ui.get_settings_tabs()),
        "cards": sorted(ui.get_floating_cards()),
        "slots": sorted(f"{p.name}/{slot}" for p in pm.list_plugins() for slot in ui.get_plugin_ui_slots(p.name)),
        "published": sorted(r["surface"] + "/" + r["id"] for r in graph["services"]),
    }
    result = {"inventory": inventory, "probe": measure(lambda: host._detect_unloaded_components(pm))}
    # 首屏的分支来自实际 Git 目录。无仓库时新版会正确隐藏原本未检测就显示的 main。
    chat._current_workdir[chat._current_project] = str(root / "test-repo")
    chat._update_branch()
    while not (chat._branch_widget.isVisible() and chat._branch_widget.text() == "main"):
        yield 20
    tm.resize(1220, 800)
    yield 160
    tm.grab().save(str(root / "stage-chat.png"))
    assert isinstance(chat, OpenAIChatToolWindow) and tm._tab_panel.isVisible()
    preview = "--zero-preview" in sys.argv
    assert ("zero_desktop" in bundled()) == (preview or "--zero-desktop" in sys.argv)
    expected_root = root / "home/.drifox-zero-preview" if preview else root / "data"
    assert get_app_data_dir().resolve() == expected_root.resolve()
    box = chat.input_area
    assert box.isVisible() and box.send_btn.isVisible()
    box.insertPlainText("保留我的草稿")
    result["layout"] = {}
    for widget in (tm, tm._tab_panel, chat, box, box.send_btn):
        rect = widget.geometry()
        result["layout"][type(widget).__name__] = rect.getRect()
    tm.resize(820, 640)
    yield 180
    # 拍摄完成态，而非某一帧渐变。忙时 Qt 的最后一帧可能晚于标称时长。
    button = box.send_btn
    while button._fade.state() == button._fade.Running:
        yield 16
    assert button._send_enabled and button._activation == 1
    assert box.toPlainText() == "保留我的草稿"
    tm.grab().save(str(root / "stage-compact.png"))
    result["panels"] = yield from exercise_panels(tm, chat, ui, root)
    assert box.toPlainText() == "保留我的草稿"
    write_text_keep_eol(root / "result.json", json.dumps(result, ensure_ascii=False))


def compare(original, rebuilt, reference: Path, candidate: Path):
    """以旧版实测记录为参照，三种入口共用同一检查，不能一起丢了功能还相互通过。"""
    assert rebuilt["layout"] == original["layout"], (candidate, rebuilt["layout"], original["layout"])
    assert rebuilt["probe"]["missing"] == original["probe"]["missing"]
    images = ("stage-chat.png", "stage-compact.png")
    for image in images:
        expected = (reference / image).read_bytes()
        assert expected and (candidate / image).read_bytes() == expected, (candidate, image)
    inventory = original["inventory"]
    assert inventory.keys() == rebuilt["inventory"].keys()
    additions = {}
    for key, items in inventory.items():
        values = rebuilt["inventory"][key]
        missing = sorted(set(items) - set(values))
        assert not missing, (candidate, key, missing)
        if key not in {"plugins", "enabled", "published"}:
            assert items == values, (candidate, key, items, values)
        if extra := sorted(set(values) - set(items)):
            additions[key] = extra
    return {
        "matching_images": list(images),
        "layout": rebuilt["layout"],
        "counts": {key: len(items) for key, items in rebuilt["inventory"].items()},
        "added": additions,
        "probe": rebuilt["probe"],
        "panels": rebuilt.get("panels"),
    }


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.eol_guard import write_text_keep_eol
    from tools.verify_zero_reload import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, default=Path(".perf_out/zero-desktop/parity"))
    parser.add_argument("--baseline", type=Path, help="旧版本同环境生成的 result.json 和两张截图所在目录")
    args = parser.parse_args()
    modes = ("desktop", "zero-desktop", "zero-preview")
    if args.baseline and args.baseline.resolve() in {(args.artifacts / m).resolve() for m in modes}:
        parser.error("请使用独立输出目录，避免覆盖旧版记录")
    results = {}
    for mode in modes:
        results[mode] = verify(
            args.artifacts / mode,
            scenario=prepare,
            zero_desktop=mode == "zero-desktop",
            zero_preview=mode == "zero-preview",
        )
    reference = args.artifacts / "desktop"
    original = results["desktop"]
    for mode in modes[1:]:
        compare(original, results[mode], reference, args.artifacts / mode)
    if args.baseline:
        reference = args.baseline
        original = json.loads((reference / "result.json").read_text(encoding="utf-8"))
    report = {
        "reference": str(reference),
        "reference_probe": original["probe"],
        "modes": {mode: compare(original, results[mode], reference, args.artifacts / mode) for mode in modes},
    }
    write_text_keep_eol(args.artifacts / "comparison.json", json.dumps(report, ensure_ascii=False, indent=2))
    for mode, record in report["modes"].items():
        print(mode, record["counts"], record["probe"], flush=True)


if __name__ == "__main__":
    main()
