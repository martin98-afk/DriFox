"""交替启动原版与 Zero 原生 Qt。复用同一引擎、解释器和离屏环境，逐次使用空目录。"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def prepare(project, root, *, animation, interactions=False):
    if not animation:
        from tools.eol_guard import write_text_keep_eol

        write_text_keep_eol(root / "data/app.config", json.dumps({"UI": {"StartupAnimation": "off"}}))
    if interactions:
        (root / "tools/perf").mkdir(exist_ok=True)
        shutil.copy2(project / "tools/perf/qt_interactions.py", root / "tools/perf/qt_interactions.py")
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    yield


def drive(app, root):
    """在界面自己的事件循环中观察输入框，不提前导入窗口模块或主动构建插件。"""
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QKeyEvent

    from tools.eol_guard import write_text_keep_eol

    start = int(os.environ["DRIFOX_VERIFY_START_NS"])

    def elapsed():
        return round((time.perf_counter_ns() - start) / 1e6, 3)

    assert app.platformName() == "offscreen"
    result = {}
    box = None
    while "ui_ms" not in result or "input_ms" not in result:
        module = sys.modules.get("plugins.qt_frontend.widgets.tab_manager_window")
        tm_type = getattr(module, "TabManagerWindow", None)
        tm = tm_type and tm_type.get_instance()
        chat = tm and tm.get_current_window()
        if tm is not None and chat:
            # 动画会让主窗口在界面插件已完成加载后仍保持隐藏，两个时间点要独立观察。
            if "ui_ms" not in result and not getattr(chat, "_welcome_build_hold", False):
                module = sys.modules.get("plugins.qt_frontend.ui_plugin_registry")
                registry = getattr(module, "UIPluginRegistry", None)
                loaded = registry and registry.get_instance().list_loaded_plugins()
                if loaded:
                    result.update(ui_ms=elapsed(), ui_plugins=sorted(loaded))
            if "input_ms" not in result and tm.isVisible() and chat.isVisible():
                box = chat.input_area
                if box.isVisible() and box.isEnabled() and not box.isReadOnly():
                    assert not box.toPlainText()
                    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                        key = QKeyEvent(kind, Qt.Key.Key_Z, Qt.KeyboardModifier.NoModifier, "z")
                        app.sendEvent(box, key)
                    yield 0
                    assert box.toPlainText() == "z"
                    result["input_ms"] = elapsed()
        yield 5

    # 等待预热与工具注册完成。分批重复读取，避免单次计时器误差主导结果。
    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    host = PluginHostService.get_instance()
    while not host._plugin_watcher_started or host._watcher_suppressed():
        yield 50
    yield 800
    pm = PluginManager.get_instance()
    result["tools"] = sorted(t.name for t in ToolRegistry.get_instance().list())
    assert result["ui_plugins"] == sorted(UIPluginRegistry.get_instance().list_loaded_plugins())
    assert result["tools"] and box is not None and box.toPlainText() == "z"
    expected = host._detect_unloaded_components(pm)
    samples = []
    for _ in range(7):
        before = time.perf_counter_ns()
        for _ in range(50):
            current = host._detect_unloaded_components(pm)
            assert current == expected
        samples.append(round((time.perf_counter_ns() - before) / 50e6, 5))
        yield 5
    result.update(probe_ms=statistics.median(samples), batches_ms=samples, missing=expected)
    if (root / "tools/perf/qt_interactions.py").is_file():
        from tools.perf.qt_interactions import measure

        result.update((yield from measure(app)))
    write_text_keep_eol(root / "result.json", json.dumps(result, ensure_ascii=False))


def summarize(rows, metric):
    def group(name):
        values = [row[metric] for row in rows if row["mode"] == name]
        return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values)}

    original, zero = group("original"), group("zero")
    noise = max(g["max"] - g["min"] for g in (original, zero))
    diff = zero["median"] - original["median"]
    result = {"original": original, "zero": zero, "snr": abs(diff) / noise if noise else None}
    if noise and abs(diff) >= 2 * noise and all(g["max"] - g["min"] <= g["median"] * 0.3 for g in (original, zero)):
        result["delta_pct"] = round(100 * diff / original["median"], 1)
    return result


def snapshot(project, target, revision):
    """在计时之前固定两份应用源码，运行时不切换当前工作树。"""
    old = target / "original"
    current = target / "zero"
    archive = target / "source.tar"
    subprocess.run(
        ["git", "archive", "-o", str(archive), revision, "--", "main.py", "plugins"], cwd=project, check=True
    )
    with tarfile.open(archive) as source:
        source.extractall(old, filter="data")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", "node_modules", ".pytest_cache")
    shutil.copytree(project / "plugins", current / "plugins", ignore=ignore)
    shutil.copy2(project / "main.py", current / "main.py")
    return {"original": old, "zero": current}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="本地受信的原版 Git 提交")
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--zero-baseline", action="store_true", help="旧版本也通过 --zero-desktop 启动")
    parser.add_argument("--interactions", action="store_true", help="验证键入、历史切换和插件搜索")
    parser.add_argument("--no-animation", action="store_true", help="只在两组临时配置里关闭启动动画")
    parser.add_argument("--artifacts", type=Path, default=Path(".perf_out/zero-desktop/startup"))
    args = parser.parse_args()
    if args.pairs < 5:
        parser.error("每组至少五轮")
    project = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(project))
    from tools.eol_guard import write_text_keep_eol
    from tools.perf.measure_gate import collect
    from tools.verify_zero_reload import verify

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=project, text=True).strip()

    baseline = git("rev-parse", "--verify", "--end-of-options", args.baseline + "^{commit}")
    args.artifacts.mkdir(parents=True, exist_ok=True)
    rows = []
    report = {
        "original": baseline,
        "head": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain")),
        "python": sys.version,
        "data": "empty temporary profile per launch, project pyc cold, shared interpreter dependencies",
        "animation": "off" if args.no_animation else "default",
        "zero_baseline": args.zero_baseline,
        "interactions": args.interactions,
        "runs": rows,
    }

    def save():
        write_text_keep_eol(args.artifacts / "timing.json", json.dumps(report, ensure_ascii=False, indent=2))

    def scenario(project, root):
        return prepare(project, root, animation=not args.no_animation, interactions=args.interactions)

    with tempfile.TemporaryDirectory(prefix="drifox-timing-") as directory:
        sources = snapshot(project, Path(directory), baseline)
        for index in range(args.pairs):
            order = ("original", "zero") if index % 2 == 0 else ("zero", "original")
            for mode in order:
                gate = collect()
                env = {k: v for k, v in gate.items() if k not in ("test_instances", "user_apps")}
                if gate["level"] == "STOP":
                    raise RuntimeError(env)
                result = verify(
                    application_root=sources[mode], scenario=scenario, zero_desktop=args.zero_baseline or mode == "zero"
                )
                inventory = ["tools", "ui_plugins", "missing"]
                if args.interactions:
                    inventory.append("search_results")
                for key in inventory:
                    if (key != "missing" and not result[key]) or report.setdefault(key, result[key]) != result[key]:
                        raise ValueError(f"{mode} 第 {index + 1} 轮组件清单异常 {key} {result[key]}")
                    del result[key]
                rows.append(dict(mode=mode, pair=index + 1, env=env, **result))
                print(index + 1, mode, env["level"], result, flush=True)
                save()
    metrics = ["input_ms", "ui_ms", "probe_ms"]
    if args.interactions:
        metrics.extend(("key_ms", "switch_ms", "clear_ms", "search_ms"))
    report["metrics"] = {key: summarize(rows, key) for key in metrics}
    save()
    print(json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    main()
