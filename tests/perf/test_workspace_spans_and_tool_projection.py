"""多项目滚动、按需工具目录和小模型的预算选择，仅作同机对照。"""

from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run):
    result = run()
    samples = []
    for _ in range(12):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(samples[1:]):.3f}")
    return result


def test_scroll_across_projects(qapp, qtbot):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets.workspace_tree import KIND_PROJECT, KIND_SESSION, TreeNodeSpec, WorkspaceTree

    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(310, 520)
    area.setWidgetResizable(True)
    tree = WorkspaceTree()
    area.setWidget(tree)
    specs = []
    for i in range(128):
        specs.append(TreeNodeSpec(f"p{i}", KIND_PROJECT, f"项目{i}", is_project=True, expanded_by_default=True))
        specs.extend(TreeNodeSpec(f"{i}-{j}", KIND_SESSION, str(j), indent=16) for j in range(10))
    tree.rebuild(specs)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    assert bar is not None and len(tree._spans) == 128 and bar.maximum() > 50000

    def scroll():
        for offset in range(80):
            bar.setValue(30000 + offset)
        return set(tree._rows)

    assert "62-1" in _measure("128 projects, 80 scroll steps", scroll)

    bar.setValue(0)
    qapp.processEvents()

    def toggle():
        tree._on_header_toggled("p0")
        qapp.processEvents()
        tree._on_header_toggled("p0")
        qapp.processEvents()
        return set(tree._rows)

    assert "0-0" in _measure("128 projects, fold and reopen", toggle)


def test_plugin_tool_projection():
    from plugins.tool_backend.toolkit.tool_loading import project_tools
    from tests.core.test_tool_loading import _config, _schemas

    direct = ("tool_search", "tool_execute", "mcp_manage")
    schemas = _schemas(*direct, *(f"extra{i:05}" for i in range(4000)))
    detail = "查询记录\n" + "补充说明" * 256
    for schema in schemas[3:]:
        schema["function"]["description"] = detail
    cfg = _config()
    result = _measure("4000 tools, deferred catalog", lambda: project_tools(schemas, cfg))
    # 按需目录不进入初始前缀。固定某个工具后，只有它的完整定义按原顺序加入。
    assert result == _schemas(*direct)
    assert "补充说明" not in result[0]["function"]["description"]
    pinned = _schemas(*direct, "extra00000")
    pinned[-1]["function"]["description"] = detail
    assert project_tools(schemas, _config(pins=["extra00000"])) == pinned
    assert all(schema["function"]["description"] == detail for schema in schemas[3:])


def test_pinned_tools_over_budget():
    from plugins.tool_backend.toolkit.tool_loading import _fit_tools
    from tests.core.test_tool_loading import _schemas

    tools = _schemas("read", "tool_search", "tool_execute", "pinned", *(f"lookup_{i}" for i in range(600)))
    tools[3]["function"]["description"] = "long description " * 600
    for schema in tools[4:]:
        schema["function"]["parameters"] = {"type": "object", "properties": {"q": {"type": "string"}}}
    result = _measure("604 tools, required over budget", lambda: _fit_tools(tools, {"pinned"}, "gpt-4", 512))
    assert result == tools[:4]


def test_large_file_list():
    import tracemalloc

    from plugins.context_pipeline.core.context.tool_prune import prune_tool_result

    text = "目录: /demo\n" + "".join(f"  src/modules/module_{i:06}.py  4.2K\n" for i in range(60000))

    def prune():
        return prune_tool_result(text, max_len=8192)

    result = _measure("60000 file names", prune)
    assert "共 60002 行" in result and result.endswith("module_059999.py  4.2K\n")
    if not tracemalloc.is_tracing():
        tracemalloc.start()
        try:
            assert prune() == result
            print(f"file list peak_kib={tracemalloc.get_traced_memory()[1] / 1024:.1f}")
        finally:
            tracemalloc.stop()


def test_watcher_bulk_install(plugin_reload_host):
    from plugins.extension_host import reload_events
    from tools.eol_guard import write_text_keep_eol

    pm, svc = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "install-batch"
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"install-batch","api_version":2,"capabilities":[]}')
    changes = [(1, str(root / "ui" / "assets" / f"dir{i % 40}" / f"icon{i}.svg")) for i in range(2500)]
    names = _measure("discover new plugin, 2500 paths", lambda: svc._identify_new_plugin_names(changes))
    assert names == {"install-batch"}
    prefixes = {str(root): root.name}
    groups, unknown = _measure("route known plugin, 2500 paths", lambda: reload_events.partition(changes, prefixes))
    assert groups == {root.name: {"ui": changes}} and not unknown
