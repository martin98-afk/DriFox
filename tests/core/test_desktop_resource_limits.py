"""桌面首窗、日志和工作台资源的回归检查，保持 Qt 离屏。"""

import base64
import importlib.util
import mimetypes
import os
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from tools.eol_guard import write_text_keep_eol


def test_preheat_only_compiles_and_checks_source_hash(tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import preheat

    src = tmp_path / "首窗.py"
    write_text_keep_eol(src, "raise RuntimeError('old')\n")
    monkeypatch.setattr(sys, "pycache_prefix", None)
    stamp = src.stat().st_mtime_ns
    preheat._compile_chat_source(src)
    compiled = Path(importlib.util.cache_from_source(str(src)))
    assert int.from_bytes(compiled.read_bytes()[4:8], "little") == 3
    with monkeypatch.context() as context:
        run = Mock()
        context.setattr(subprocess, "run", run)
        preheat._compile_chat_source(src)
        run.assert_not_called()
    write_text_keep_eol(src, "raise RuntimeError('new')\n")
    os.utime(src, ns=(stamp, stamp))
    code = SourceFileLoader("chat", str(src)).get_code("chat")
    assert code is not None and "new" in code.co_consts


def test_preheat_batches_cold_modules_only(tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import preheat

    monkeypatch.setattr(sys, "pycache_prefix", None)
    a, b, warm = (tmp_path / name for name in ("正文.py", "卡片.py", "已有.py"))
    for source in (a, b, warm):
        write_text_keep_eol(source, "raise RuntimeError('must not execute')\n")
    preheat._compile_chat_source(warm)
    run = Mock(wraps=subprocess.run)
    monkeypatch.setattr(subprocess, "run", run)
    preheat._compile_chat_source(a, tmp_path / "已删除.py", warm, b)
    run.assert_called_once()
    cmd = run.call_args.args[0]
    assert cmd[-2:] == [str(a), str(b)] and str(warm) not in cmd
    for source in (a, b):
        cache = Path(importlib.util.cache_from_source(str(source)))
        assert int.from_bytes(cache.read_bytes()[4:8], "little") == 3
    preheat._compile_chat_source(a, b, warm)
    run.assert_called_once()


def test_preheat_disabled_or_cannot_spawn(tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import preheat

    src = tmp_path / "chat.py"
    write_text_keep_eol(src, "x = 1\n")
    run = Mock(side_effect=PermissionError)
    monkeypatch.setattr(subprocess, "run", run)
    preheat._compile_chat_source(src)
    run.assert_called_once()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert preheat.warm_chat_bytecode() is None
    monkeypatch.setattr(sys, "frozen", False)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    assert preheat.warm_chat_bytecode() is None


def test_spawn_desktop_keeps_split_logging_when_system_queues_fail(tmp_path):
    """macOS 启动时信号量短缺，仍应保有分类日志和后台队列。"""
    script = """
import multiprocessing
import sys
from pathlib import Path
from unittest.mock import patch
from loguru import logger
from plugins.foundation.infra.logging_setup import setup_logging

multiprocessing.set_start_method("spawn", force=True)
logger.remove()
with patch.object(sys, "platform", "darwin"), patch.object(
    multiprocessing, "SimpleQueue", side_effect=OSError(28, "no semaphore")
) as ipc:
    setup_logging(Path(sys.argv[1]))
    logger.patch(lambda r: r.update(name="plugins.qt_frontend.widgets.example")).bind(value=lambda: 1).info("标记")
    logger.complete()
    logger.remove()
    ipc.assert_not_called()
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], timeout=15, check=True)
    for name in ("all.log", "ui.log"):
        assert (tmp_path / name).read_text("utf-8").count("标记") == 1
    assert "标记" not in (tmp_path / "store.log").read_text("utf-8")


def test_file_queue_only_keeps_formatted_text_and_rotation_time():
    from plugins.foundation.infra.logging_setup import _thread_file_context

    class Message(str):
        record = {"time": object(), "extra": {"plugin": object()}}

    q = _thread_file_context().SimpleQueue()
    msg = Message("已经格式化的行")
    q.put(msg)
    q.put(True)
    q.put(None)
    line = q.get()
    assert line == msg and line.record == {"time": msg.record["time"]}
    assert "extra" in msg.record
    assert q.get() is True
    assert q.get() is None


def test_file_queue_drains_large_lines_and_multiple_writers(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from loguru import logger

    from plugins.foundation.infra.logging_setup import _thread_file_context

    path = tmp_path / "q.log"
    token = object()
    sink = logger.add(
        path,
        context=_thread_file_context(),
        enqueue=True,
        format="{message}",
        filter=lambda r: r["extra"].get("batch") is token,
        rotation="1 day",
        encoding="utf-8",
    )
    try:
        log = logger.bind(batch=token, callback=lambda: 0)
        log.info("长" * 530000)

        def send(i):
            for j in range(150):
                log.info("{}-{}", i, j)

        with ThreadPoolExecutor(max_workers=4) as threads:
            list(threads.map(send, range(4)))
        logger.complete()
        rows = path.read_text("utf-8").splitlines()
        assert rows[0] == "长" * 530000
        assert sorted(rows[1:]) == sorted(f"{i}-{j}" for i in range(4) for j in range(150))
    finally:
        logger.remove(sink)


def test_icon_cache_skips_registry_and_rechecks_file(tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets.workbench_panel import _icon_uri, _read_icon_uri

    path = tmp_path / "x.SVG"
    write_text_keep_eol(path, "<svg/>")
    stamp = path.stat().st_mtime_ns
    guess = Mock(side_effect=AssertionError)
    monkeypatch.setattr(mimetypes, "guess_type", guess)
    _icon_uri.cache_clear()
    try:
        first = _read_icon_uri(path)
        assert first == "data:image/svg+xml;base64," + base64.b64encode(path.read_bytes()).decode()
        assert _read_icon_uri(path) == first
        assert _icon_uri.cache_info().hits == 1
        write_text_keep_eol(path, "<svg> </svg>")
        os.utime(path, ns=(stamp, stamp))
        assert _read_icon_uri(path) != first
        assert _read_icon_uri(tmp_path) == ""
        guess.assert_not_called()
    finally:
        _icon_uri.cache_clear()


def test_file_tree_registration_defers_widgets_until_use(monkeypatch):
    root = Path(__file__).resolve().parents[2] / "plugins/file-tree/ui"
    name = "_test_deferred_file_tree"
    spec = importlib.util.spec_from_file_location(name, root / "__init__.py")
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, plugin)
    spec.loader.exec_module(plugin)
    registry = Mock(return_value=[{"id": "workbench:page"}, {"id": "file:opener"}])
    plugin.register_ui({"ui.slots": registry})
    assert f"{name}.cards" not in sys.modules and f"{name}.preview" not in sys.modules
    entries = {call.kwargs["slot"]: call.kwargs for call in registry.call_args_list if call.args == ("register",)}
    assert set(entries) == {"workbench:page", "file:opener"}
    create = entries["workbench:page"]["widget_class"]
    card = Mock()
    monkeypatch.setitem(sys.modules, f"{name}.cards", SimpleNamespace(FileTreeCard=card))
    assert create(1, context=2) is card.return_value
    card.assert_called_once_with(parent=1, context=2)
