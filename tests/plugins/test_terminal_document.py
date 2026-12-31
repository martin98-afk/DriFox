"""终端文档脱离引擎资源协议后仍保有脚本白名单和页面生命周期。"""

import base64
import hashlib
from pathlib import Path

from bs4 import BeautifulSoup
from PyQt5 import sip
from PyQt5.QtCore import QObject

from plugins.terminal.ui.document import terminal_document_url


def test_terminal_assets_and_lifetime():
    owner = QObject()
    path = Path(terminal_document_url(owner).toLocalFile())
    try:
        html = BeautifulSoup(path.read_bytes(), "html.parser", from_encoding="utf-8")
        scripts = html.find_all("script")
        assert len(scripts) == 4
        assert not html.select("[src], link[href]")
        hashes = [
            "'sha256-" + base64.b64encode(hashlib.sha256(script.string.encode()).digest()).decode() + "'"
            for script in scripts
        ]
        policy = html.find("meta", attrs={"http-equiv": "Content-Security-Policy"})["content"]
        assert policy.split("; ")[1].split() == ["script-src", *hashes]
    finally:
        sip.delete(owner)
    assert not path.exists()


def test_ui_and_tool_share_tasks_without_exposing_a_top_level_ui(monkeypatch):
    """扫描终端插件不能改变后续插件解析 ui 的位置。"""
    import importlib.util
    import sys

    root = Path(__file__).resolve().parents[2] / "plugins/terminal"
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != str(root)])
    owners = []
    for path in [root / "tools/background_task.py", root / "ui/page.py"]:
        spec = importlib.util.spec_from_file_location("terminal_path_probe", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert str(root) not in sys.path
        owners.append(module.manager)
    assert owners[0] is owners[1]


def test_terminal_source_reload_preserves_tasks_and_retires_them_on_unload(plugin_reload_host, monkeypatch):
    import atexit
    import os
    import py_compile
    import shutil
    import sys
    from types import SimpleNamespace

    from plugins.extension_host.loaders import legacy_sdk
    from plugins.tool_backend.loaders import plugin_tool_loader
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from tools.eol_guard import write_text_keep_eol

    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / "terminal"
    shutil.copytree(
        Path(__file__).resolve().parents[2] / "plugins/terminal",
        root,
        ignore=shutil.ignore_patterns("__pycache__", "assets", "deps"),
    )
    for name in tuple(sys.modules):
        if name == "drifox_terminal" or name.startswith("drifox_terminal."):
            monkeypatch.delitem(sys.modules, name)
    exits = []
    real_register = atexit.register

    def track_exit(fn, *args, **kwargs):
        if fn.__module__.startswith("drifox_terminal"):
            exits.append(fn)
            return fn
        return real_register(fn, *args, **kwargs)

    monkeypatch.setattr(atexit, "register", track_exit)
    monkeypatch.setattr(legacy_sdk, "_helpers", legacy_sdk._Helpers())
    assert pm.rescan_plugin("terminal")
    registry = ToolRegistry()
    watcher = plugin_tool_loader.PluginToolWatcher(registry, roots=[pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
    seen, stops = [], []
    host._hot_reload_requested.connect(lambda name, component: seen.append((name, component)))
    path = root / "drifox_terminal/tasks.py"
    source = path.read_text("utf-8") + "\nrevision = 1\n"
    write_text_keep_eol(path, source)
    stamp = path.stat()
    py_compile.compile(str(path), doraise=True)
    try:
        assert host._do_single_reload("terminal", "tools")["tools"]
        old = sys.modules["drifox_terminal.tasks"].manager
        task = SimpleNamespace(
            window_id="left",
            stopping=SimpleNamespace(set=lambda: stops.append("stop")),
            thread=SimpleNamespace(join=lambda _: stops.append("join")),
        )
        old._tasks["active"] = task
        write_text_keep_eol(path, source.replace("revision = 1", "revision = 2"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        host._emit_precise_known_changes([(2, str(path))], host._build_plugin_path_index())
        assert set(seen) == {("terminal", "ui"), ("terminal", "tools")}
        assert host._do_single_reload("terminal", "tools")["tools"]
        current = sys.modules["drifox_terminal.tasks"]
        assert current.revision == 2
        assert current.manager.get("active", "left") is old.get("active", "left") is task
        assert current.manager.get("active", "right") is None
        assert not stops and len(exits) == 1
        watcher.unload_plugin("terminal")
        assert stops == ["stop", "join"]
    finally:
        watcher.unload_plugin("terminal")
        legacy_sdk.close()
        for name in tuple(sys.modules):
            if name == "drifox_terminal" or name.startswith("drifox_terminal."):
                sys.modules.pop(name)


def test_terminal_read_error_marks_task_failed(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from plugins.terminal.drifox_terminal import tasks

    terminal = Mock(pid=42)
    terminal.read.side_effect = OSError("PTY disconnected")
    monkeypatch.setattr(tasks, "PlatformPty", lambda *args, **kwargs: terminal)
    manager = tasks.BackgroundTaskManager()
    task = tasks.TerminalTask("test", tmp_path, tmp_path, {"prepare": lambda *_: ("shell", [])}, "")
    manager._tasks[task.task_id] = task
    try:
        task.run(manager._emit)
        row = manager.snapshot()[0]
        assert row["failed"] and row["returncode"] is None
        assert "PTY disconnected" in row["tail"]
        terminal.close.assert_called_once()
    finally:
        task.discard_record()


def test_terminal_thread_start_failure_releases_log_and_pty(tmp_path, monkeypatch):
    import io
    from unittest.mock import Mock

    from plugins.terminal.drifox_terminal import tasks

    terminal, record = Mock(pid=42), io.BytesIO()
    manager = tasks.BackgroundTaskManager()
    with monkeypatch.context() as patch:
        patch.setattr(tasks, "PlatformPty", lambda *args, **kwargs: terminal)
        patch.setattr(tasks.tempfile, "TemporaryFile", lambda *_: record)
        patch.setattr(tasks.threading.Thread, "start", Mock(side_effect=RuntimeError("busy")))
        task_id, error = manager.start("test", workspace=tmp_path, policy={"prepare": lambda *_: ("shell", [])})
    assert not task_id and "busy" in error and not manager.snapshot()
    terminal.close.assert_called_once()
    assert record.closed
