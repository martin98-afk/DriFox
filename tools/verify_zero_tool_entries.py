"""在临时发行副本中测启动、首次工具执行、真实保存和闲置内存。"""

import json
import shutil
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def prepare(project, root):
    from tools.eol_guard import write_text_keep_eol as write

    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    (root / "tools/perf").mkdir(exist_ok=True)
    shutil.copy2(project / "tools/perf/benchmark_core.py", root / "tools/perf/benchmark_core.py")
    desktop = root / "plugins/qt_frontend/desktop.py"
    source = desktop.read_text(encoding="utf-8")
    mark = '        _smark("first_chat_window", level="info")'
    assert source.count(mark) == 1
    write(desktop, source.replace(mark, mark + "\n        chat_window._probe_built_at = time.perf_counter()"))
    loader = root / "plugins/tool_runtime/loaders/plugin_tool_loader.py"
    source = loader.read_text(encoding="utf-8")
    mark = "                new_tools = _run_register(registry, plugin_name, py_path, Path(root), root_tracker)"
    assert source.count(mark) == 1
    write(
        loader,
        source.replace(
            mark,
            """                import time
                begin = time.perf_counter()
"""
            + mark
            + """
                _probe_costs.append((py_path.name, (time.perf_counter() - begin) * 1000))""",
        )
        + "\n_probe_costs = []\n",
    )
    # 仅验证副本加速空闲时钟。两组均运行相同的调用和等待。
    demand = root / "plugins/tool_runtime/loaders/_deferred_tools.py"
    if demand.exists():
        source = demand.read_text(encoding="utf-8")
        write(demand, source.replace("_IDLE_SECONDS = 60.0", "_IDLE_SECONDS = 0.3"))
    write(root / "start", str(time.perf_counter()))
    yield


def drive(app, root):
    import sys
    from concurrent.futures import ThreadPoolExecutor

    from PyQt5.QtCore import QTimer, Qt
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.extension_host.host import PluginHostService
    from plugins.tool_runtime.execution.workspace import executor_for
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from tools.eol_guard import write_text_keep_eol as write

    start = float((root / "start").read_text())
    clock = time.perf_counter
    metrics = {}
    registry = ToolRegistry.get_instance()
    host = PluginHostService.get_instance()
    chat = None
    for _ in range(500):
        tm = TabManagerWindow.get_instance()
        chat = tm.get_current_window() if tm is not None else None
        if chat is not None and chat.isVisible():
            break
        yield 10
    assert chat is not None and chat.isVisible()
    metrics["window_ms"] = round((chat._probe_built_at - start) * 1000, 2)
    metrics["visible_ms"] = round((clock() - start) * 1000, 2)
    import psutil

    from tools.perf.benchmark_core import footprint_mb

    proc = psutil.Process()

    def memory(stage):
        if sys.platform == "darwin":
            metrics[stage + "_footprint_mib"] = round(footprint_mb(), 2)
            metrics[stage + "_child_footprint_mib"] = round(
                sum(footprint_mb(child.pid) for child in proc.children(recursive=True)), 2
            )
        metrics[stage + "_rss_mib"] = round(proc.memory_info().rss / 1048576, 2)
        metrics[stage + "_children_mib"] = round(
            sum(child.memory_info().rss for child in proc.children(recursive=True) if child.is_running()) / 1048576, 2
        )

    memory("visible")
    for _ in range(500):
        if registry.get("todoread") and host._plugin_watcher_started and not host._watcher_suppressed():
            break
        yield 20
    assert registry.get("todoread") and host._plugin_watcher_started
    metrics["ready_ms"] = round((clock() - start) * 1000, 2)
    yield 500
    memory("idle")
    executor = executor_for(chat.backend.tool_executor.scope_id)
    assert executor
    sid = chat.backend.selected_session_id

    def invoke(tool, **args):
        t = clock()
        result = executor._execute_registered_tool(registry.get(tool), args, sid)()
        assert result.success, (tool, result.error)
        return round((clock() - t) * 1000, 3)

    chat.input_area.insertPlainText("保留这份草稿")
    file_tool = registry.get("read")
    assert file_tool and file_tool.impl
    cache = file_tool.impl.__globals__.get("_V2_CACHE", {})
    metrics["lsp_before"] = "lsp" in executor._builtin_tools._tools
    metrics["engines_before"] = len(cache)
    metrics["scoped"] = sorted({entry.source for entry in registry.list() if getattr(entry, "_entry_binding", None)})
    metrics["scope_count"] = len(
        {id(entry._entry_binding) for entry in registry.list() if getattr(entry, "_entry_binding", None)}
    )
    deferred = {
        getattr(reg.impl, "__globals__")["__drifox_demand__"]
        for reg in registry.list()
        if "__drifox_demand__" in getattr(reg.impl, "__globals__", {})
    }
    from plugins.tool_runtime.loaders import plugin_tool_loader

    entries = getattr(plugin_tool_loader, "_probe_costs")
    costs = [cost for _, cost in entries]
    assert costs
    metrics["slow_entries"] = sorted(entries, key=lambda row: -row[1])[:5]
    metrics["registration_ms"] = round(sum(costs), 2)
    metrics["slowest_entry_ms"] = round(max(costs), 2)
    metrics["registrations"] = len(costs)
    metrics["plugins"] = sorted(
        {reg.source for reg in registry.list() if "__drifox_demand__" in getattr(reg.impl, "__globals__", {})}
    )
    metrics["deferred_modules"] = len(deferred)
    metrics["deferred_functions"] = sum(d.snapshot()[0] for d in deferred)
    modules = [d for d in deferred if hasattr(d, "module_state") and d.module_state()[0]]
    metrics["module_count"] = len(modules)
    assert not any(d.module_state()[1] for d in modules)
    metrics["before_calls"] = sum(d.snapshot()[1] for d in deferred)
    with ThreadPoolExecutor(1) as worker:
        for label, tool, args in (
            ("todo", "todoread", {}),
            ("read", "read", {"path": str(root / "main.py")}),
            ("read_again", "read", {"path": str(root / "main.py")}),
            ("lsp", "lsp", {"path": str(root / "main.py"), "operation": "listServers"}),
        ):
            if tool == "lsp":
                assert metrics["lsp_before"] == ("lsp" in executor._builtin_tools._tools)
            task = worker.submit(invoke, tool, **args)
            while not task.done():
                yield 2
            metrics[label + "_ms"] = task.result()
    metrics["after_calls"] = sum(d.snapshot()[1] for d in deferred)
    metrics["engines_after"] = len(cache)
    assert "lsp" in executor._builtin_tools._tools
    memory("used")
    target = root / "plugins/system-core/tools/task_tools.py"
    source = target.read_text(encoding="utf-8")
    pulses = []
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(lambda: pulses.append(clock()))
    timer.start(2)
    times, gaps, kept = [], [], []
    try:
        for i in range(6):
            old = registry.get("read")
            label = f"查看待办{i}"
            begin = clock()
            pulses[:] = [begin]
            write(target, source.replace('cn_name="查看待办"', f'cn_name="{label}"'))
            current = None
            for _ in range(1000):
                current = registry.get("todoread")
                if current is not None and current.cn_name == label:
                    break
                yield 5
            assert current is not None and current.cn_name == label
            pulses.append(clock())
            times.append(round((pulses[-1] - begin) * 1000, 2))
            gaps.append(round(1000 * max(b - a for a, b in zip(pulses, pulses[1:])), 2))
            kept.append(old is registry.get("read"))
            invoke("todoread")
            yield 60
    finally:
        timer.stop()
    assert "保留这份草稿" in chat.input_area.toPlainText()
    if metrics["scoped"]:
        assert all(kept)
        assert not metrics["lsp_before"]
        assert metrics["engines_before"] == 0 and metrics["engines_after"] == 1
    metrics.update(saved_ms=times, gaps_ms=gaps, retained=kept)
    yield 800
    memory("settled")
    if sys.platform in ("darwin", "linux"):
        import resource

        unit = 1048576 if sys.platform == "darwin" else 1024
        metrics["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit, 2)
    metrics["after_idle"] = sum(d.snapshot()[1] for d in deferred)
    if deferred:
        assert metrics["before_calls"] == metrics["after_idle"] == 0
        assert metrics["after_calls"] > 0
        with ThreadPoolExecutor(1) as worker:
            task = worker.submit(invoke, "read", path=str(root / "main.py"))
            while not task.done():
                yield 2
            metrics["reactivation_ms"] = task.result()
        assert sum(d.snapshot()[1] for d in deferred) > 0
    if metrics["scoped"]:
        report = executor._execute_registered_tool(
            registry.get("plugin_inspect"), {"action": "detail", "plugin": "system-core"}, sid
        )()
        assert report.success, report.error
        metrics["active"] = sorted(row["entry"] for row in report.data["active_tool_entries"])
        assert metrics["active"] == ["file_tools", "task_tools"]
        metrics["mcp_before"] = "mcp" in sys.modules
        timer.start(2)
        pulses[:] = [clock()]
        with ThreadPoolExecutor(1) as worker:
            for name, args in (
                ("tool_search", {"queries": ["read"]}),
                ("bash", {"command": "echo drifox-tool-probe"}),
                ("plugin_workspace", {"action": "describe", "query": "settings.list"}),
            ):
                task = worker.submit(invoke, name, **args)
                while not task.done():
                    yield 2
                metrics[name + "_ms"] = task.result()
        timer.stop()
        pulses.append(clock())
        metrics["first_gap_ms"] = round(1000 * max(b - a for a, b in zip(pulses, pulses[1:])), 2)
        metrics["mcp_after"] = "mcp" in sys.modules
        metrics["activated_modules"] = sum(d.module_state()[1] for d in modules)
        from plugins.tool_runtime.toolkit.capability_index import CapabilityIndex

        metrics["search_cache"] = CapabilityIndex.local.cache_info().currsize
    yield 2000
    memory("late")
    if metrics["scoped"]:
        from plugins.tool_runtime.toolkit.capability_index import CapabilityIndex

        metrics["search_after_idle"] = CapabilityIndex.local.cache_info().currsize
        metrics["modules_after_idle"] = sum(d.module_state()[1] for d in modules)
        if modules:
            assert metrics["activated_modules"] and not metrics["modules_after_idle"]
            assert not metrics["search_after_idle"]

    # 在所有计时和内存采样结束后比较两次启动的可见工具契约，不把目录或用户数据写入报告。
    import hashlib
    import inspect

    fields = ("source", "schema", "danger", "aliases", "team_only", "group", "description", "render_mode")
    definitions = {}
    for item in registry.list():
        record = {field: getattr(item, field) for field in fields}
        if item.impl is not None:
            record["args"] = [
                (p.name, p.kind.name, p.default is p.empty) for p in inspect.signature(item.impl).parameters.values()
            ]
        definitions[item.name] = record
    metrics["tool_count"] = len(definitions)
    metrics["contract_digest"] = hashlib.sha256(json.dumps(definitions, sort_keys=True).encode()).hexdigest()
    write(root / "result.json", json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    import argparse
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.verify_zero_reload import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    print(json.dumps(verify(parser.parse_args().artifacts, scenario=prepare)))
