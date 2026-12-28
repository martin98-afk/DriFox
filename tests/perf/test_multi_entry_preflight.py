"""固定一次文件通知，使用真实工具加载器、独立插件目录和 Qt 事件循环。"""

from queue import Queue
from statistics import median, quantiles
from time import perf_counter

import pytest
import watchfiles
from PyQt5.QtCore import QEventLoop, QTimer, Qt

from plugins.extension_host.loaders import tool_preflight
from plugins.tool_runtime.loaders import plugin_tool_loader as tools
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.perf
@pytest.mark.parametrize(
    ("entries", "functions", "managed", "partial"),
    [
        (12, 550, False, False),
        (32, 550, False, False),
        (1, 8500, False, False),
        (32, 550, True, False),
        pytest.param(32, 550, False, True, id="partial-32-550"),
        pytest.param(32, 550, False, "independent", id="independent-32-550"),
    ],
)
def test_many_tools_one_plugin(plugin_reload_host, monkeypatch, qtbot, entries, functions, managed, partial):
    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "many-tools"
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    independent = partial == "independent"
    option = ',"tool_reload":"independent"' if independent else ""
    write(manifest, '{"name":"many-tools","capabilities":[]' + option + "}")
    (root / "tools").mkdir()
    paths = [root / "tools" / f"entry_{i}.py" for i in range(entries)]
    body = "".join(f"def helper_{i}(x): return (x + {i}) * 7 - 1\n" for i in range(functions))

    if managed:
        body = "__drifox_release_globals__ = True\n" + body
    rounds = 25 if entries == 32 else 9

    versions = [0] * entries

    def save(version):
        changed = []
        for i, path in enumerate(paths):
            if partial and version > 1 and i != version % entries:
                continue
            versions[i] = version
            changed.append(path)
            write(
                path,
                body + "def register(registry):\n"
                f"    registry.register('probe_{i}', {{'description':'probe','parameters':"
                "{'type':'object','properties':{}}}, "
                f"impl=lambda: helper_{i}({version}), danger='safe')\n",
            )

        return changed

    watcher = tools.PluginToolWatcher(tools.ToolRegistry(), roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(tool_preflight, "_pending", {})
    save(0)
    assert host._do_single_reload(root.name, "tools")["tools"]
    batches = Queue()
    loop, pulse, timeout = QEventLoop(), QTimer(), QTimer()
    pulse.setTimerType(Qt.TimerType.PreciseTimer)
    ticks, costs, gaps, times, hits = [], [], [], [], []
    original, take = host._do_single_reload, tool_preflight.take_code

    def watch(*args, **kwargs):
        while (events := batches.get()) is not None:
            yield events

    def timed(*args, **kwargs):
        start = perf_counter()
        result = original(*args, **kwargs)
        costs.append((perf_counter() - start) * 1000)
        return result

    executed = []
    execute = tools.execute_entry

    def counted_exec(code, module):
        executed.append(module.__name__)
        return execute(code, module)

    monkeypatch.setattr(tools, "execute_entry", counted_exec)

    def counted(path, source):
        code = take(path, source)
        hits.append(code is not None)
        return code

    monkeypatch.setattr(watchfiles, "watch", watch)
    monkeypatch.setattr(host, "_do_single_reload", timed)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args: loop.quit())
    monkeypatch.setattr(tool_preflight, "take_code", counted)
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    host._start_plugin_watcher()
    host._watcher_baseline_until = host._suppress_watcher_until = 0
    try:
        pulse.start(2)
        for version in range(1, rounds + 1):
            changed = save(version)
            ticks[:] = [perf_counter()]
            batches.put({(2, str(path)) for path in changed})
            timeout.start(10000)
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive()
            timeout.stop()
            for i in range(len(paths)):
                tool = watcher._registry.get(f"probe_{i}")
                assert tool is not None and tool.impl is not None
                assert tool.impl() == (versions[i] + i) * 7 - 1
            gaps.append(1000 * max(b - a for a, b in zip(ticks, ticks[1:])))
            times.append(1000 * (ticks[-1] - ticks[0]))
        print(
            f"entries={entries} managed={managed} partial={partial} prepared={sum(hits)}/{len(hits)} exec={len(executed)}"
        )
        for key, values in (("dispatch", costs), ("qt_gap", gaps), ("delivery", times)):
            if partial:
                values = values[1:]  # 首次全量改写仅建立基线，计时只取后续单文件改动。
            p95 = quantiles(values, n=100, method="inclusive")[94]
            print(f"multi-{key} median_ms={median(values):.2f} p95_ms={p95:.2f} max_ms={max(values):.2f}")
        expected = entries + rounds - 1 if independent else rounds * len(paths)
        assert len(costs) == rounds and len(hits) == len(executed) == expected
        assert sum(hits) == (entries + rounds - 1 if partial else len(hits))
    finally:
        pulse.stop()
        timeout.stop()
        batches.put(None)
        host._stop_plugin_watcher()
        watcher.unload_plugin(root.name)
