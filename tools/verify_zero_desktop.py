"""比较三种启动方式的原生 Qt 布局、组件注册和差异探测耗时。"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def prepare(project, root):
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
    assert box.toPlainText() == "保留我的草稿"
    tm.grab().save(str(root / "stage-compact.png"))
    write_text_keep_eol(root / "result.json", json.dumps(result, ensure_ascii=False))


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.verify_zero_reload import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, default=Path(".perf_out/zero-desktop/parity"))
    args = parser.parse_args()
    outputs = {}
    for mode in ("desktop", "zero-desktop", "zero-preview"):
        data = verify(
            args.artifacts / mode,
            scenario=prepare,
            zero_desktop=mode == "zero-desktop",
            zero_preview=mode == "zero-preview",
        )
        outputs[mode] = data
        print(mode, {k: len(v) for k, v in data["inventory"].items()}, data["probe"], data["layout"], flush=True)
    original = outputs["desktop"]
    for mode in ("zero-desktop", "zero-preview"):
        rebuilt = outputs[mode]
        assert rebuilt["layout"] == original["layout"], (mode, rebuilt["layout"], original["layout"])
        assert rebuilt["probe"]["missing"] == original["probe"]["missing"]
        for image in ("stage-chat.png", "stage-compact.png"):
            expected = (args.artifacts / "desktop" / image).read_bytes()
            assert expected and (args.artifacts / mode / image).read_bytes() == expected, (mode, image)
        for key, items in original["inventory"].items():
            values = rebuilt["inventory"][key]
            missing = sorted(set(items) - set(values))
            assert not missing, (mode, key, missing)
            if key not in {"plugins", "enabled", "published"}:
                assert items == values, (mode, key, items, values)


if __name__ == "__main__":
    main()
