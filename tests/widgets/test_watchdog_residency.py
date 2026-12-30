"""看门狗只保留栈上命中的源码行，不持有其它线程的局部对象。"""

import gc
import linecache
import sys
import threading
import traceback
import weakref

from plugins.qt_frontend.utils import main_thread_watchdog as watchdog
from tools.eol_guard import write_text_keep_eol


def test_same_stack_without_resident_source(tmp_path):
    path = tmp_path / "large.py"
    source = (
        "# coding: utf-8\n"
        "def outer():\n    return inner()\n"
        "def inner():\n    yield '等待'\n" + "# 大模块中的其它行\n" * 20000
    )
    write_text_keep_eol(path, source)
    namespace = {}
    exec(compile(source, str(path), "exec"), namespace)
    gen = namespace["outer"]()
    next(gen)
    try:
        actual = watchdog._stack_summary(gen.gi_frame, 2).format()
        assert str(path) not in linecache.cache
        assert actual == traceback.format_stack(gen.gi_frame, limit=2)
        assert "等待" in actual[-1]
        entry = linecache.cache[str(path)]
        assert watchdog._stack_summary(gen.gi_frame, 2).format() == actual
        assert linecache.cache[str(path)] is entry
    finally:
        linecache.cache.pop(str(path), None)
        gen.close()


def test_virtual_source_from_plugin_loader(tmp_path):
    filename = str(tmp_path / "plugin.py")
    source = "def pause():\n    yield '插件源码'\n"

    class Loader:
        def get_source(self, name):
            assert name == "virtual_plugin"
            return source

    namespace = {"__name__": "virtual_plugin", "__loader__": Loader()}
    exec(compile(source, filename, "exec"), namespace)
    gen = namespace["pause"]()
    next(gen)
    try:
        actual = watchdog._stack_summary(gen.gi_frame, 1).format()
        assert "插件源码" in actual[-1]
    finally:
        linecache.cache.pop(filename, None)
        gen.close()


def test_report_releases_thread_frames_without_gc(qapp, monkeypatch):
    class Payload:
        pass

    instance = watchdog.MainThreadWatchdog()
    payloads = []

    def frames():
        payload = Payload()
        payloads.append(weakref.ref(payload))
        return {threading.get_ident(): sys._getframe(1), -1: sys._getframe()}

    monkeypatch.setattr(watchdog.sys, "_current_frames", frames)
    monkeypatch.setattr(watchdog.logger, "warning", lambda *args: None)
    instance._main_ident = -1
    instance._last_bare_dump = watchdog.time.monotonic()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        instance._report(0.7)
        assert payloads and payloads[0]() is None
    finally:
        if was_enabled:
            gc.enable()
