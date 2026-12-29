"""桌面首窗的预编译等待必须可中断且有超时。"""

import threading
from types import SimpleNamespace

from plugins.extension_host import host
from plugins.extension_host.loaders import tool_preflight


def test_compiler_can_finish_between_gui_ticks():
    ready = threading.Event()
    steps = host._yield_for_tool_compiler(ready)
    assert next(steps) == 4
    ready.set()
    assert list(steps) == []
    assert list(host._yield_for_tool_compiler(ready)) == []


def test_stalled_compiler_falls_back_without_join(monkeypatch):
    times = iter((0.0, 0.1, 0.2, 0.26))
    monkeypatch.setattr(host, "time", SimpleNamespace(monotonic=times.__next__))
    ready = threading.Event()
    assert list(host._yield_for_tool_compiler(ready)) == [4, 4]


def test_handoff_does_not_wait_for_compiler_process_teardown(monkeypatch):
    ready = threading.Event()
    on_close = []
    monkeypatch.setattr(tool_preflight, "close_compiler", lambda: on_close.append(ready.is_set()))
    tool_preflight.prepare_startup((), ready)
    assert on_close == [True]
