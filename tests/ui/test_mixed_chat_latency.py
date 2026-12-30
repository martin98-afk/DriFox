"""离屏主窗口混合压力测试。用假引擎和合成插件复现流式输出期间的重载与页签开关。"""

import gc
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QLabel

from tests.ui.test_history_first_paint import _make_messages
from tests.ui.test_unified_session_flow import flow as flow
from tools.eol_guard import write_text_keep_eol

pytestmark = [pytest.mark.ui, pytest.mark.perf]


def _write_plugin(folder, version, large):
    ui = folder / "ui"
    ui.mkdir(parents=True, exist_ok=True)
    imports = ""
    if large:
        for i in range(12):
            imports += f"from . import part{i}\n"
            if not version:
                source = "".join(f"def helper{j}(v): return (v * {i + j} + 1) // {j + 1}\n" for j in range(400))
                write_text_keep_eol(ui / f"part{i}.py", source)
    name = folder.name
    write_text_keep_eol(
        ui / "__init__.py",
        imports + "from PyQt5.QtWidgets import QWidget\n"
        "def register_ui(reg):\n"
        f"    reg['ui.slots']('register', slot='sidebar', entry_id='{name}', label='测试{version}')\n"
        f"    reg['ui.slots']('register', slot='toolbar:input', entry_id='{name}', tooltip='第{version}版')\n"
        "    for i in range(4):\n"
        f"        reg['ui.slots']('register', slot='workbench:page', entry_id=f'{name}-{{i}}', label=str(i), widget_class=QWidget)\n",
    )


def test_mixed_chat_latency(flow, tmp_path, monkeypatch):
    from plugins.qt_frontend.tray_manager import TrayManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    reg = UIPluginRegistry.get_instance()
    monkeypatch.setattr(TrayManager, "_setup_global_hotkey", lambda *a: None)
    monkeypatch.setattr(mw, "_should_show_inactive_notification", lambda: False)
    session = mw.session_manager.get_current_session()
    sid = session.session_id
    flow["history_sids"].add(sid)
    initial_size, original = tm.size(), session.messages
    samples = defaultdict(list)
    names = [f"perf-mix-{i}" for i in range(48)]
    added = []
    gc_start = gc_ms = 0.0
    reloads = []

    def track_gc(phase, info):
        nonlocal gc_start, gc_ms
        if phase == "start":
            gc_start = perf_counter()
        elif gc_start:
            gc_ms += (perf_counter() - gc_start) * 1000
            gc_start = 0.0

    def timed(key, fn, *args):
        start, before = perf_counter(), gc_ms
        result = fn(*args)
        elapsed = (perf_counter() - start) * 1000
        samples[key].append(elapsed)
        if key == "reload-large":
            reloads.append((elapsed, gc_ms - before))
        return result

    def beat():
        nonlocal prev
        now = perf_counter()
        samples["heartbeat"].append((now - prev) * 1000)
        prev = now

    def broadcast(name, version):
        mw._on_plugin_hot_reload({"ui": True, "_plugin_name": name, "providers": False, "_version": version})

    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(beat)
    gc.callbacks.append(track_gc)
    try:
        tm.resize(1500, 800)
        session.messages = _make_messages(24, True)
        mw.history_manager.save_session(
            messages=session.messages, title="混合测试", session_id=sid, project="UI测试项目"
        )
        mw.history_manager.flush()
        mw._display_current_session()
        qtbot.wait(500)
        flow["backend"].bind_ui_session(sid, session)
        for name in ("system-message-output",):
            if not reg.is_loaded(name):
                assert reg.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
                added.append(name)
        for name in names:
            _write_plugin(tmp_path / name, 0, name in names[40:44])
            assert reg.load_plugin(name, tmp_path / name)
            added.append(name)
        broadcast(names[0], 0)
        tm.set_workbench_visible(True, animate=False, auto=False)
        qtbot.wait(300)
        for i, name in enumerate(names[:40]):
            assert reg.open_workbench_plugin_tab(name, str(i), f"测试页{i}", QLabel(str(i)))
            qtbot.wait(5)
        qtbot.wait(250)
        initial_tabs = list(tm.workbench_panel._tab_order)
        prev = perf_counter()
        timer.start(4)
        for n in range(12):
            question = f"问题 {n}"
            mw._append_user_message(question)
            session.messages.append({"role": "user", "content": question})
            mw._current_assistant_card = mw._append_assistant_message()
            assert flow["backend"].send_message_to_engine(question)
            engine = flow["engines"][sid]
            qtbot.wait(20)
            parts = []
            for i in range(48):
                piece = f"第{n}-{i}段。**加粗段落**和普通中文混合正文。继续追加，观察逐步出现的文字。\n\n"
                parts.append(piece)
                timed("chunk", engine.emit, "content_received", piece)
                if i % 8 == 2:
                    name = names[40 + i // 8]
                    large = name in names[40:44]
                    _write_plugin(tmp_path / name, n + 1, large)
                    key = "reload-large" if large else "reload-small"
                    assert timed(key, reg.reload_plugin, name, tmp_path / name)
                    timed("broadcast", broadcast, name, n + 1)
                elif i % 8 == 4:
                    assert timed("open", reg.open_workbench_plugin_tab, names[-1], "extra", "新页", QLabel(str(i)))
                elif i % 8 == 6:
                    assert timed("close", reg.close_workbench_plugin_tab, names[-1], "extra")
                qtbot.wait(12)
            reply = "".join(parts)
            session.set_messages([*session.messages, {"role": "assistant", "content": reply}])
            timed("finish", engine.emit, "stream_finished", reply)
            qtbot.wait(140)
            assert not mw._is_streaming
            assert tm.workbench_panel._tab_order == initial_tabs
        timer.stop()
        slowest, gc_time = max(reloads)
        print(f"mixed-slowest-reload total_ms={slowest:.2f} gc_ms={gc_time:.2f}")
        for key, times in samples.items():
            p95 = quantiles(times, n=100, method="inclusive")[94]
            # 各操作每轮次数固定，比较最初和最后三轮。心跳按样本数取首尾四分之一。
            count = len(times) // 4
            print(
                f"mixed-{key} n={len(times)} median_ms={median(times):.2f} p95_ms={p95:.2f} max_ms={max(times):.2f} "
                f"first_median_ms={median(times[:count]):.2f} last_median_ms={median(times[-count:]):.2f}"
            )
    finally:
        gc.callbacks.remove(track_gc)
        timer.stop()
        for name in reversed(added):
            reg.unload_plugin(name)
        broadcast(names[0], -1)
        tm.set_workbench_visible(False, animate=False)
        tm.resize(initial_size)
        session.messages = original
        mw._display_current_session()
