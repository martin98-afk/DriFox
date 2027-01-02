"""测量多轮会话和大量插件共存时的主线程耗时。测试数据均在内存或临时目录。"""

import sys
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from types import ModuleType, SimpleNamespace

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from plugins.extension_host.host import PluginHostService
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.message_card import MessageCard
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _report(name, samples):
    values = samples[2:]
    p95 = quantiles(values, n=100, method="inclusive")[94]
    print(f"{name} median_ms={median(values):.3f} p95_ms={p95:.3f}")


def test_same_name_sdk(tmp_path, monkeypatch):
    root = tmp_path / "plugins" / "sdk"
    root.mkdir(parents=True)
    package = tmp_path / "site-packages" / "sdk"
    for i in range(1000):
        source = package / f"group{i // 50}" / f"part{i}.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        write_text_keep_eol(source, "")
        module = ModuleType(f"probe_sdk.part{i}")
        module.__file__ = str(source)
        monkeypatch.setitem(sys.modules, module.__name__, module)
    owned = ModuleType("probe_sdk.local")
    owned.__file__ = str(root / "local.py")
    write_text_keep_eol(owned.__file__, "")
    samples = []
    for _ in range(14):
        monkeypatch.setitem(sys.modules, owned.__name__, owned)
        start = perf_counter()
        removed = PluginHostService._purge_module_prefixes(["probe_sdk"], root)
        samples.append(1000 * (perf_counter() - start))
        assert removed == [owned.__name__]
    _report("sdk-1000", samples)


def test_input_buttons_many_windows(qapp, qtbot, monkeypatch):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    icon = str(Path(__file__).resolve().parents[2] / "plugins/file-tree/icon.svg")
    windows = []
    for _ in range(6):
        window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
        window._toolbar_capsule = QWidget()
        window._plugin_input_buttons = []
        window.input_area = QWidget(window._toolbar_capsule)
        qtbot.addWidget(window._toolbar_capsule)
        QHBoxLayout(window._toolbar_capsule)
        windows.append(window)
    for i in range(32):
        registry.register_input_button(f"demo-{i}", f"button-{i}", icon_path=icon)
    samples = []
    for n in range(22):
        registry.register_input_button("demo-0", "button-0", icon_path=icon, tooltip=str(n))
        start = perf_counter()
        for window in windows:
            window._build_plugin_input_buttons()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        samples.append(1000 * (perf_counter() - start))
        for window in windows:
            assert window._toolbar_capsule.layout().count() == 32
            assert window._toolbar_capsule.findChild(QWidget, "button-0").toolTip() == str(n)
    _report("input-6x32", samples)


def test_history_footer_refresh(qtbot, monkeypatch, optional_trace_ui, trace_collector_class):
    from importlib import import_module

    ui = optional_trace_ui
    TraceCollector = trace_collector_class
    models = import_module("agent-trace.ui.trace_models")
    EntryKind, TraceRecord = models.EntryKind, models.TraceRecord

    host = QWidget()
    host._window_id = "probe"
    host._current_session_id = "history"
    qtbot.addWidget(host)
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    registry.register_footer_stat("agent_trace", "speed", ui._footer_avg_throughput)
    collector = TraceCollector(host)
    collector._active_session_id = "history"
    monkeypatch.setattr(ui, "_FOOTER_HUB", SimpleNamespace(collector_for=lambda mw: collector))
    cards = [MessageCard("assistant", parent=host, animate_entry=False) for _ in range(32)]
    records = [
        TraceRecord(kind, "", "", "", meta={"ttft_ms": 1000, "elapsed_ms": 3000, "tokens": 100})
        for kind in (EntryKind.USER, EntryKind.ASSISTANT, EntryKind.TOOL, EntryKind.ASSISTANT) * 500
    ]
    session = SimpleNamespace(session_id="history", messages=[])
    collector._bound_backend = SimpleNamespace(get_current_session=lambda: session)
    monkeypatch.setattr(collector, "_project", lambda *args, **kwargs: records.copy())
    samples = []
    for _ in range(22):
        collector.refresh()
        start = perf_counter()
        for card in cards:
            card._refresh_footer_stats(elapsed=3)
        samples.append(1000 * (perf_counter() - start))
        for card in cards:
            label = card._footer_stat_labels["speed"]
            assert label is not None and label.text() == "50 tok/s"
    _report("footer-32x2000", samples)


def test_open_many_plugin_tabs(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend import dependencies
    from tests.widgets.test_workbench_tab_drag import _make_panel

    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    path = Path(__file__).resolve().parents[2] / "plugins/file-tree/icon.svg"
    plugin = SimpleNamespace(icon_config={"light": str(path)})
    manager = SimpleNamespace(icon_paths=lambda name: plugin.icon_config)
    monkeypatch.setattr(dependencies, "ui_settings", manager)
    host.show()
    samples = []
    for n in range(80):
        qapp.processEvents()
        name = f"plugin-{n}"
        start = perf_counter()
        panel.open_card_tab(name, name, QWidget(), plugin_name=name)
        samples.append(1000 * (perf_counter() - start))
        assert panel.current_tab_id() == name
    _report("open-first-20", samples[:20])
    _report("open-last-20", samples[-20:])


def test_switch_with_plugin_tabs(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend import dependencies
    from tests.core.test_workbench_plugin_tabs import _setup
    from tests.widgets.test_workbench_tab_drag import _make_panel

    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    _setup(registry, panel)
    path = Path(__file__).resolve().parents[2] / "plugins/file-tree/icon.svg"
    plugin = SimpleNamespace(icon_config={"light": str(path)})
    manager = SimpleNamespace(icon_paths=lambda name: plugin.icon_config)
    monkeypatch.setattr(dependencies, "ui_settings", manager)
    host.show()
    for i in range(40):
        assert registry.open_workbench_plugin_tab(f"demo-{i}", str(i), f"文档 {i}", QWidget())
    panel.set_current_tab_by_id("a")
    for_scope = {"scope-a": [], "scope-b": []}
    for _ in range(14):
        for scope in ("scope-b", "scope-a"):
            qapp.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            start = perf_counter()
            registry.sync_workbench_cards_to_tab(scope)
            for_scope[scope].append(1000 * (perf_counter() - start))
            assert panel.current_tab_id() == "a"
            assert len(panel._tab_buttons) == (43 if scope == "scope-a" else 3)
    _report("detach-40", for_scope["scope-b"])
    _report("restore-40", for_scope["scope-a"])


def test_trace_after_worker_snapshot(qapp, trace_collector_class):
    TraceCollector = trace_collector_class
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    session = ChatSession(name="trace-perf")
    history = []
    for i in range(500):
        call = {"id": f"call-{i}", "type": "function", "function": {"name": "read", "arguments": '{"n": 1}'}}
        history.extend(
            [
                {"role": "user", "content": f"第 {i} 轮"},
                {"role": "assistant", "content": "", "tool_calls": [call]},
                {"role": "tool", "content": f"结果 {i}" + "合成内容。" * 40, "tool_call_id": call["id"]},
                {"role": "assistant", "content": f"回复 {i}", "token_usage": {"output": 100}},
            ]
        )
    session.set_messages(history)
    collector = TraceCollector()
    collector._bound_backend = SimpleNamespace(get_current_session=lambda: session)
    collector.refresh()
    samples = []
    for i in range(18):
        previous = session.messages[0]
        history.append({"role": "assistant", "content": f"新回复 {i}"})
        session.set_messages(history)
        assert previous == session.messages[0] and previous is not session.messages[0]
        start = perf_counter()
        collector.refresh()
        samples.append(1000 * (perf_counter() - start))
        assert collector.records[-1].raw == f"新回复 {i}"
    _report("trace-snapshot-2000", samples)


def test_reload_with_workbench_pages(qapp, qtbot, monkeypatch, tmp_path):
    from plugins.qt_frontend import dependencies
    from tests.widgets.test_workbench_tab_drag import _make_panel

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    name = "perf-workbench"
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    path = Path(__file__).resolve().parents[2] / "plugins/file-tree/icon.svg"
    plugin = SimpleNamespace(icon_config={"light": str(path)})
    manager = SimpleNamespace(icon_paths=lambda key: {} if key == name else plugin.icon_config)
    monkeypatch.setattr(dependencies, "ui_settings", manager)
    host.show()
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    write_text_keep_eol(
        entry,
        "from PyQt5.QtWidgets import QWidget\n"
        "def register_ui(reg):\n"
        "    for i in range(12):\n"
        "        reg['ui.slots']('register', slot='workbench:page', entry_id=f'page-{i}', label=f'页面 {i}', widget_class=QWidget)\n",
    )
    for i in range(40):
        key = f"other-{i}"
        panel.open_card_tab(key, key, QWidget(), plugin_name=key)
    panel.open_start_tab(activate=False)
    samples = []
    try:
        assert registry.load_plugin(name, tmp_path)
        for _ in range(14):
            for i in range(12):
                assert panel.open_plugin_page(f"page-{i}", activate=False)
            qapp.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            start = perf_counter()
            assert registry.reload_plugin(name, tmp_path)
            samples.append(1000 * (perf_counter() - start))
            assert set(panel._plugin_infos) == {f"page-{i}" for i in range(12)}
            assert panel.current_tab_id() == "other-39"
        _report("reload-12-pages-40-tabs", samples)
    finally:
        registry.unload_plugin(name)


def test_ui_child_startup(qapp, tmp_path, monkeypatch):
    """同一插件使用独立模块名模拟冷启动。分别记录后台准备和主线程实际装载。"""
    from concurrent.futures import ThreadPoolExecutor

    from plugins.extension_host.loaders import tool_preflight as prep

    monkeypatch.setattr(prep, "_pending", {})
    registry = UIPluginRegistry()
    ui = tmp_path / "ui"
    ui.mkdir()
    source = "".join(f"def value{i}(x): return (x + {i}) * 2\n" for i in range(1500))
    for i in range(4):
        write_text_keep_eol(ui / f"part{i}.py", source)
    entry = ui / "__init__.py"
    samples = {"cold": [], "prepared": [], "background": []}
    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            for n in range(12):
                for mode in ("cold", "prepared"):
                    name = f"startup-{mode}-{n}"
                    write_text_keep_eol(
                        entry,
                        "from . import part0, part1, part2, part3\n"
                        "def register_ui(reg):\n"
                        "    reg['ui.slots']('register', slot='toolbar:input', entry_id='item', tooltip=str(part3.value1(2)))\n",
                    )
                    if mode == "prepared":
                        start = perf_counter()
                        executor.submit(prep.prepare_ui_startup, [tmp_path]).result(timeout=10)
                        samples["background"].append(1000 * (perf_counter() - start))
                        assert len(prep._pending) == 4
                    try:
                        start = perf_counter()
                        assert registry.load_plugin(name, tmp_path)
                        samples[mode].append(1000 * (perf_counter() - start))
                        assert registry.get_input_buttons()[0].tooltip == "6"
                        assert not prep._pending
                    finally:
                        registry.unload_plugin(name)
                    qapp.processEvents()
        finally:
            executor.submit(prep.close_compiler).result(timeout=5)
    for mode, times in samples.items():
        _report("ui-startup-" + mode, times)
